#!/usr/bin/env python3
"""A trigger-filed task had no repo, stopped to ask "Which repo?", and nobody
heard.

Guards:
  1. A trigger whose action files a task is REFUSED at creation when it names
     no resolvable repo — for every trigger source, not just 'at' — and
     accepted when `action.project` links one.
  2. Editing the action to something unplaceable is refused; renaming or
     disabling an older unplaceable trigger is not.
  3. At fire time an unplaceable task action files nothing and reports an
     error (definitions saved before the check existed).
  4. A task that becomes BLOCKED on a placement question raises the
     `blocked` event at once, naming the label and the question.

Run:  python scripts/test_trigger_placement_blocked.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import placement_testkit as kit  # noqa: E402  (sets VORI_HOME first)

from datetime import datetime, timedelta  # noqa: E402

from vori import tasks  # noqa: E402
from vori.extensions import trigger_action, triggers  # noqa: E402
from vori.state.registry import HandlerError  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn) -> str:
    try:
        fn()
    except HandlerError as e:
        return str(e)
    return ""


def at_time() -> str:
    return (datetime.now().astimezone() + timedelta(hours=3)).replace(microsecond=0).isoformat()


SOURCES = {
    "at": lambda: {"kind": "at", "at": at_time()},
    "schedule": lambda: {"kind": "schedule", "interval_s": 3600},
    "task_finished": lambda: {"kind": "task_finished", "states": ["finished"]},
    "startup": lambda: {"kind": "startup"},
    "file_change": lambda: {"kind": "file_change", "target": kit.HOME, "poll_s": 300},
}


def fields(name: str, source: dict, **action) -> dict:
    return {"name": name, "trigger_source": source,
            "action": {"kind": "task", "agent": "assistant", "brief": "post it", **action}}


def main() -> int:
    kit.CFG.WORKDIR = kit.git_repo(os.path.join(kit.HOME, "launch"))
    work, pool = kit.setup()
    w = work.writer
    ok, slug = work.project_create(name="Social", repo="social-repo")
    assert ok, slug
    work.map_project_repo(slug, "social-repo", kit.git_repo(os.path.join(kit.HOME, "social")))
    ok, bare = work.project_create(name="Bare")   # no repo link
    assert ok, bare

    print("creation refuses a task action with no resolvable repo (every source)")
    for kind, mk in SOURCES.items():
        msg = refused(lambda: triggers.create_trigger(
            fields(f"no repo {kind}", mk()), writer=w, actor="t"))
        check(f"{kind}: no project refused", "Which repo" in msg, msg)
        check(f"{kind}: ...and nothing written",
              triggers.get_trigger(f"no-repo-{kind.replace('_', '-')}") is None)
        msg = refused(lambda: triggers.create_trigger(
            fields(f"bare {kind}", mk(), project=bare), writer=w, actor="t"))
        check(f"{kind}: a project with no repo link refused", "Which repo" in msg, msg)
        msg = refused(lambda: triggers.create_trigger(
            fields(f"ghost {kind}", mk(), project="No Such"), writer=w, actor="t"))
        check(f"{kind}: unknown project refused", "no project called" in msg, msg)

    print("creation accepts a project that links a repo")
    for kind, mk in SOURCES.items():
        row = None
        try:
            row = triggers.create_trigger(
                fields(f"ok {kind}", mk(), project=slug), writer=w, actor="t")
        except HandlerError as e:
            check(f"{kind}: placed trigger created", False, str(e))
        else:
            check(f"{kind}: placed trigger created", row is not None)

    row = triggers.create_trigger(
        fields("by name", {"kind": "startup"}, project="Social"), writer=w, actor="t")
    check("a project typed as a name is stored as its slug (0035)",
          row["action"]["project"] == slug, str(row["action"]))

    print("a call action needs no repo")
    row = triggers.create_trigger(
        {"name": "lister", "trigger_source": {"kind": "startup"},
         "action": {"kind": "call", "verb": "ext list --kind agent"}},
        writer=w, actor="t")
    check("call action created", row is not None)

    print("update")
    msg = refused(lambda: triggers.update_trigger(
        "ok-startup", {"action": {"kind": "task", "agent": "assistant", "brief": "b"}},
        writer=w, actor="t"))
    check("editing the action to no repo is refused", "Which repo" in msg, msg)
    row = triggers.update_trigger("ok-startup", {"enabled": False}, writer=w, actor="t")
    check("disabling a placed trigger is fine", row is not None)

    print("fire time: an unplaceable action files nothing")
    before = len(pool.store.all())
    out = trigger_action.run_task_action(
        {"kind": "task", "agent": "assistant", "brief": "b", "act_now": True},
        trigger_slug="old", depth=0, pool=pool)
    check("refused as unplaceable",
          not out.get("ok") and out.get("code") == "unplaceable"
          and "Which repo" in out.get("error", ""), str(out))
    check("...and no task filed", len(pool.store.all()) == before)

    print("a question raises a background update at once")
    events: list[tuple] = []
    pool.on_event = lambda kind, rec, detail="": events.append((kind, rec.label, detail))
    ok, msg = pool.spawn("holiday-post", "post the holiday thing", title="t",
                         role="assistant", source="trigger:holiday")
    rec = pool.store.load("holiday-post")
    check("spawn without a repo files the task BLOCKED on the question",
          not ok and rec is not None and rec.status == tasks.BLOCKED
          and "Which repo" in rec.question, f"{msg!r} {rec and rec.status}")
    blocked = [e for e in events if e[0] == "blocked"]
    check("exactly one blocked event, naming the task and the question",
          len(blocked) == 1 and blocked[0][1] == "holiday-post"
          and "Which repo" in blocked[0][2], str(events))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
