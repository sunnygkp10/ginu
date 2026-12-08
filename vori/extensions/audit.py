"""The audit — `ext audit [--area <a>]…` (Extensions design §2.12, PR-20,
TR-10, TR-11; implementation task 39 `triggerverbs`).

**One pass across every area at once, never one pass per area.** The
finding worth having lives at the seam between areas — the design's own
example is *"this trigger fires an agent nothing else references, through
an integration that has never probed ok"* — and is invisible to six
isolated per-kind sweeps, which is why this is one function over every
area's rows together rather than six functions each guarding one kind.

**Every check here is mechanical** (TR-8's rule, generalised to the whole
audit): a fixed predicate over rows the shared index already holds, never a
judgement call and never a model asked to opine. That is what makes the
audit testable with no model in the loop, and what makes "read-only tier"
more than a permission label — this module has no writer to misuse in the
first place. `run()` never imports `VaultWriter`, never calls
`writer.write_sync`, never opens a file for writing; it only reads through
`vori/extensions/index.py`'s already-read-only `list()`/`get()`.

**Dismissed warnings are not a separate list — they are the SAME finding,
flagged.** §2.12: the whole reason the audit exists is that dismissing a
warning does not make the audit stop mentioning it (*"the audit still
lists it, because dismissed warnings are the whole reason the audit
exists"*, §3.4.1). `dismissed_warnings` (a `list[str]` of warning keys) is
a convention this module reads off any item's envelope, not a field any
area writes yet — task 37 (`triggercondition`) is the first real writer,
for the one warning that exists today, TR-9's cost warning, key `"cost"`.
Until then a fixture (or a hand-edited item) can set it directly; extra
envelope keys already round-trip untouched (`envelope.py`'s `_ordered`).

`run()` returns `{areas, findings, component, label}`: `component` is a
scratchpad-ready `{"type": "markdown", ...}` object
(`vori/components.py`'s closed vocabulary) for whoever pushes it — wiring
the live push (and the per-area audit button) is task 40's job, not this
module's — and `label` is the one-line spoken summary, because an audit is
an act that returns a label and never a query (design §2.10).

**Workflows joined in task 71 (`auditall`)**, alongside three checks that
only make sense once Workflows exists:

- `_workflow_step_reference_findings` — a step naming an agent, skill,
  integration, surface or trigger that no longer exists (genuinely
  orphaned — the target was deleted out from under it) or that still
  exists but is `enabled: false` (the same "nothing happens" gap
  `_disabled_reference_findings` already covers for triggers, generalised
  to a step's own reference fields — mirrored from
  `workflow_step_agent.py`'s private `_STEP_REF_FIELDS` the same way
  `_TRIGGER_REFS` below already mirrors `triggers.py`'s private
  `_REF_FIELD`, rather than reaching into another module's underscored
  names).
- `_workflow_agent_never_ok_findings` — the design's flagship example
  (§2.12), generalised: a workflow's `call` step checks an integration
  that has never once probed ok, phrased with the "nothing else
  references it" clause when the same workflow's `agent` step names an
  agent that task 58's `references.py` registration shows nothing else
  points at.
- `_workflow_failure_flag_findings` — task 66 (`workflowfailure`,
  concurrent, not on this branch) sets a field directly on a workflow's
  own row after three consecutive failed runs. This module only reads
  that field and tolerates its absence; see that function's own
  docstring for the exact name.

**The registry mismatch this module used to work around is fixed.**
`triggers.py`'s `register()` used to file its `scan_references` under
`references.register_referrer("trigger", ...)` — keyed by the trigger's
OWN kind — while `references.py`'s contract reads
`what_references(target_kind, slug)`, keyed by what is being pointed AT.
That is now corrected at the source (`triggers.py` registers per target
kind, the same pattern `workflow_step_agent.py` and
`workflow_step_subflow.py` already used), so
`references.what_references("agent", slug)` sees a trigger's reference
the same as a workflow step's, and `_never_ok_integration_findings`
below calls the shared registry alone rather than also reaching into
`triggers.scan_references` directly.
"""
from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from . import index as ext_index
from . import integration_probe
from . import references

