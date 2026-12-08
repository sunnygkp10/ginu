"""The execution half of a trigger's `action` (Extensions design §3.4.2,
implementation task 36 `triggeraction`). `triggers.py` (task 33) validates
the *shape* of `action` at save time and never runs anything; this module
is what actually happens once the (not yet built) engine — task 34,
`vori/triggers.py` — decides a trigger has fired.
Four action kinds reach here (the fourth, `attention`, raises an item
for the user through the attention door):
- **`task`** files a task onto the existing queue (`vori/workers.py`),
  tagged `source = "trigger:<slug>"`. Default posture is queue-and-tell —
  it shows up on the board and waits; only `action.act_now: true` spawns
  it without the user, via the same `run_queued` door a ▶ press already opens.
- **`call`** is bounded to the `ext` verb dispatcher
  (`vori/extensions/verbs.py:on_ext`) and nothing else — never a shell
  command (TR-14). `triggers.py._validate_action` already refused any
  `action.verb` that doesn't start with `"ext "`; this module is the one
  place that string is ever turned into a call, and the only function it
  is turned into is `on_ext`.
- **`workflow`** starts a workflow via the runner (`vori/extensions/workflow_runner`).
  Task 65 (`workflowrunner`) built both the runner and the seam for starting
  workflows; task 61 (`workflowcall`) landed the `call` step kind and its
  save-time rules — a trigger-started workflow can now be authored.
**Chain depth.** Every task a trigger files carries `chain_depth` — 0 for
a trigger reacting to a schedule, startup or file change, one more than
the task that caused it for a `task_finished` trigger reacting to a
trigger-filed task's completion. `CFG.TRIGGER_CHAIN_MAX` (default 3)
refuses once that would climb too high. Unbounded chains run away. The depth for a given firing is the caller's to
compute — this module reads a `TaskRecord.chain_depth` back for it
(`depth_after`) but never invents its own notion of "the current chain";
it only ever enforces the one number it's handed.

A workflow started by a trigger inherits the trigger's depth; its own steps
that file tasks pass that depth along as well, so a trigger → workflow → task
chain respects the same ceiling as a direct trigger → task chain.

TODO(task 34, `triggerengine`): `vori/triggers.py`'s scheduler is the
missing caller. Once it exists, for a fired trigger whose `condition` (if
any) has already passed, it should call:

    run_action(action, trigger_slug=slug, depth=depth, pool=pool, runner=runner)

— `depth=0` for `schedule`/`startup`/`file_change` sources, and
`depth=depth_after(finished_rec)` for a `task_finished` source reacting to
`finished_rec`. For a `workflow`-kind action, `runner` is the workflow runner;
for `task` and `call`, it can be None (not used).
"""
from __future__ import annotations

import os
from typing import Any

from ..config import CFG
from .. import tasks


def depth_after(rec: "tasks.TaskRecord") -> int:
    """The `chain_depth` a NEW task should carry if it is filed in
    reaction to `rec` finishing — one more than `rec` itself carried.
    `rec.chain_depth` is 0 for anything not trigger-filed, so a
    `task_finished` trigger reacting to an ordinary task starts a chain
    at depth 1, exactly as if it were the second hop."""
    return int(getattr(rec, "chain_depth", 0)) + 1


def placement_problem(action: dict[str, Any]) -> tuple[str, str]:
    """`(problem, project_slug)`: why a task `action` could not be placed
    today ("" when it can), and the slug its `project` resolved to.
    A trigger fires with nobody there to answer "which repo?" — the filed
    task would stop on that question and sit (`trigger-holiday-v4-at-13-00`
    incident). So the same resolver the spawn will use (`placement.resolve`,
    bound by `action.project` alone — a trigger has no caller folder) is run at
    SAVE time, and again at fire time for definitions saved before this check
    existed. An ask, a refusal, an ambiguous or unknown project, or an
    unavailable vault is a problem; nothing defaults wider (0035). A name
    resolves to its slug here, at the door, and the save stores the slug. A
    read-only agent lives on the desk and needs no repo.
    """
    from .. import placement, roles
    from .. import work as work_mod

    agent = str(action.get("agent") or "").strip()
    team = roles.for_workspace(CFG.WORKDIR or os.getcwd())
    role = roles.get(agent, team) if agent else None
    if role is None:
        # unknown or turned-off agent: its own check says so, not ours
        return "", ""
    project = str(action.get("project") or "").strip()
    work = work_mod.current()
    if project and work is not None:
        slug = work.resolve_project(project)
        if slug is None:
            return f"no project called {project!r}", ""
        if slug == "":
            return f"more than one project matches {project!r} — which one?", ""
        project = slug
    where = placement.resolve(mandate=role.mandate, project=project,
                              work=work, caller_cwd="")
    if where.refusal:
        return where.refusal, project
    if where.ask:
        return (f"{where.ask} A trigger cannot ask when it fires. Set "
                f"action.project to a project that links the repo "
                f"(Projects → the project's repo link), or use a "
                f"read-only agent that works on the desk."), project
    return "", project


