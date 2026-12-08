"""Workflows proposed by agents (workflow redesign plan §5.3, guards G4–G12).

A lane may not write the vault, and workflows live in the vault. So a lane
that has designed a workflow PROPOSES it: one call, `ext workflow propose
<path>`, carrying the whole definition. The server checks it in full and
either refuses with every problem at once, so the agent can fix them and call
again, or stores it here and tells the user. Only the user accepts it
(`proposal-accept`, from the screen or the main session), and accepting
creates the workflow switched OFF. Switching it on is the ordinary on-switch.

**Where a proposal lives is the safety property** (G6). The store is
`~/.vori/workflows/proposals/<slug>.json` — outside the vault and outside the
workflow store. Nothing that lists, enables, triggers or runs workflows reads
this folder, so a proposal is inert by construction, not by a flag every code
path would have to remember. There is no `enable` and no `run` for one; the
only ways out are accept and reject (or the proposer withdrawing it).

**Ownership** (G7) is the caller the verb socket stamped (`vori/origin.py`):
`lane:<label>` for a task, `session` for the main session. A proposal is
replaced or withdrawn only by the caller that made it; an unknown lane
(`lane:?`) can propose but can never prove it owns anything.

Every write here is a single atomic file write under one lock. No function
in this module writes the vault except `accept`, and that only through
`workflows.create_workflow` with the user as the actor.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from . import envelope

#: G11 — no flooding. Named in every refusal that hits them.
MAX_PER_TASK = 3
MAX_OPEN = 20
MAX_STEPS = 200
MAX_BYTES = 256 * 1024

_LOCK = threading.RLock()


# ── where they live ──────────────────────────────────────────────────────

def proposals_dir() -> Path:
    """`~/.vori/workflows/proposals` — deliberately outside the vault and
    apart from the run-state files (G6)."""
    return storage_paths.home() / "workflows" / "proposals"


def _path(slug: str) -> Path:
    return proposals_dir() / f"{slug}.json"


def _owner(caller: Any) -> str:
    """The stamped caller as an owner key. An unstamped in-process call is
    the screen or the session itself, which is the user."""
    from .. import origin

    text = caller if isinstance(caller, str) else ""
    if origin.is_lane_caller(text):
        return text
    return origin.CALLER_SESSION


def _who(owner: str) -> str:
    """How an owner is named in words and in the audit: `lane:<label>` or
    `user`."""
    from .. import origin

    return owner if origin.is_lane_caller(owner) else "user"


def definition_hash(definition: dict[str, Any]) -> str:
    """G10: what was reviewed is what is accepted. Canonical JSON, so key
    order and whitespace never change it."""
    canon = json.dumps(definition, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False, default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _read(slug: str) -> dict[str, Any] | None:
    try:
        with open(_path(slug), encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def _write(rec: dict[str, Any]) -> None:
    from ..state.disk import write_json_atomic

    p = _path(rec["slug"])
    os.makedirs(p.parent, exist_ok=True)
    write_json_atomic(str(p), rec)


def _remove(slug: str) -> None:
    try:
        os.unlink(_path(slug))
    except FileNotFoundError:
        pass


def _all() -> list[dict[str, Any]]:
    d = proposals_dir()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        rec = _read(p.stem)
        if rec is not None and rec.get("slug") == p.stem:
            out.append(rec)
    return out


# ── reading what was sent ────────────────────────────────────────────────

def parse_definition(*, definition: Any = None, text: Any = None) -> dict[str, Any]:
    """The definition from a request: a JSON object as sent, or the text of
    the file the CLI read (YAML or JSON). The server never opens a path a
    lane names — `taskctl` reads the file in the lane's own process and
    sends what it read."""
    if definition is None and isinstance(text, str):
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise HandlerError(
                "invalid", f"this definition is {len(text.encode('utf-8')) // 1024} KB; "
                           f"a proposal may be at most {MAX_BYTES // 1024} KB")
        try:
            definition = json.loads(text)
        except ValueError:
            try:
                import yaml
                definition = yaml.safe_load(text)
            except Exception as e:
                raise HandlerError(
                    "invalid", f"the definition is neither JSON nor YAML: {e}")
    if not isinstance(definition, dict):
        raise HandlerError("invalid", "a proposal is one workflow definition, "
                                      "a mapping with name, start and steps")
    return definition


def _count_steps(steps: Any) -> int:
    if not isinstance(steps, list):
        return 0
    n = 0
    for s in steps:
        if isinstance(s, dict):
            n += 1
            for key in ("steps", "body"):
                n += _count_steps(s.get(key))
    return n


def _slug_for(definition: dict[str, Any]) -> str:
    slug = definition.get("slug")
    if isinstance(slug, str) and slug:
        if not envelope.SLUG_RE.match(slug):
            raise HandlerError(
                "invalid", f"slug: {slug!r} must be lowercase letters, digits "
                           f"and hyphens, at most {envelope.SLUG_MAX} characters")
        return slug
    name = str(definition.get("name") or "").strip()
    if not name:
        raise HandlerError("invalid", "name: required")
    slug = envelope.slugify(name)
    if not slug:
        raise HandlerError("invalid", f"name: {name!r} gives no usable slug")
    return slug


def _limit_problems(definition: dict[str, Any], owner: str, slug: str,
                    replacing: bool) -> list[str]:
    """G11, by name."""
    problems: list[str] = []
    size = len(json.dumps(definition, default=str).encode("utf-8"))
    if size > MAX_BYTES:
        problems.append(f"this definition is {size // 1024} KB; a proposal "
                        f"may be at most {MAX_BYTES // 1024} KB")
    steps = _count_steps(definition.get("steps"))
    if steps > MAX_STEPS:
        problems.append(f"this definition has {steps} steps; a proposal may "
                        f"have at most {MAX_STEPS}")
    if not replacing:
        others = [r for r in _all() if r.get("slug") != slug]
        mine = [r["slug"] for r in others if r.get("owner") == owner]
        if len(mine) >= MAX_PER_TASK:
            problems.append(
                f"{_who(owner)} already has {len(mine)} open proposals "
                f"({', '.join(sorted(mine))}); at most {MAX_PER_TASK} per task "
                f"— withdraw one first")
        if len(others) >= MAX_OPEN:
            problems.append(f"there are already {len(others)} open proposals; "
                            f"at most {MAX_OPEN} may wait for review at once")
    return problems


#: G4 — a step field naming another item, and the kind it names. Every one
#: of these must already exist: a proposal may use what the user has, never
#: bring something new in by reference.
_REFS: tuple[tuple[str, str, str], ...] = (
    ("agent", "agent", "agent"),
    ("skill", "skill", "skill"),
    ("subflow", "workflow", "workflow"),
)


def _walk_steps(steps: Any, where: str = "steps"):
    """Every step dict, loop bodies included, with a readable location."""
    if not isinstance(steps, list):
        return
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        sid = step.get("id")
        here = f"step `{sid}`" if isinstance(sid, str) and sid else f"{where}[{i}]"
        yield step, here
        for key in ("steps", "body"):
            yield from _walk_steps(step.get(key), f"{here} {key}")


def _exists(kind: str, slug: str) -> bool | None:
    """True/False when the index can answer for `kind`; None when that kind
    is not registered this session — which a proposal check treats as
    "cannot confirm", i.e. a refusal, never as a pass."""
    from . import index as ext_index

    if not ext_index.knows(kind):
        return None
    return ext_index.get(kind, slug) is not None


def _as_env(definition: dict[str, Any], slug: str) -> dict[str, Any]:
    """The envelope `create_workflow` would build from this definition, so
    the check here and the write at accept see the same thing."""
    from . import workflows

    return {
        "kind": workflows.KIND,
        "slug": slug,
        "name": str(definition.get("name") or "").strip(),
        "use_when": str(definition.get("use_when") or ""),
        "enabled": False,
        "system": False,
        "products": list(definition.get("products") or []),
        "description": str(definition.get("description") or ""),
        "inputs": definition.get("inputs") if definition.get("inputs") is not None else [],
        "outputs": definition.get("outputs") if definition.get("outputs") is not None else [],
        "vars": definition.get("vars") if definition.get("vars") is not None else [],
        "trigger": None,
        "settings": workflows._settings_with_defaults(definition.get("settings")),  # noqa: SLF001
        "start": definition.get("start"),
        "steps": definition.get("steps") if definition.get("steps") is not None else [],
    }


def content_problems(definition: dict[str, Any], slug: str
                     ) -> tuple[list[str], list[str]]:
    """G4 and G5: `(problems, warnings)`, every one found, in one pass.

    G4 — what a proposal may not contain, because each is a way a
    definition reaches outside itself or runs outside a sandbox: a
    `trigger` block (it would start on its own), a step with `arms` (it
    would switch a trigger on), any `call` step (it runs a shell command
    inside Ginu, outside every lane sandbox), `enabled`/`system`/`source`
    set by the caller, a slug that already names a workflow, and an agent,
    skill or workflow that does not exist. A `subflow` to an existing
    workflow is allowed; review lists it under "Uses".

    G5 — a proposal is a valid workflow: the same envelope and area checks
    `create_workflow` runs, and the full `workflow_validate` pass. Its
    problems refuse; its warnings go back to the agent and are shown at
    review (the on-switch will still demand they are cleared).
    """
    from . import workflow_validate, workflows

    problems: list[str] = []
    warnings: list[str] = []

    if definition.get("trigger") not in (None, {}, ""):
        problems.append("trigger: a proposal may not carry a trigger — it would "
                        "start on its own; the user adds one after accepting")
    for field_name in ("enabled", "system"):
        if definition.get(field_name):
            problems.append(f"{field_name}: a proposal may not set it — accepting "
                            f"creates the workflow switched off and not a system one")
    if definition.get("source") not in (None, {}, ""):
        problems.append("source: a proposal may not set it — where it came "
                        "from is recorded when it is accepted")
    if workflows.get_workflow(slug) is not None:
        problems.append(f"slug: {slug!r} already names a workflow — a proposal "
                        f"creates a new one and never changes an existing one")

    for step, here in _walk_steps(definition.get("steps")):
        kind = step.get("kind")
        if kind == "call":
            problems.append(f"{here} is a call step — a proposal may not run "
                            f"commands; use an agent step")
        if step.get("arms") not in (None, [], ""):
            problems.append(f"{here} arms a trigger — a proposal may not switch "
                            f"triggers on")
        for ref_step_kind, field_name, ref_kind in _REFS:
            if kind != ref_step_kind:
                continue
            ref = step.get(field_name)
            if not isinstance(ref, str) or not ref:
                continue
            known = _exists(ref_kind, ref)
            if known is None:
                problems.append(f"{here} names the {ref_kind} `{ref}`, and "
                                f"{ref_kind}s cannot be checked this session")
            elif not known:
                problems.append(f"{here} names the {ref_kind} `{ref}`, which "
                                f"doesn't exist — a proposal may only use "
                                f"{ref_kind}s that already exist")

    env = _as_env(definition, slug)
    if not env["name"]:
        problems.append("name: required")
    stamped = dict(env, schema_version=envelope.EXT_SCHEMA,
                   created="2000-01-01T00:00:00Z", updated="2000-01-01T00:00:00Z")
    problems += envelope.validate_common(stamped)
    problems += workflows._validate_area_fields(env)  # noqa: SLF001
    report = workflow_validate.validate(env)
    problems += [p for p in report.problems if p not in problems]
    # A missing agent, skill or workflow is refused above in plainer words;
    # the validator's own warning about the same name would only repeat it.
    refs = _named_refs(definition)
    warnings += [w for w in report.warnings
                 if not ("doesn't exist" in w and any(f"`{r}`" in w for r in refs))]
    return problems, warnings


def _named_refs(definition: dict[str, Any]) -> set[str]:
    out = set()
    for step, _ in _walk_steps(definition.get("steps")):
        for ref_step_kind, field_name, _k in _REFS:
            if step.get("kind") == ref_step_kind and isinstance(step.get(field_name), str):
                out.add(step[field_name])
    return out


def uses(definition: dict[str, Any]) -> dict[str, list[str]]:
    """Every agent, skill, workflow, surface and project the definition
    names — the review banner's "Uses" (§4.6)."""
    found: dict[str, set[str]] = {}
    for step, _ in _walk_steps(definition.get("steps")):
        for field_name, kind in (("agent", "agent"), ("skill", "skill"),
                                 ("surface", "surface"), ("project", "project")):
            v = step.get(field_name)
            if isinstance(v, str) and v:
                found.setdefault(kind, set()).add(v)
        if step.get("kind") == "subflow" and isinstance(step.get("workflow"), str):
            found.setdefault("workflow", set()).add(step["workflow"])
    return {k: sorted(v) for k, v in sorted(found.items())}