#: Every area that exists so far (task 71 adds "workflow").
DEFAULT_AREAS: tuple[str, ...] = (
    "agent", "skill", "surface", "integration", "trigger", "workflow")

#: Kinds a use-when line can meaningfully collide over — the index's own
#: DELEGATE section (§2.4's routing rules: a skill is never a routing
#: destination and an integration is REACH, not DELEGATE, so neither takes
#: part in an overlap check).
_OVERLAP_KINDS: frozenset[str] = frozenset({"agent", "surface", "workflow"})

#: How stale is "forgotten" (decision 9's own example: "you have not used
#: this in four months"). Rounded down a little — three months untouched is
#: already worth a line.
_FORGOTTEN_S = 90 * 86400

#: The mechanical cost rule (design §3.4.1, TR-8) restated here rather than
#: imported: task 37 owns the LIVE warning and its own constant; this is
#: the audit's own version, close enough to keep flagging what was warned
#: about even before task 37 lands.
_COSTLY_AGENT_INTERVAL_S = 600

#: Warning keys a mechanical check below already folds into its own
#: finding (`_costly_schedule_findings`) — the generic dismissed-warning
#: scan skips these so a dismissed cost warning is one line, not two.
_HANDLED_WARNING_KEYS: frozenset[str] = frozenset({"cost"})

_WARNING_LABEL: dict[str, str] = {"cost": "the agent-condition cost warning"}


@dataclass
class Finding:
    category: str   # stale | overlapping | forgotten | costly | failing
    area: str        # agent | skill | surface | integration | trigger | workflow
    slug: str
    name: str
    message: str
    dismissed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"category": self.category, "area": self.area, "slug": self.slug,
                "name": self.name, "message": self.message, "dismissed": self.dismissed}


def _display(row: dict[str, Any]) -> str:
    return str(row.get("name") or row.get("slug") or "")


def _ref(row: dict[str, Any], block_key: str, field: str) -> str:
    block = row.get(block_key)
    if not isinstance(block, dict):
        return ""
    v = block.get(field)
    return v if isinstance(v, str) and v else ""


# ── individual checks — each is a fixed predicate, TR-8's rule ───────────

#: (block, field, target kind) for every reference shape a trigger's
#: `action`/`condition` can carry (`triggers.py`'s `_REF_FIELD`). Checking
#: all four regardless of the block's own `kind` is safe: `_ref` returns
#: "" for a field that block shape does not use.
_TRIGGER_REFS: tuple[tuple[str, str, str], ...] = (
    ("action", "agent", "agent"), ("action", "workflow", "workflow"),
    ("condition", "agent", "agent"), ("condition", "integration", "integration"),
)


def _disabled_reference_findings(trigger_rows: list[dict[str, Any]]) -> list[Finding]:
    """Stale: a trigger's `action`/`condition` names an item that is now
    `enabled: false`. Nothing refuses this at write time (§2.12 PR-14 warns,
    never blocks; a trigger may also simply outlive the thing it named) —
    the audit is where it becomes visible again."""
    out: list[Finding] = []
    for row in trigger_rows:
        for block_key, field, kind in _TRIGGER_REFS:
            slug = _ref(row, block_key, field)
            if not slug:
                continue
            target = ext_index.get(kind, slug)
            if target is not None and target.get("enabled") is False:
                out.append(Finding(
                    category="stale", area="trigger", slug=str(row.get("slug")),
                    name=_display(row),
                    message=(f"trigger {_display(row)!r} {block_key}s "
                             f"{kind} {_display(target)!r}, which is disabled — "
                             f"nothing happens when it fires until that changes")))
    return out