def _suppressed(trigger_slug: str, depth: int) -> dict[str, Any]:
    reason = (f"suppressed: chain depth — trigger:{trigger_slug} would file "
              f"at depth {depth}, CFG.TRIGGER_CHAIN_MAX is "
              f"{CFG.TRIGGER_CHAIN_MAX}")
    tasks.note(reason)
    return {"ok": False, "code": "chain_depth", "error": reason}


def run_task_action(action: dict[str, Any], *, trigger_slug: str, depth: int,
                    pool: Any) -> dict[str, Any]:
    """`action.kind == "task"`. `action`: `agent` (required — the executor,
    already checked against the agent index by `triggers.py`), `brief`
    (required — the prompt), `act_now` (optional, default `False`),
    `project` (optional — which project's repo the task runs in).
    Returns `on_ext`-shaped `{"ok": ..., ...}`."""
    if depth >= CFG.TRIGGER_CHAIN_MAX:
        return _suppressed(trigger_slug, depth)

    agent = str(action.get("agent") or "").strip()
    if not agent:
        return {"ok": False, "code": "invalid",
                "error": "action.agent: required to file a task"}
    brief = str(action.get("brief") or "").strip()
    if not brief:
        return {"ok": False, "code": "invalid",
                "error": "action.brief: required to file a task"}
    act_now = bool(action.get("act_now", False))

    # Never file a task that will stop to ask where to run (placement_problem).
    problem, project_slug = placement_problem(action)
    if problem:
        tasks.note(f"trigger:{trigger_slug} refused to file: {problem}")
        return {"ok": False, "code": "unplaceable", "error": problem}

    label = f"trigger-{trigger_slug}"
    # `project` (workspace-boundaries T6b) binds which repo the filed task
    # runs in, never a `tasks.md` line — a trigger fires again and again.
    # The pool resolves it; an unknown project refuses the filing.
    project = project_slug or str(action.get("project") or "").strip()
    ok, detail = pool.queue_task(
        label, brief, title=f"trigger: {trigger_slug}", executor=agent,
        role=agent, source=f"trigger:{trigger_slug}", chain_depth=depth,
        **({"place_project": project} if project else {}))
    if not ok:
        return {"ok": False, "code": "invalid", "error": detail}
    label = detail

    spawned = False
    if act_now:
        spawned, why = pool.run_queued(label)
        if not spawned:
            # Queued is still a real outcome — a refused spawn (the worker
            # cap, a paused agent) leaves it sitting on the board rather
            # than losing the task entirely.
            return {"ok": True, "label": label, "spawned": False,
                    "act_now_refused": why}
    return {"ok": True, "label": label, "spawned": spawned}


def run_workflow_action(action: dict[str, Any], *, trigger_slug: str, depth: int,
                        runner: Any) -> dict[str, Any]:
    """`action.kind == "workflow"`. `action`: `workflow` (required — the
    workflow slug, already checked against the workflow index by
    `triggers.py`), and any input overrides.
    Returns `on_ext`-shaped `{"ok": ..., ...}`."""
    if depth >= CFG.TRIGGER_CHAIN_MAX:
        return _suppressed(trigger_slug, depth)

    workflow = str(action.get("workflow") or "").strip()
    if not workflow:
        return {"ok": False, "code": "invalid",
                "error": "action.workflow: required to start a workflow"}
    if runner is None:
        return {"ok": False, "code": "unavailable",
                "error": "no workflow runner this session — the workflow "
                         "could not be started"}

    inputs = {k: v for k, v in action.items()
              if k not in ("kind", "workflow")}
    try:
        run = runner.begin(workflow, inputs=inputs or None,
                          by=f"trigger:{trigger_slug}", actor="")
        return {"ok": True, "run_id": run.run_id, "workflow": workflow}
    except ValueError as e:
        return {"ok": False, "code": "invalid", "error": str(e)}