def _summary(rec: dict[str, Any]) -> dict[str, Any]:
    d = rec.get("definition") or {}
    return {
        "slug": rec.get("slug"),
        "name": d.get("name") or rec.get("slug"),
        "task": rec.get("task") or "",
        "by": _who(str(rec.get("owner") or "")),
        "proposed_at": rec.get("proposed_at"),
        "updated_at": rec.get("updated_at"),
        "steps": _count_steps(d.get("steps")),
        "warnings": list(rec.get("warnings") or []),
        "hash": rec.get("hash"),
        "uses": uses(d),
    }


# ── the verbs ────────────────────────────────────────────────────────────

def propose(definition: dict[str, Any], *, caller: Any) -> dict[str, Any]:
    """Store a proposal, or replace the caller's own. Refuses with every
    problem found, joined, so one round trip shows the agent all of them."""
    from .. import origin

    owner = _owner(caller)
    slug = _slug_for(definition)
    with _LOCK:
        existing = _read(slug)
        if existing is not None:
            if existing.get("owner") != owner or owner == origin.CALLER_LANE_UNKNOWN:
                raise HandlerError(
                    "conflict", f"{slug!r} is already proposed by "
                                f"{_who(str(existing.get('owner') or ''))}; only they "
                                f"can replace it — propose under another slug")
        problems = _limit_problems(definition, owner, slug, existing is not None)
        more, warnings = content_problems(definition, slug)
        problems += more
        if problems:
            raise HandlerError("invalid", "; ".join(problems))
        now = time.time()
        rec = {
            "slug": slug,
            "definition": definition,
            "hash": definition_hash(definition),
            "owner": owner,
            "task": origin.caller_label(owner),
            "proposed_at": existing.get("proposed_at", now) if existing else now,
            "updated_at": now,
            "replaced": int(existing.get("replaced", 0)) + 1 if existing else 0,
            "warnings": warnings,
            "attention_id": (existing or {}).get("attention_id", ""),
        }
        _write(rec)
    audit("replace" if existing else "propose", slug, caller=owner,
          hash=rec["hash"], steps=_count_steps(definition.get("steps")))
    if existing is None:
        rec["attention_id"] = _raise_attention(rec)
        if rec["attention_id"]:
            with _LOCK:
                if (_read(slug) or {}).get("hash") == rec["hash"]:
                    _write(rec)
        who = f"{rec['task']}: " if rec["task"] else ""
        _news(f"{who}proposed a workflow, {slug} — "
              f"{_count_steps(definition.get('steps'))} steps, waiting for your review",
              slug)
    return {"ok": True, "slug": slug, "hash": rec["hash"], "warnings": warnings,
            "replaced": existing is not None}