def _never_ok_integration_findings(trigger_rows: list[dict[str, Any]]) -> list[Finding]:
    """The design's flagship example: a trigger whose condition checks an
    integration that has never once probed ok, phrased with the extra
    "nothing else references it" clause when the trigger's own action names
    an agent that nothing else — another trigger or a workflow step —
    names either (`references.what_references`, correctly keyed by target
    kind for both areas)."""
    out: list[Finding] = []
    for row in trigger_rows:
        integ_slug = _ref(row, "condition", "integration")
        if not integ_slug:
            continue
        integ = ext_index.get("integration", integ_slug)
        if integ is None:
            continue
        status = integration_probe.status_of(integ_slug)
        if status.get("ever_ok"):
            continue

        agent_slug = _ref(row, "action", "agent")
        agent = ext_index.get("agent", agent_slug) if agent_slug else None
        self_ref = f"trigger:{row.get('slug')}"
        other_refs = [r for r in references.what_references("agent", agent_slug)
                      if r != self_ref] if agent_slug else []
        unreferenced = agent is not None and not other_refs

        if unreferenced:
            message = (f"trigger {_display(row)!r} fires {_display(agent)!r}, "
                       f"which nothing else references, through "
                       f"{_display(integ)!r}, which has never probed ok")
        else:
            message = (f"trigger {_display(row)!r}'s condition checks "
                       f"{_display(integ)!r}, which has never probed ok")
        out.append(Finding(category="costly", area="trigger",
                           slug=str(row.get("slug")), name=_display(row),
                           message=message))
    return out


def _costly_schedule_findings(trigger_rows: list[dict[str, Any]]) -> list[Finding]:
    """The mechanical cost rule (design §3.4.1): a schedule firing more
    often than `_COSTLY_AGENT_INTERVAL_S` with an agent condition is a
    model call on a clock. Carries `dismissed` directly off the trigger's
    own `dismissed_warnings` — this IS the finding TR-9's "never show again"
    silences on screen, still here because it is still true."""
    out: list[Finding] = []
    for row in trigger_rows:
        source = row.get("trigger_source")
        condition = row.get("condition")
        if not isinstance(source, dict) or not isinstance(condition, dict):
            continue
        if source.get("kind") != "schedule" or condition.get("kind") != "agent":
            continue
        interval = source.get("interval_s")
        if not isinstance(interval, int) or isinstance(interval, bool) \
                or interval >= _COSTLY_AGENT_INTERVAL_S:
            continue
        dismissed_list = row.get("dismissed_warnings")
        dismissed = isinstance(dismissed_list, list) and "cost" in dismissed_list
        tail = ", dismissed once already" if dismissed else ""
        out.append(Finding(
            category="costly", area="trigger", slug=str(row.get("slug")),
            name=_display(row),
            message=(f"trigger {_display(row)!r} checks an agent every "
                     f"{interval}s — that is a model call on a clock{tail}"),
            dismissed=dismissed))
    return out


# ── workflow checks (task 71) ────────────────────────────────────────────

#: Mirrors `workflow_step_agent.py`'s private `_STEP_REF_FIELDS` — which
#: field on a step of a given kind names which target kind. Duplicated
#: here rather than imported for the same reason `_TRIGGER_REFS` above
#: duplicates `triggers.py`'s private `_REF_FIELD`: reaching into another
#: module's underscored names couples this module to their internal
#: layout instead of their public contract.
_WORKFLOW_STEP_REFS: dict[str, tuple[tuple[str, str], ...]] = {
    "agent": (("agent", "agent"), ("surface", "surface")),
    "skill": (("skill", "skill"), ("surface", "surface")),
    "checkpoint": (("surface", "surface"),),
    "call": (("integration", "integration"),),
    "notify": (("surface", "surface"),),
    "wait": (("trigger", "trigger"),),
}