def run_attention_action(action: dict[str, Any], *, trigger_slug: str,
                         store: Any = None, resolver: Any = None) -> dict[str, Any]:
    """`action.kind == "attention"`. Raises one item for the user through the
    attention door, sourced to this trigger's slug. The door's refusal (a
    sentence that is not an action, a goal that no longer resolves) comes
    back as `invalid` so the engine's failure path runs, rather than the
    trigger quietly raising nothing."""
    from .. import attention

    if store is None:
        store = attention.AttentionStore()
    r = attention.raise_item(
        store, action=str(action.get("action") or ""),
        why=str(action.get("why") or ""), ref=str(action.get("ref") or ""),
        goal=str(action.get("goal") or "").strip(),
        source_kind="trigger", source_id=trigger_slug,
        resolver=resolver or attention.default_resolver())
    if not r.ok:
        return {"ok": False, "code": "invalid", "error": r.reason}
    return {"ok": True, "attention_id": r.item.id, "folded": r.folded}


def run_call_action(action: dict[str, Any], *, on_ext: Any = None) -> dict[str, Any]:
    """`action.kind == "call"`. `action.verb`: an `"ext ..."` string,
    already refused by `triggers.py` if it isn't — this is the one place
    that string is ever interpreted, and it is interpreted only as an
    `ext` verb, never `subprocess`, `os.system`, or anything shell-shaped.
    Any other field on `action` (`slug`, `fields`, `patch`, `ref`, ...) is
    the verb's own business and rides along into the request untouched.

    The words after `"ext "` become `on_ext`'s `action` code by joining on
    hyphens — `"ext list"` → `list`, `"ext show"` → `show`,
    `"ext surface enable"` → `surface-enable`, `"ext secret-status"` →
    `secret-status` unchanged. This is the same vocabulary `on_ext` and
    the CLI's `ext ...` grammar already answer to (`vori/taskctl.py`'s
    argv parser, `ext_index`'s registered verbs and per-kind actions) — a
    verb this doesn't resolve to is one `on_ext` itself reports as unknown,
    not a crash.
    """
    if on_ext is None:
        from . import verbs as ext_verbs
        on_ext = ext_verbs.on_ext

    verb = str(action.get("verb") or "").strip()
    words = verb.split()
    if len(words) < 2 or words[0].lower() != "ext":
        # `triggers.py` already refuses this shape at save time; a
        # definition that somehow arrives here broken is a bug elsewhere,
        # not a reason to guess at a shell command.
        return {"ok": False, "code": "invalid",
                "error": f"action.verb: {verb!r} is not an ext verb call"}

    req: dict[str, Any] = {k: v for k, v in action.items()
                           if k not in ("kind", "verb", "act_now")}
    req["action"] = "-".join(words[1:])
    return on_ext(req)


def run_action(action: dict[str, Any], *, trigger_slug: str, depth: int = 0,
               pool: Any = None, on_ext: Any = None, runner: Any = None) -> dict[str, Any]:
    """Dispatch one already-validated `action` (`triggers.py`'s
    `_validate_action` shape) by `kind`. Each kind has its own dispatcher;
    anything else is this module's own bug, not the caller's."""
    kind = action.get("kind")
    if kind == "task":
        if pool is None:
            return {"ok": False, "code": "unavailable",
                     "error": "no worker pool this session — the task "
                              "could not be filed"}
        return run_task_action(action, trigger_slug=trigger_slug, depth=depth,
                               pool=pool)
    if kind == "workflow":
        return run_workflow_action(action, trigger_slug=trigger_slug,
                                   depth=depth, runner=runner)
    if kind == "call":
        return run_call_action(action, on_ext=on_ext)
    if kind == "attention":
        store = getattr(pool, "attention_store", None)
        return run_attention_action(action, trigger_slug=trigger_slug,
                                    store=store() if callable(store) else None)
    return {"ok": False, "code": "internal",
            "error": f"action.kind {kind!r} cannot be executed — "
                     f"triggers.py should have refused this at save time"}
