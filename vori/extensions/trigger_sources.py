"""Two of Triggers' four sources (Extensions design §3.4.3, implementation
task 35 `triggersources`): `task_finished` and `file_change`. `schedule` and
`startup` are the scheduler's own tick — task 34, `vori/triggers.py`. This
module only decides WHICH definitions matched a given event; firing them is
the engine's, through the one fire path every source shares. Each half
reaches it differently and for a stated reason: `task_finished` matches
here and calls `on_source_event_async(slugs=…)` (below), because only this
side can see the finished `TaskRecord` the chain-depth count is read off;
`file_change` exposes `file_change_since` as the engine's `set_source_poller`
seam and lets the engine own the polling clock.

## `task_finished` — driven from the funnel, not a tick

`Session._on_worker_event` (`vori/session.py`) is "the single funnel for
worker news" by its own docstring — the finished/failed/cancelled branches
are the only places a task's end is ever decided. So `task_finished` is
never polled: `check_task_finished(state, rec, detail)` is called directly
from those three branches with `state` one of the branch's own names, and
does nothing but read `triggers.list_triggers()` (task 33) and match. A
session with no `task_finished` triggers defined pays one empty list
comprehension per event and changes nothing else — the calling branch's own
behaviour (what gets said, what gets stored) is untouched.

## `file_change` — polled, on purpose, the same way `wakeup.py` is

No file-watch dependency exists in `pyproject.toml`, and `wakeup.py`'s own
docstring already made this trade twice (`devices.py` polling CoreAudio
instead of registering a listener, and sampling both clocks instead of an
OS notification) for the same two reasons: the watch library is a real
dependency for one boolean, and a notification wants a run loop this
process does not keep. `poll_file_change_triggers` is deliberately
self-scheduling — it reads/writes each matching trigger's own
`next_due_at`/`last_seen_commit` in `trigger_state` (task 33) — so calling
it is safe from a test's single tick, a cron-ish loop (task 34, once it
exists), or anything else; calling it more often than a trigger's `poll_s`
just finds nothing due yet.

A `target` that is a directory with a `.git` inside is watched by `git
rev-parse HEAD`; anything else is treated as a glob and watched by mtime
and size, matching the field's own doc-string in `triggers.py`. The very
first poll of a target only ever records a baseline — it never fires,
because "the file changed" has no meaning before there is a prior reading
to compare against.
"""
from __future__ import annotations

import fnmatch
import glob
import os
import subprocess
from pathlib import Path
from typing import Any

from . import trigger_state
from . import triggers
from .. import clock
from .. import winproc

__all__ = ["check_task_finished", "file_change_since",
           "poll_file_change_triggers"]

#: `session.py`'s own branch names, carried through unchanged as the
#: `states` a `task_finished` trigger_source filters on.
_STATES = ("finished", "failed", "cancelled")


def _matches_task_finished(trigger_source: dict[str, Any], state: str, rec: Any) -> bool:
    states = trigger_source.get("states") or ["finished"]
    if state not in states:
        return False
    label = trigger_source.get("label") or ""
    if label and not fnmatch.fnmatch(rec.label or "", label):
        return False
    role = trigger_source.get("role") or ""
    if role and getattr(rec, "role", "") != role:
        return False
    project = trigger_source.get("project") or ""
    if project:
        # `TaskRecord.project` is gone (unified-state Phase 6) — resolved
        # through `task_line_id` the same way every other reader is, and a
        # binding that can't resolve refuses rather than matching "" == ""
        # (decision 0035: a miss is not a match on the empty project).
        from .. import work as work_mod
        w = work_mod.current()
        task_line_id = getattr(rec, "task_line_id", "") or ""
        slug = w.project_of_line(task_line_id) if w is not None and task_line_id else ""
        if slug != project:
            return False
    return True


def check_task_finished(state: str, rec: Any, detail: str) -> list[str]:
    """`state` is one of `"finished"`, `"failed"`, `"cancelled"` — the same
    word `Session._on_worker_event`'s branch is already named. Returns the
    slug of every enabled `task_finished` trigger that matched `rec`, and
    stamps `last_fired_at` on each in `trigger_state`.

    Matching is all this function decides. Firing is the engine's, and the
    matched slugs are handed straight to it (`_drive_engine` below) — this
    is the one place in the process that sees both a finished `TaskRecord`
    and the definitions it matched, which is exactly why the record has to
    travel from here: `chain_depth` is read off it, and a chain that
    forgets its own depth is a chain with no ceiling.
    """
    fired: list[str] = []
    for row in triggers.list_triggers():
        if not row.get("enabled", True):
            continue
        trigger_source = row.get("trigger_source") or {}
        if trigger_source.get("kind") != "task_finished":
            continue
        if _matches_task_finished(trigger_source, state, rec):
            fired.append(row["slug"])
            trigger_state.update(row["slug"], last_fired_at=clock.wall())
    _drive_engine(fired, state, rec, detail)
    return fired