def _iter_workflow_steps(steps: Any):
    """Every step in a workflow's own list, recursing into a `loop`
    step's contained `body` — a reference inside a loop body is still a
    reference of the whole workflow. Mirrors `workflow_step_agent.py`'s
    private `_iter_steps`."""
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        yield step
        if step.get("kind") == "loop" and isinstance(step.get("body"), list):
            yield from _iter_workflow_steps(step["body"])


def _workflow_step_reference_findings(workflow_rows: list[dict[str, Any]]) -> list[Finding]:
    """A step naming an agent, skill, integration, surface or trigger that
    no longer exists — genuinely orphaned, the target was deleted out from
    under it — or one that still exists but is `enabled: false`, the same
    "nothing happens" gap `_disabled_reference_findings` covers for
    triggers, generalised to a workflow step's own reference fields
    (`_WORKFLOW_STEP_REFS` above)."""
    out: list[Finding] = []
    for row in workflow_rows:
        for step in _iter_workflow_steps(row.get("steps")):
            fields = _WORKFLOW_STEP_REFS.get(step.get("kind"), ())
            for field_name, kind in fields:
                slug = step.get(field_name)
                if not isinstance(slug, str) or not slug:
                    continue
                target = ext_index.get(kind, slug)
                step_id = step.get("id") or "?"
                if target is None:
                    out.append(Finding(
                        category="stale", area="workflow",
                        slug=str(row.get("slug")), name=_display(row),
                        message=(f"workflow {_display(row)!r}'s step "
                                 f"{step_id!r} references {kind} {slug!r}, "
                                 f"which no longer exists")))
                elif target.get("enabled") is False:
                    out.append(Finding(
                        category="stale", area="workflow",
                        slug=str(row.get("slug")), name=_display(row),
                        message=(f"workflow {_display(row)!r}'s step "
                                 f"{step_id!r} references {kind} "
                                 f"{_display(target)!r}, which is disabled")))
    return out


def _workflow_agent_never_ok_findings(workflow_rows: list[dict[str, Any]]) -> list[Finding]:
    """The design's flagship example (§2.12), generalised to Workflows: a
    `call` step checks an integration that has never once probed ok,
    phrased with the "nothing else references it" clause when the same
    workflow's `agent` step names an agent that task 58's `references.py`
    registration (correctly keyed by target kind) shows nothing else
    points at."""
    out: list[Finding] = []
    for row in workflow_rows:
        wf_slug = str(row.get("slug"))
        self_ref = f"workflow:{wf_slug}"
        integ_slugs: list[str] = []
        agent_slugs: list[str] = []
        for step in _iter_workflow_steps(row.get("steps")):
            kind = step.get("kind")
            if kind == "call" and isinstance(step.get("integration"), str) \
                    and step["integration"]:
                integ_slugs.append(step["integration"])
            elif kind == "agent" and isinstance(step.get("agent"), str) \
                    and step["agent"]:
                agent_slugs.append(step["agent"])

        for integ_slug in integ_slugs:
            integ = ext_index.get("integration", integ_slug)
            if integ is None:
                continue
            status = integration_probe.status_of(integ_slug)
            if status.get("ever_ok"):
                continue

            unreferenced_agent: dict[str, Any] | None = None
            for agent_slug in agent_slugs:
                agent = ext_index.get("agent", agent_slug)
                if agent is None:
                    continue
                refs = [r for r in references.what_references("agent", agent_slug)
                        if r != self_ref]
                if not refs:
                    unreferenced_agent = agent
                    break

            if unreferenced_agent is not None:
                message = (f"workflow {_display(row)!r} runs "
                           f"{_display(unreferenced_agent)!r}, which nothing "
                           f"else references, through {_display(integ)!r}, "
                           f"which has never probed ok")
            else:
                message = (f"workflow {_display(row)!r}'s call step checks "
                           f"{_display(integ)!r}, which has never probed ok")
            out.append(Finding(category="costly", area="workflow",
                               slug=wf_slug, name=_display(row),
                               message=message))
    return out