def list_proposals() -> list[dict[str, Any]]:
    """Every open proposal, newest first."""
    return sorted((_summary(r) for r in _all()),
                  key=lambda s: -(s.get("updated_at") or 0))


def show(slug: str) -> dict[str, Any]:
    rec = _read(slug)
    if rec is None:
        raise HandlerError("not_found", f"no proposal {slug!r}")
    return {**_summary(rec), "definition": rec.get("definition") or {}}


def recheck(slug: str) -> dict[str, Any]:
    """`{problems, warnings}` for a stored proposal, run now — the world
    may have moved since it was proposed (an agent deleted, the slug
    taken). Accept runs the same check and refuses on any problem."""
    rec = _read(slug)
    if rec is None:
        return {"problems": [f"no proposal {slug!r}"], "warnings": []}
    problems, warnings = content_problems(dict(rec.get("definition") or {}), slug)
    return {"problems": problems, "warnings": warnings}


def withdraw(slug: str, *, caller: Any) -> dict[str, Any]:
    """The proposer takes it back. Same ownership check as replacing."""
    from .. import origin

    owner = _owner(caller)
    with _LOCK:
        rec = _read(slug)
        if rec is None:
            raise HandlerError("not_found", f"no proposal {slug!r}")
        if rec.get("owner") != owner or owner == origin.CALLER_LANE_UNKNOWN:
            raise HandlerError(
                "invalid", f"{slug!r} was proposed by "
                           f"{_who(str(rec.get('owner') or ''))}; only they can "
                           f"withdraw it")
        _remove(slug)
    audit("withdraw", slug, caller=owner, hash=str(rec.get("hash") or ""))
    _close_attention(rec, "dropped", "the task withdrew its proposal")
    return {"ok": True, "slug": slug, "withdrawn": True}