def _drive_engine(fired: list[str], state: str, rec: Any, detail: str) -> None:
    """Hand the matched set to the process's trigger engine, if there is
    one. No engine — a CLI, a test, a session with `CFG.TRIGGERS` off — and
    this costs one attribute read and returns, which keeps every caller of
    `check_task_finished` behaving exactly as it did before.

    Async, because the only production caller is
    `Session._on_worker_event`, the session's worker-news funnel, and the
    engine's own docstring is explicit that the funnel must never wait on
    a trigger's action. `payload["rec"]` is the causing record — the boot
    adapter reads `chain_depth` off it and refuses past
    `CFG.TRIGGER_CHAIN_MAX`.
    """
    if not fired:
        return
    try:
        from .. import triggers as engine_mod

        eng = engine_mod.engine()
        if eng is None:
            return
        eng.on_source_event_async(
            "task_finished",
            {"rec": rec, "state": state, "detail": detail},
            slugs=fired)
    except Exception:
        # Worker news is the caller's business and a trigger is a guest on
        # its thread. Never take the funnel down with us.
        pass


# ── file_change ──────────────────────────────────────────────────────────

def _repo_head(repo_path: str) -> str | None:
    try:
        r = subprocess.run(
            ["git", "-C", repo_path, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
            creationflags=winproc.creationflags())
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _glob_signature(pattern: str) -> str:
    parts: list[str] = []
    for p in sorted(glob.glob(os.path.expanduser(pattern), recursive=True)):
        try:
            st = os.stat(p)
        except OSError:
            continue
        parts.append(f"{p}:{st.st_mtime_ns}:{st.st_size}")
    return "|".join(parts)


def _signature(target: str) -> str | None:
    """`None` means "could not be read this time" — the poll is skipped
    entirely rather than treating an unreadable target as a change."""
    p = Path(target).expanduser()
    if p.is_dir() and (p / ".git").exists():
        return _repo_head(str(p))
    return _glob_signature(target)


def file_change_since(trigger: dict[str, Any],
                      state: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Has this one `file_change` target moved since `state` last saw it,
    and what should be remembered about it now.

    The engine's `set_source_poller` shape — one trigger, one state, no
    scheduling — because the engine owns `next_due_at` and calls this at
    the trigger's own `poll_s` and never faster. `poll_file_change_triggers`
    below is the self-scheduling version for a caller with no engine, and
    both go through this so there is one definition of "changed" rather
    than two that can drift.

    A target that cannot be read this time reads as unchanged with nothing
    to remember — never as a change, which would fire on every failed
    read. A target with no prior reading records its baseline and does not
    fire: "the file changed" has no meaning before there is something to
    compare against.
    """
    src = trigger.get("trigger_source") or {}
    target = str(src.get("target") or "")
    sig = _signature(target) if target else None
    if sig is None:
        return False, {}
    prev = state.get("last_seen_commit")
    return (prev is not None and sig != prev), {"last_seen_commit": sig}


def poll_file_change_triggers(*, now: float | None = None) -> list[str]:
    """Every enabled `file_change` trigger whose `poll_s` is due, checked
    once, self-scheduling its own next check. Returns the slugs that
    actually fired — a target seen for the first time sets the baseline and
    never fires on that first poll."""
    if now is None:
        now = clock.wall()
    fired: list[str] = []
    for row in triggers.list_triggers():
        if not row.get("enabled", True):
            continue
        trigger_source = row.get("trigger_source") or {}
        if trigger_source.get("kind") != "file_change":
            continue
        slug = row["slug"]
        state = trigger_state.get(slug)
        if now < state.get("next_due_at", 0):
            continue
        poll_s = trigger_source.get("poll_s", triggers.DEFAULT_POLL_S)
        changed, seen = file_change_since(row, state)
        updates: dict[str, Any] = {"next_due_at": now + poll_s, **seen}
        if changed:
            fired.append(slug)
            updates["last_fired_at"] = now
        trigger_state.update(slug, **updates)
    return fired