def _workflow_failure_flag_findings(workflow_rows: list[dict[str, Any]]) -> list[Finding]:
    """Task 66 (`workflowfailure`) is concurrently building the
    three-consecutive-failed-runs flag (design-workflows.md:1027: "flagged
    for the [Extensions] audit rather than disabled automatically"). It
    does not exist on this branch. **The field this reads is
    `flagged_for_audit`** — a boolean set directly on the workflow's own
    row, the same way a trigger's `dismissed_warnings` is a persisted
    envelope field rather than runtime engine state (see
    `_costly_schedule_findings` above): the audit only ever reads
    `ext_index` rows, never a runtime store, so a flag it can see has to
    live there. Absence, `None`, or a falsy value all read as "not
    flagged" — nothing here computes the streak itself, and nothing here
    imports `workflow_failure`."""
    out: list[Finding] = []
    for row in workflow_rows:
        if not row.get("flagged_for_audit"):
            continue
        out.append(Finding(
            category="failing", area="workflow",
            slug=str(row.get("slug")), name=_display(row),
            message=(f"workflow {_display(row)!r} has failed on its last "
                     f"three consecutive runs")))
    return out


def _dismissed_warning_findings(
        areas_rows: dict[str, list[dict[str, Any]]]) -> list[Finding]:
    """Any item, any area, carrying a `dismissed_warnings` entry the
    mechanical checks above do not already cover. Forward-compatible by
    construction: a warning key this module has never heard of still gets a
    line, generically worded, rather than silently vanishing."""
    out: list[Finding] = []
    for area, rows in areas_rows.items():
        for row in rows:
            dismissed = row.get("dismissed_warnings")
            if not isinstance(dismissed, list):
                continue
            for key in dismissed:
                if not isinstance(key, str) or not key or key in _HANDLED_WARNING_KEYS:
                    continue
                out.append(Finding(
                    category="costly", area=area, slug=str(row.get("slug")),
                    name=_display(row),
                    message=(f"{area} {_display(row)!r} dismissed "
                             f"{_WARNING_LABEL.get(key, key)} — the cost is "
                             f"still being paid, it is only not being said "
                             f"out loud"),
                    dismissed=True))
    return out