# ── telling people ───────────────────────────────────────────────────────

#: G12 — one JSON line per act, under `logs/proposals/`.
AUDIT_LOG = "proposals/workflows.jsonl"


def audit(event: str, slug: str, *, caller: Any, hash: str = "", **extra: Any) -> None:
    """G12: propose, replace, withdraw, accept and reject each leave a row
    naming the stamped caller (`lane:<label>` or `user`) and the definition
    hash. Never raises: the act already happened."""
    from ..storage import logs

    row = {"at": time.time(), "event": event, "slug": slug,
           "by": _who(_owner(caller)), "hash": hash}
    row.update({k: v for k, v in extra.items() if v not in (None, "")})
    try:
        logs.append(AUDIT_LOG, row)
    except Exception:
        pass


def audit_rows(n: int = 200) -> list[dict[str, Any]]:
    from ..storage import logs

    out = []
    for line in logs.tail(AUDIT_LOG, n):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _lane_run_id(task: str) -> str:
    if not task:
        return ""
    try:
        from .. import tasks
        rec = tasks.TaskStore().load(task)
        return str(getattr(rec, "run_id", "") or "") if rec is not None else ""
    except Exception:
        return ""


def _raise_attention(rec: dict[str, Any]) -> str:
    """One item, "Review the proposed workflow <slug>", for a NEW proposal
    only — a replacement is the same review. Sourced to the lane when its
    record resolves, else to the conversation. Returns the item id, or ""
    when the door refused (the proposal stands either way)."""
    try:
        from .. import attention, tasks

        task = str(rec.get("task") or "")
        run_id = _lane_run_id(task)
        steps = _count_steps((rec.get("definition") or {}).get("steps"))
        why = (f"{'task ' + repr(task) if task else 'an agent'} proposed it "
               f"({steps} steps); nothing in it can run until you accept it")
        kw: dict[str, Any] = dict(
            action=f"Review the proposed workflow {rec['slug']}", why=why,
            ref=f"workflow-proposal:{rec['slug']}")
        if run_id:
            kw.update(source_kind="lane", source_id=run_id)
        else:
            kw.update(source_kind="conversation")
        r = attention.raise_item(
            attention.AttentionStore(),
            resolver=attention.default_resolver(tasks.TaskStore()), **kw)
        return r.item.id if r.ok and r.item is not None else ""
    except Exception:
        return ""


