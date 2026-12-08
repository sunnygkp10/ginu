"""Step kinds 1 and 2 — `agent` and `skill` (Extensions design §3.5.2,
implementation task 58 `workflowagent`).

`agent`: `{agent, prompt, mode: worker|inline, output, surface}`. `worker`
spawns a real task through the existing pool (`vori/workers.py`'s
`WorkerPool.spawn`), tagged `source: "workflow:<slug>"` so it appears on
the Tasks board hidden by default (decision 10b — task 67 wires the
actual hiding, this task only has to stamp the tag). `inline` is a bare,
contextless call through `vori/oneshot.py` — no tools, no worktree, no
MCP — because a sweep every ten minutes cutting a git worktree an hour to
do arithmetic is not what the design wants.

`skill`: the same idea naming a skill instead of an agent. **Never
inlined** (SK-15, no exception for this caller): the brief names the
skill by slug, and the worker's own CLI loads `SKILL.md`'s body when it
resolves that reference. This module never opens a skill file.

**`output` is the one piece of real engineering the ten kinds need**
(WF-21): an agent (or a worker running a skill) answers in prose, and
prose is not something a `branch` can test or a `loop` can iterate. When a
step declares `output`, its prompt is asked to end with one structured
line, and `derive_output` is the one place that line is parsed back into
`.text` (everything before it) and `.json` (that line, parsed) — used
immediately for an `inline` step, and later by the runner (task 65) once
a `worker`-mode step's spawned task finishes and its handover text is
read back.

**Two seams this task depends on but does not own:**

- **Task 57 (`workflowdata`)** owns `{{…}}` reference resolution. Every
  function below takes a `resolve: Callable[[str], str]` that a caller
  hands in; it defaults to the identity function. TODO(task 57
  workflowdata): once that module exists, callers (task 65's runner)
  should pass its real resolver instead of relying on the default.
- **Task 56 (`workflowvalidate`)** owns the save-time validation pass and
  its `register_step_kind`/`register_referrer`-shaped extension points.
  It is developed on a parallel branch and may not be merged onto this
  one yet, so the import below is guarded exactly the way
  `triggers.py` guards its own `references` import for the same reason —
  once it lands, `register()` wires the extra `output`-field check in
  with no further change here.

**The references scanner** (task 14's `vori/extensions/references.py`
mechanism): a workflow can name an agent, a skill, an integration, a
surface or a trigger from several step kinds, not just the two this task
builds the real semantics for — `checkpoint`/`call`/`notify`'s fields are
already fixed by the design (§3.5.2) even though their own execution
lands with tasks 60-62. Scanning statically for those field names is not
the same as owning those kinds' behaviour, so one scanner here (rather
than one per later task, which is exactly the fragmentation
`references.py`'s own docstring warns against) answers "what references
this" for all five target kinds, correctly keyed by the kind being
pointed AT — the same fix later applied to `triggers.py`'s own
registration, which used to be keyed by the referrer's own kind instead.
`wait`'s `trigger` field (task 62, `workflowio`) is the fifth: added here
rather than as a second scanner in that task's own module, per the
paragraph above.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from .. import oneshot

#: `agent` step `mode` (§3.5.2 kind 1).
AGENT_MODES: tuple[str, ...] = ("worker", "inline")

_Resolver = Callable[[str], str]


def _identity(text: str) -> str:
    return text


#: Appended to a step's prompt/brief when `output` is declared. Kept to
#: one line so a fenced code block, or prose that happens to contain a
#: brace, doesn't get mistaken for it — `derive_output` only ever looks at
#: the LAST line.
_OUTPUT_INSTRUCTION = (
    "\n\nWhen you are completely done, add exactly one more line after "
    "everything else: a single JSON object holding the result in "
    "structured form, with nothing else on that line."
)


#: What a workflow-spawned lane cannot see or must not do, said once in
#: every worker brief rather than discovered mid-step (the first live run's
#: verify steps "checked" a branch the dev server was not serving).
WORKER_ENVIRONMENT_NOTE = (
    "Where you can and cannot look: http://localhost:5173 is the live app's "
    "dev server and it serves some other checkout, not your worktree branch — it "
    "will not show your changes, and you must never start, stop or touch it. To "
    "SEE your branch's UI, use the shared helper `vori-web/scripts/verify-serve.mjs` "
    "(`withVerifyApp({worktree, route}, async ({page}) => ...)`): it serves your "
    "own worktree on a spare port with no backend, blocks every socket, and "
    "`injectState(page, {acts, queries, slices})` feeds the real screens through "
    "vite's module graph (`useWiredStore.getState().setFromHello` with every "
    "slice at 0, then `sliceStores[k].getState().apply(data, 1)`). It closes its "
    "server and its one headless browser in a finally; run one browser at a "
    "time. In your report say plainly which parts of the change you could not "
    "see. Do not click-test the live app on 5173: it is wired to the real "
    "conversation, Work register and task board. If you ever must, every click "
    "goes through `scripts/ui_click_denylist.mjs` (`safeClick`, `denyLabel`) and "
    "never presses session controls (pause, mute, incognito, stop), Run on a "
    "Work task, or the remove/done controls on the register. "
    "If you are a verify step and cannot complete the visual check you were "
    "asked for, do not keep trying and do not guess: end your report with one "
    "line, `NEEDS-HUMAN: <what you could not see and why>`. The run stops there "
    "and tells a person; a verify that goes quiet holds the whole run."
)

#: Added to the brief of a worker step that holds a `lock` (workflow
#: redesign §5.2, D19/D20). A lock is how a workflow serialises merges into
#: a shared branch, and this is the pattern such a step follows: the shared
#: branch only ever moves to a tested commit, by one step at a time, and a
#: conflict is reported, never resolved by the merging agent.
LOCKED_STEP_NOTE = (
    "You hold the workflow lock `{lock}` while this step runs; no other step "
    "that names it can start until you finish, so finish promptly and do not "
    "wait on anything you do not need. If this step merges into a shared "
    "branch, follow this pattern exactly. In your worktree: merge the shared "
    "branch into this step's branch (a plain merge, never a rebase). If it "
    "conflicts, abort the merge and answer no, naming the conflicting files; "
    "never resolve a conflict yourself. Run the fast checks. If they fail, "
    "answer no with what failed. Otherwise fast-forward the shared branch to "
    "the result (`git merge --ff-only`, never a force) and answer yes with "
    "the new sha. End with one JSON line: "
    '{{"pass": "yes"|"no", "sha": "<sha or empty>", "why": "<one sentence>"}}.'
)

#: The line a verify worker ends its report with when it cannot finish the
#: visual check. The runner reads it back (`needs_human_reason`).
NEEDS_HUMAN_MARKER = "NEEDS-HUMAN:"


def is_verify_step(step: dict[str, Any]) -> bool:
    """A step whose job is to look at the result: the `verify` agent role,
    or any step that says so with `verify: true`."""
    return (str(step.get("agent") or "").strip().lower() == "verify"
            or bool(step.get("verify")))


def needs_human_reason(text: str) -> str | None:
    """The reason on a `NEEDS-HUMAN:` line of a handover, or None. Matched
    at the start of a line only, so prose that mentions the marker (or a
    quoted brief) is not mistaken for the worker raising it."""
    for line in str(text or "").splitlines():
        stripped = line.strip().lstrip("*_`> ").strip()
        if stripped.upper().startswith(NEEDS_HUMAN_MARKER):
            return stripped[len(NEEDS_HUMAN_MARKER):].strip(" *_`") or "a visual check could not be completed"
    return None


def standing_notes_block(notes: list[str] | None) -> str:
    """Rules added to a run while it was running (`ext workflow note`),
    repeated at the top of every later step's brief — a rule said once
    mid-run otherwise reaches only the steps already in flight."""
    items = [str(n).strip() for n in (notes or []) if str(n).strip()]
    if not items:
        return ""
    return ("Standing notes for this run — rules added while it ran; follow "
            "them:\n" + "\n".join(f"- {n}" for n in items) + "\n\n")


#: What `earlier` carries when the stopped attempt left no branch.
NO_EARLIER_BRANCH = "-"


def earlier_attempt_line(branch: str) -> str:
    """The line a step's brief opens with when an earlier attempt at it
    was stopped part-way by "pause now" (workflow redesign §5.1)."""
    if not branch:
        return ""
    if branch == NO_EARLIER_BRANCH:
        return ("An earlier attempt at this step was stopped part-way before "
                "it left a branch. Start fresh.\n\n")
    return (f"An earlier attempt at this step was stopped part-way; its "
            f"commits are on branch {branch}. Start from there.\n\n")


def _augment_prompt(prompt: str, *, wants_output: bool,
                    notes: list[str] | None = None, worker: bool = False,
                    earlier: str = "", lock: str = "") -> str:
    out = prompt + _OUTPUT_INSTRUCTION if wants_output else prompt
    head = earlier_attempt_line(earlier) + standing_notes_block(notes)
    tail = f"\n\n{WORKER_ENVIRONMENT_NOTE}" if worker else ""
    if worker and lock:
        tail += "\n\n" + LOCKED_STEP_NOTE.format(lock=lock)
    return head + out + tail


def derive_output(step: dict[str, Any], raw_text: str) -> tuple[str, Any]:
    """WF-21. `raw_text` unchanged, `None` for `.json`, when the step
    never declared `output` or has no text yet (a `worker`-mode step
    whose task hasn't finished). Otherwise: the last line is parsed as
    JSON; on success `.text` is everything before it, `.json` that value.
    A model that ignored the instruction, or produced something that
    isn't valid JSON on that last line, degrades to the whole text with
    `.json: None` — `output` asks for structure, it does not enforce a
    schema the agent could get wrong in a way that breaks the run."""
    if not step.get("output") or not raw_text:
        return raw_text, None
    lines = raw_text.rstrip().splitlines()
    if not lines:
        return raw_text, None
    try:
        data = json.loads(lines[-1])
    except (ValueError, TypeError):
        return raw_text, None
    return "\n".join(lines[:-1]).strip(), data


@dataclass
class StepResult:
    """What `run_agent_step`/`run_skill_step` hand back. `mode ==
    "inline"` fills `text`/`json` immediately; `mode == "worker"` only
    fills `label` — the spawned task's own `text`/`json` arrive once it
    finishes, via `derive_output` called again on its handover."""

    mode: str
    label: str = ""
    text: str = ""
    json: Any = None


def _placement(step: dict[str, Any]) -> dict[str, str]:
    """The step's optional `project`, as the spawn's placement-only binding
    (workspace-boundaries T6b): it decides which repo the lane runs in and
    claims no `tasks.md` line, since a workflow runs again and again. The
    pool resolves and refuses it — an unknown project never widens."""
    project = str(step.get("project") or "").strip()
    # a workflow cannot wait on a person: a "which repo?" refuses the step
    # rather than leaving a blocked card the run no longer watches
    return {"place_project": project, "on_ask": "refuse"} if project \
        else {"on_ask": "refuse"}


def _step_label(workflow_slug: str, step: dict[str, Any], run_id: str) -> str:
    return f"wf-{workflow_slug}-{step.get('id') or 'step'}-{run_id}"


def run_agent_step(step: dict[str, Any], *, workflow_slug: str, run_id: str,
                    pool: Any = None, resolve: _Resolver | None = None,
                    notes: list[str] | None = None, earlier: str = "") -> StepResult:
    """Kind 1. `pool` is a `vori.workers.WorkerPool` — required for
    `mode: worker` (the default), unused and optional for `mode: inline`.
    Raises `ValueError` for an unknown `mode` or a `worker` mode with no
    pool, and re-raises `pool.spawn`'s own failure message as
    `RuntimeError` rather than swallowing it, since a step that silently
    never ran is worse than one that fails loudly."""
    resolve = resolve or _identity
    mode = step.get("mode") or "worker"
    if mode not in AGENT_MODES:
        raise ValueError(f"agent step mode must be one of {AGENT_MODES}, not {mode!r}")

    wants_output = bool(step.get("output"))
    prompt = _augment_prompt(resolve(str(step.get("prompt") or "")),
                             wants_output=wants_output, notes=notes,
                             worker=(mode == "worker"), earlier=earlier,
                             lock=str(step.get("lock") or ""))

    if mode == "inline":
        text = oneshot.run(prompt)
        out_text, out_json = derive_output(step, text)
        return StepResult(mode="inline", text=out_text, json=out_json)

    if pool is None:
        raise ValueError(
            "a worker-mode agent step needs a WorkerPool to spawn into")
    label = _step_label(workflow_slug, step, run_id)
    ok, detail = pool.spawn(label, prompt, role=str(step.get("agent") or ""),
                            title=str(step.get("title") or ""),
                            source=f"workflow:{workflow_slug}",
                            **_placement(step))
    if not ok:
        raise RuntimeError(detail)
    return StepResult(mode="worker", label=detail)


def run_skill_step(step: dict[str, Any], *, workflow_slug: str, run_id: str,
                    pool: Any, resolve: _Resolver | None = None,
                    notes: list[str] | None = None, earlier: str = "") -> StepResult:
    """Kind 2. Always a real worker — a skill's own tooling (the CLI
    resolving `/`<slug>`` and loading `SKILL.md`) only exists inside a
    live worker session, never inline. The brief this builds names the
    skill by slug only; it never reads the skill's file, which is what
    makes "never inlined" (SK-15) true by construction rather than by
    convention."""
    resolve = resolve or _identity
    if pool is None:
        raise ValueError("a skill step needs a WorkerPool to spawn into")
    skill = str(step.get("skill") or "")
    extra = resolve(str(step.get("prompt") or "")).strip()
    brief = f"Use the `{skill}` skill." + (f" {extra}" if extra else "")
    brief = _augment_prompt(brief, wants_output=bool(step.get("output")),
                            notes=notes, worker=True, earlier=earlier,
                            lock=str(step.get("lock") or ""))
    label = _step_label(workflow_slug, step, run_id)
    ok, detail = pool.spawn(label, brief, title=str(step.get("title") or ""),
                            source=f"workflow:{workflow_slug}",
                            **_placement(step))
    if not ok:
        raise RuntimeError(detail)
    return StepResult(mode="worker", label=detail)


# ── the references scanner (task 14's mechanism) ─────────────────────────

#: Which field on a step of a given kind names which target kind. Mirrors
#: the field names fixed by design §3.5.2 for every kind that can name an
#: agent, skill, integration or surface — not just the two this task
#: builds the execution semantics for (see module docstring).
_STEP_REF_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "agent": (("agent", "agent"), ("surface", "surface")),
    "skill": (("skill", "skill"), ("surface", "surface")),
    "checkpoint": (("surface", "surface"),),
    "call": (("integration", "integration"),),
    "notify": (("surface", "surface"),),
    "wait": (("trigger", "trigger"),),
}


def _iter_steps(steps: Any):
    """Every step in a workflow's own list, recursing into a `loop`
    step's contained `body` — the shape that keeps the graph top-to-bottom
    (§3.5.2 kind 5) also means a reference inside a loop body is still a
    reference of the whole workflow."""
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        yield step
        if step.get("kind") == "loop" and isinstance(step.get("body"), list):
            yield from _iter_steps(step["body"])


def _scan_step_references(target_kind: str, slug: str) -> list[str]:
    """`references.py`'s scanner contract: `target_kind` is handed back by
    the registry rather than closed over, since this one function is
    registered against all five kinds a step can name and needs to know
    which one a given call is asking about."""
    from . import workflows
    out: list[str] = []
    for row in workflows.list_workflows():
        for step in _iter_steps(row.get("steps")):
            fields = _STEP_REF_FIELDS.get(step.get("kind"), ())
            if any(ref_kind == target_kind and step.get(field_name) == slug
                   for field_name, ref_kind in fields):
                out.append(f"workflow:{row.get('slug')}")
                break
    return out


# ── registration ─────────────────────────────────────────────────────────

try:
    from . import workflow_validate as _workflow_validate
except ImportError:
    # TODO(task 56, `workflowvalidate`): lands on a parallel branch and may
    # not be merged onto this one yet. Once it is, this import resolves
    # and register() below adds the `output`-field check to its pass;
    # nothing else needs to change.
    _workflow_validate = None  # type: ignore[assignment]


def _check_output_field(step: dict[str, Any], where: str) -> tuple[list[str], list[str]]:
    if "output" in step and step["output"] not in (None, True, False):
        return [f"{where}.output: must be true or false"], []
    return [], []


BIND_REPO_HOW = (
    "bind one with `taskctl work project-edit <project> --repo <repo identity>` "
    "(the identity is the one on the product's repo artifact)")


def _check_placement(step: dict[str, Any], where: str) -> tuple[list[str], list[str]]:
    """Save-time twin of the spawn's placement. A worker-mode step is cut
    into a repo, and a workflow cannot answer "which repo?" mid-run — the
    run would fail on its first step (`on_ask: refuse`). So run the same
    `placement.resolve` the spawn will, with no caller folder, and turn
    its two questions into plain messages: no `project` at all, or a
    project whose product has several repos and none chosen.

    Silent when there is nothing to check against — inline mode, a
    read-only agent (it lives on the desk), a `{{…}}` project name that
    only resolves at run time, or no project vault this session."""
    if (step.get("mode") or "worker") != "worker":
        return [], []
    project = str(step.get("project") or "").strip()
    if "{{" in project:
        return [], []
    from .. import placement, roles, work as work_mod

    w = work_mod.current()
    if w is None:
        return [], []
    mandate = roles.CODE
    agent = str(step.get("agent") or "").strip()
    if agent:
        try:
            from .. import workers
            role = roles.get(agent, workers._team_table())
            if role is not None:
                mandate = role.mandate
        except Exception:
            pass
    if mandate == roles.READ_ONLY:
        return [], []
    where_ = placement.resolve(mandate=mandate, project=project, work=w,
                               caller_cwd="")
    if where_.ask == placement.ASK_WHICH_REPO or (where_.ask and not project):
        return [(
            f"{where}.project: this step runs in a repo, and with no project "
            f"it has none to use — the run would stop on its first step asking "
            f"\"Which repo should this go in?\". Set `project` to a project "
            f"that has a repo; {BIND_REPO_HOW}")], []
    if where_.ask:
        choices = where_.ask[len("Which repo for "):].split("? ", 1)[-1].rstrip("?")
        return [(
            f"{where}.project: {project} sits under a product with more than "
            f"one repo ({choices}) and is not bound to one, so the run would "
            f"stop asking which. Pick one: {BIND_REPO_HOW}")], []
    if where_.refusal:
        return [], [f"{where}.project: {where_.refusal}"]
    return [], []


def _check_step(step: dict[str, Any], where: str) -> tuple[list[str], list[str]]:
    """The one validator both kinds register: `register_step_kind` takes
    each kind's validators exactly once (the boot drift check counts)."""
    e1, w1 = _check_output_field(step, where)
    e2, w2 = _check_placement(step, where)
    return e1 + e2, w1 + w2


def register() -> None:
    """Wire the references scanner into task 14's registry, and — once
    task 56 has landed — this kind's extra field check into its
    validation pass. Not called at import, the same way every other
    area's `register()` isn't (a test importing this module for its
    execution functions must not have a side effect on either shared
    registry)."""
    from . import references as _references

    for target_kind in ("agent", "skill", "integration", "surface", "trigger"):
        _references.register_referrer(target_kind, _scan_step_references)

    if _workflow_validate is not None:
        _workflow_validate.register_step_kind("agent", _check_step)
        _workflow_validate.register_step_kind("skill", _check_step)