def _forgotten_findings(
        areas_rows: dict[str, list[dict[str, Any]]]) -> list[Finding]:
    """An enabled, non-system item nobody has touched in `_FORGOTTEN_S`.

    Prefers `last_used_at` (`vori/extensions/last_used.py`, task 47's
    cross-cutting field, wired into a real use at each of four call sites)
    over `updated_at` (every row's file mtime — moves on an *edit*, not a
    use) when the item genuinely has one. The two are different claims and
    the message says which one it is standing on: "has not been used in N
    days" is a fact about USE, "has never been used" plus how long ago it
    was last EDITED is a much weaker claim — an item nobody has touched
    since it was written may simply be new, or may never have found its
    moment, and reading that the same way as "was used constantly, then
    stopped four months ago" is exactly the guess decision 9 exists to
    replace.
    """
    now = time.time()
    out: list[Finding] = []
    for area, rows in areas_rows.items():
        for row in rows:
            if row.get("system") is True or row.get("enabled") is False:
                continue
            used = row.get("last_used_at")
            has_use = isinstance(used, (int, float)) and used > 0
            last = used if has_use else row.get("updated_at")
            if not isinstance(last, (int, float)) or last <= 0:
                continue
            age = now - last
            if age < _FORGOTTEN_S:
                continue
            days = int(age // 86400)
            if has_use:
                message = (f"{area} {_display(row)!r} has not been used in "
                           f"{days} days")
            else:
                message = (f"{area} {_display(row)!r} has never been used — "
                           f"last edited {days} days ago")
            out.append(Finding(
                category="forgotten", area=area, slug=str(row.get("slug")),
                name=_display(row), message=message))
    return out


def _overlapping_findings(
        areas_rows: dict[str, list[dict[str, Any]]]) -> list[Finding]:
    """Two or more enabled DELEGATE-kind items with the identical use-when
    line (normalised on whitespace and case): whichever was used more
    recently always wins the tie (decision doc, "two surfaces both match"),
    so the others may never fire at all."""
    buckets: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for area, rows in areas_rows.items():
        if area not in _OVERLAP_KINDS:
            continue
        for row in rows:
            if row.get("enabled") is False:
                continue
            use_when = " ".join(str(row.get("use_when") or "").split()).lower()
            if not use_when:
                continue
            buckets.setdefault(use_when, []).append((area, row))

    out: list[Finding] = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        for i, (area, row) in enumerate(members):
            others = ", ".join(f"{a}:{_display(r)}"
                               for j, (a, r) in enumerate(members) if j != i)
            out.append(Finding(
                category="overlapping", area=area, slug=str(row.get("slug")),
                name=_display(row),
                message=(f"{area} {_display(row)!r} shares its use-when with "
                         f"{others} — only the most recently used one will "
                         f"ever be picked")))
    return out


# ── the pass ──────────────────────────────────────────────────────────────

def compute(areas: Sequence[str] | None = None) -> list[Finding]:
    """One read-only pass. Never touches a writer, never reads a runtime
    file it could confuse for one — `integration_probe.status_of` reads a
    machine-local verdict cache, not the vault."""
    requested = list(areas) if areas else list(DEFAULT_AREAS)
    areas_rows = {area: ext_index.list(area) for area in requested}
    trigger_rows = areas_rows.get("trigger", [])
    workflow_rows = areas_rows.get("workflow", [])

    findings: list[Finding] = []
    if trigger_rows:
        findings.extend(_disabled_reference_findings(trigger_rows))
        findings.extend(_never_ok_integration_findings(trigger_rows))
        findings.extend(_costly_schedule_findings(trigger_rows))
    if workflow_rows:
        findings.extend(_workflow_step_reference_findings(workflow_rows))
        findings.extend(_workflow_agent_never_ok_findings(workflow_rows))
        findings.extend(_workflow_failure_flag_findings(workflow_rows))
    findings.extend(_dismissed_warning_findings(areas_rows))
    findings.extend(_forgotten_findings(areas_rows))
    findings.extend(_overlapping_findings(areas_rows))
    return findings


def render_label(findings: list[Finding]) -> str:
    if not findings:
        return "audit: nothing stale, overlapping, forgotten or costly"
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.category] = counts.get(f.category, 0) + 1
    dismissed = sum(1 for f in findings if f.dismissed)
    parts = ", ".join(f"{n} {cat}" for cat, n in counts.items())
    tail = f" ({dismissed} previously dismissed)" if dismissed else ""
    return f"audit: {len(findings)} findings — {parts}{tail}"


def render_component(findings: list[Finding]) -> dict[str, Any]:
    """A scratchpad-ready component (`vori/components.py`'s `markdown`
    type). Pushing it is not this module's job — task 40 wires the button
    through `vori/screen.py`'s `show_component`."""
    if not findings:
        text = ("Nothing stale, overlapping, forgotten or costly across "
                "the areas audited.")
    else:
        lines = ["| area | category | item | finding |", "|---|---|---|---|"]
        for f in findings:
            flag = " (dismissed)" if f.dismissed else ""
            lines.append(f"| {f.area} | {f.category}{flag} | {f.name} | {f.message} |")
        text = "\n".join(lines)
    return {"type": "markdown", "title": "Extensions audit", "text": text}


def run(areas: Sequence[str] | None = None) -> dict[str, Any]:
    """`ext audit [--area <a>]…`'s whole answer: `{areas, findings,
    component, label}`. Changes nothing — a real finding becomes a task,
    which is durable on its own (§2.12)."""
    findings = compute(areas)
    return {
        "areas": list(areas) if areas else list(DEFAULT_AREAS),
        "findings": [f.as_dict() for f in findings],
        "component": render_component(findings),
        "label": render_label(findings),
    }