def _close_attention(rec: dict[str, Any], state: str, note: str) -> None:
    item_id = str(rec.get("attention_id") or "")
    if not item_id:
        return
    try:
        from .. import attention

        store = attention.AttentionStore()
        item = store.load(item_id)
        if item is not None and item.state == "open":
            attention.close_item(store, item, state, "user", note)
    except Exception:
        pass

def _news(line: str, slug: str) -> None:
    """One line into the ordinary task news path — the same outbound the
    workflow runner's step news uses. Best effort: a proposal is never
    refused or lost because nobody was listening."""
    try:
        from . import workflow_runner
        from ..outbound import TASK

        eng = workflow_runner.runner()
        out = getattr(eng, "_outbound", None)
        if out is None:
            return
        out.push(line, source=TASK, tag="workflow-proposal", via_model=True,
                 ttl=0.0, ref=f"workflow-proposal:{slug}")
    except Exception:
        pass


# ── the user's two exits: accept and reject (G8, G9, G10) ────────────────

def _refuse_lane(verb: str, caller: Any) -> None:
    """G8's second check — the first is the lane allow-list in
    `verbs.on_ext`, which does not list these verbs."""
    from .. import origin

    if origin.is_lane_caller(caller if isinstance(caller, str) else ""):
        from .verbs import LANE_REFUSAL
        raise HandlerError("invalid", f"ext workflow proposal {verb}: {LANE_REFUSAL}")


def accept(slug: str, *, hash: str, caller: Any, writer) -> dict[str, Any]:
    """Create the workflow from the proposal, switched off, as the user.

    `hash` is what the reviewer's screen showed (G10): if the agent
    replaced the proposal since, this refuses rather than accepting
    something nobody read. The content checks run again, because the
    world may have moved — an agent it names deleted, the slug taken."""
    from . import workflows

    _refuse_lane("accept", caller)
    with _LOCK:
        rec = _read(slug)
        if rec is None:
            raise HandlerError("not_found", f"no proposal {slug!r}")
        if not hash or hash != rec.get("hash"):
            raise HandlerError("conflict", "this proposal changed, review it again")
        definition = dict(rec.get("definition") or {})
        problems, _warnings = content_problems(definition, slug)
        if problems:
            raise HandlerError("invalid", "; ".join(problems))
        fields = {k: v for k, v in definition.items()
                  if k not in ("enabled", "system", "source", "trigger")}
        fields["slug"] = slug
        source = {"kind": "lane", "task": rec.get("task") or "",
                  "proposed_at": rec.get("proposed_at"), "hash": rec.get("hash")}
        item = workflows.create_workflow(fields, writer=writer, actor="user",
                                         source=source)
        _remove(slug)
    audit("accept", slug, caller=caller, hash=str(rec.get("hash") or ""),
          task=rec.get("task") or "")
    _close_attention(rec, "done", "accepted, switched off")
    return {"ok": True, "item": item, "slug": slug}


def reject(slug: str, *, reason: str = "", caller: Any) -> dict[str, Any]:
    """Drop the proposal; the reason, if any, goes back to the task's news
    so the agent's work is answered rather than silently discarded."""
    _refuse_lane("reject", caller)
    with _LOCK:
        rec = _read(slug)
        if rec is None:
            raise HandlerError("not_found", f"no proposal {slug!r}")
        _remove(slug)
    reason = " ".join(str(reason or "").split())[:200]
    task = rec.get("task") or ""
    audit("reject", slug, caller=caller, hash=str(rec.get("hash") or ""),
          task=task, reason=reason)
    _close_attention(rec, "dropped", reason or "rejected")
    line = (f"{task}: " if task else "") + f"proposed workflow {slug} was rejected"
    if reason:
        line += f" — {reason}"
    _news(line, slug)
    return {"ok": True, "slug": slug, "rejected": True, "reason": reason}
