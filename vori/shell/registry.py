"""The durable set of shells: `~/.vori/shells.json` (design.md §4).

One file rather than tasks.py's file-per-record, because the set is small,
always read whole, and ordering is a property of the set rather than of any
one member — the same call design.md makes, citing work.py's `local.json`
as the precedent: a tmux session lives on exactly one host, so this is
machine-local by nature, not vault content.

**Restore validates against tmux; it does not trust the file** (§4, and the
`restore.py` principle it names directly — vori's ground truth is the OS).
`reconcile()` is the whole of that: a recorded shell tmux still has is
alive, a recorded shell tmux has lost is marked `dead` and KEPT (assumption
21 — a process exiting on its own is not the user closing the shell), and a
`vori-*` session with no record is adopted rather than left an invisible
orphan.

**One call this file makes that design.md leaves open:** a shell's `group`
field holds the owning group's `id`, not its `name`. The design states only
that "a shell belongs to exactly one group" and shows `group` as a string
without saying which. Holding the id means renaming or removing a group is
one edit to the `GroupRecord` (`rename_group`, `remove_group`) instead of a
cascade over every member that names it.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, fields

from ..state import disk
from ..storage import paths as storage_paths
from . import tmux

CUSTOM, PROJECT = "custom", "project"
RUNNING, DEAD = "running", "dead"
# A shell's `state` (shell-redesign §1). `status` stays the coarse two-value
# field older readers know: DEAD means stopped or lost.
STOPPED, LOST = "stopped", "lost"
CREATED, ADOPTED = "created", "adopted"

# Mirrors `LOGIN_SHELLS` in ShellNav.tsx — the set of `pane_current_command`
# values that mean "nothing but the prompt", so auto-title falls back to the
# directory instead of showing a shell binary's own name as the title.
LOGIN_SHELL_NAMES = {"zsh", "bash", "fish", "sh", "dash", "ksh", "tcsh",
                     "csh", "nu", "login", ""}

def is_busy(cmd: str) -> bool:
    """Is a foreground command other than the bare login shell running — what
    `pane_current_command` says, so it is as live as the tmux read it came from."""
    return (cmd[1:] if cmd.startswith("-") else cmd) not in LOGIN_SHELL_NAMES


def folder_name(cwd: str) -> str:
    """A shell's name before any duplicate is numbered: its folder."""
    return os.path.basename((cwd or "").rstrip("/")) or "shell"


def is_folder_name(base: str, name: str) -> bool:
    return name == base or (name.startswith(base + " ")
                            and name[len(base) + 1:].isdigit())


def unique_name(base: str, names) -> str:
    """`base`, or `base 2`, `base 3`… — the lowest free number against the
    given names, reused when a close frees it (a stopped or lost shell is
    KEPT and still holds its name)."""
    used = set(names)
    if base not in used:
        return base
    i = 2
    while f"{base} {i}" in used:
        i += 1
    return f"{base} {i}"


def auto_title(cwd: str) -> str:
    """What an unnamed shell is called: the folder it is sitting in right
    now. Called only for a record with `user_named` False; a name the user
    typed never reaches this. It follows the folder and nothing else — the
    running command is shown beside the name, so the name does not flicker
    between `npm` and `api` (shell-redesign D7)."""
    return folder_name(cwd)


@dataclass
class ShellRecord:
    id: str
    name: str
    tmux_session: str            # "vori-<slug>" — what tmux.py actually calls it
    cwd: str
    group: str = ""              # a GroupRecord.id, or "" for ungrouped
    sort_key: float = 0.0
    created_at: float = 0.0      # wall clock always — see schema.py's clock="mono" note
    last_input_at: float = 0.0
    status: str = RUNNING        # "running" | "dead" — set only by reconcile()
    user_named: bool = True      # False only for a name auto-title may still
                                  # overwrite — a shell created with no name
                                  # (verbs.py assigns "Untitled N") or adopted
                                  # from a stray tmux session. True is the
                                  # default for an old shells.json with no
                                  # such key: every pre-existing shell had an
                                  # explicit or directory-derived name under
                                  # the old rules, and none of those should
                                  # start drifting the moment this ships.
    provenance: str = CREATED    # "created" (add_shell) | "adopted" (reconcile) —
                                  # stamped once, at construction, by whichever of
                                  # the two ever makes a ShellRecord. Every `vori-*`
                                  # session looks identical on the wire once it
                                  # exists, so this is the only place that fact is
                                  # ever knowable; nothing downstream may re-derive
                                  # it later by pattern-matching `tmux_session` —
                                  # that guess is exactly the mechanism that let a
                                  # test adopt, then kill, one of the user's own shells.
    died_at: float = 0.0         # the record's lifetime end — 0.0 while `status`
                                  # is RUNNING (or never yet observed dead), stamped
                                  # wall-clock the first reconcile pass that finds
                                  # the tmux session gone. A bare `status` flag
                                  # can't say *when* a shell died or distinguish
                                  # "just went dead" from "has been dead for days";
                                  # this is that missing lifetime, set explicitly
                                  # by reconcile() rather than reconstructed later.
    state: str = RUNNING         # "running" | "stopped" | "lost" — set only by
                                  # reconcile(). Stopped: the tmux session is
                                  # there but its shell exited (`remain-on-exit`
                                  # keeps the output and exit code). Lost: the
                                  # session is gone, e.g. the host restarted.
    last_shown_at: float = 0.0   # wall clock, the last moment a vori pane was
                                  # showing this shell (stamped on attach, while
                                  # attached, and on detach). With `died_at` it is
                                  # the clock a stopped shell's clean-up runs on.
    last_path: str = ""          # the pane's live cwd last time anyone looked — what a
                                  # lost shell is reopened in, since `cwd` is only
                                  # where it was created
    exit_code: int | None = None  # a stopped shell's exit status; None otherwise


@dataclass
class GroupRecord:
    id: str
    name: str
    kind: str = CUSTOM           # "custom" | "project"
    path: str = ""               # a directory, for kind == "project"
    sort_key: float = 0.0


# Loads tolerate unknown or missing keys, same reasoning as tasks.py: a
# record written by a newer vori must not crash an older one, and one
# written by an older vori gets the dataclass defaults for anything new.
_SHELL_FIELDS = {f.name for f in fields(ShellRecord)}
_GROUP_FIELDS = {f.name for f in fields(GroupRecord)}


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _shell_from_dict(d: dict) -> ShellRecord | None:
    if "state" not in d and d.get("status") == DEAD:
        # Written before `state` existed: dead then meant "tmux no longer has
        # it", which is what lost means now.
        d = {**d, "state": LOST}
    try:
        return ShellRecord(**{k: v for k, v in d.items() if k in _SHELL_FIELDS})
    except TypeError:
        return None       # missing a required field (id/name/...) — unreadable, drop it


def _group_from_dict(d: dict) -> GroupRecord | None:
    try:
        return GroupRecord(**{k: v for k, v in d.items() if k in _GROUP_FIELDS})
    except TypeError:
        return None


@dataclass
class ReconcileResult:
    alive: list = field(default_factory=list)      # shell ids, tmux confirms them
    dead: list = field(default_factory=list)        # shell ids, tmux has lost them
    adopted: list = field(default_factory=list)     # shell ids, newly recorded from tmux


class Registry:
    """The whole file, held in memory and rewritten atomically on every
    mutation — `tasks.py`'s "every mutation lands on disk before it
    returns" discipline, applied to one file instead of many. A single
    `RLock` covers the read-modify-write, the same posture `work.py` takes
    on `local.json` for exactly the reason given there: this gets touched
    from more than one thread once `manager.py` is wired up (reconcile at
    boot, a create verb from the reader thread, a rename from the UI)."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or str(storage_paths.shells_json())
        self._lock = threading.RLock()
        self.shells: list[ShellRecord] = []
        self.groups: list[GroupRecord] = []
        self._load()

    # ---- persistence ---------------------------------------------------

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        self.shells = [
            r for r in (_shell_from_dict(d) for d in data.get("shells") or []
                        if isinstance(d, dict))
            if r is not None
        ]
        self.groups = [
            g for g in (_group_from_dict(d) for d in data.get("groups") or []
                        if isinstance(d, dict))
            if g is not None
        ]

    def _save(self) -> None:
        data = {
            "shells": [asdict(r) for r in self.shells],
            "groups": [asdict(g) for g in self.groups],
        }
        disk.write_json_atomic(self.path, data)

    def _next_sort_key(self, items) -> float:
        return max((r.sort_key for r in items), default=-1.0) + 1.0

    # ---- shells ----------------------------------------------------------

    def list_shells(self) -> list[ShellRecord]:
        with self._lock:
            return list(self.shells)

    def get_shell(self, shell_id: str) -> ShellRecord | None:
        with self._lock:
            return next((r for r in self.shells if r.id == shell_id), None)

    def hold(self):
        """The registry's own lock, for a caller whose external action (like
        starting the tmux session a following `add_shell` will record) must
        be atomic with the write — `reconcile()` takes the same lock, so a
        session that becomes visible to `list-sessions` while the creator
        holds this can never be adopted as an orphan before the creator's
        own `add_shell` runs. See `shell.create` in `shell/verbs.py`."""
        return self._lock

    def add_shell(self, *, name: str, tmux_session: str, cwd: str,
                  group: str = "", created_at: float | None = None,
                  user_named: bool = True) -> ShellRecord:
        with self._lock:
            rec = ShellRecord(
                id=new_id(), name=name, tmux_session=tmux_session, cwd=cwd,
                group=group, sort_key=self._next_sort_key(self.shells),
                created_at=created_at if created_at is not None else time.time(),
                last_input_at=0.0, status=RUNNING, user_named=user_named,
                provenance=CREATED, died_at=0.0,
            )
            self.shells.append(rec)
            self._save()
            return rec

    def remove_shell(self, shell_id: str) -> bool:
        with self._lock:
            before = len(self.shells)
            self.shells = [r for r in self.shells if r.id != shell_id]
            if len(self.shells) == before:
                return False
            self._save()
            return True

    def rename_shell(self, shell_id: str, name: str) -> bool:
        """The user typing a name — `shell.rename`, always. Marks it
        `user_named` so auto-title never touches it again."""
        def apply(r: ShellRecord) -> None:
            r.name = name
            r.user_named = True
        return self._update_shell(shell_id, apply)

    def set_auto_name(self, shell_id: str, name: str) -> bool:
        """Auto-title's own write — the pane's live command or directory,
        replacing the record's name. A no-op once `rename_shell` has run."""
        with self._lock:
            rec = self.get_shell(shell_id)
            if rec is None or rec.user_named or rec.name == name:
                return False
            rec.name = name
            self._save()
            return True

    def set_group(self, shell_id: str, group_id: str) -> bool:
        return self._update_shell(shell_id, lambda r: setattr(r, "group", group_id))

    def touch_shown(self, shell_id: str, when: float | None = None) -> bool:
        ts = when if when is not None else time.time()
        return self._update_shell(shell_id, lambda r: setattr(r, "last_shown_at", ts))

    def set_last_path(self, shell_id: str, path: str) -> bool:
        with self._lock:
            rec = self.get_shell(shell_id)
            if rec is None or not path or rec.last_path == path:
                return False
            rec.last_path = path
            self._save()
            return True

    def touch_input(self, shell_id: str, when: float | None = None) -> bool:
        ts = when if when is not None else time.time()
        return self._update_shell(shell_id, lambda r: setattr(r, "last_input_at", ts))

    def reorder_shells(self, ids: list[str]) -> None:
        """Assign sequential sort keys to the given ids, in the order
        given. Ids not mentioned keep whatever they had — a partial
        reorder (drag one row) never has to know the whole list."""
        with self._lock:
            by_id = {r.id: r for r in self.shells}
            for i, sid in enumerate(ids):
                if sid in by_id:
                    by_id[sid].sort_key = float(i)
            self._save()

    def _update_shell(self, shell_id: str, fn) -> bool:
        with self._lock:
            rec = self.get_shell(shell_id)
            if rec is None:
                return False
            fn(rec)
            self._save()
            return True

    # ---- groups ------------------------------------------------------------

    def list_groups(self) -> list[GroupRecord]:
        with self._lock:
            return list(self.groups)

    def get_group(self, group_id: str) -> GroupRecord | None:
        with self._lock:
            return next((g for g in self.groups if g.id == group_id), None)

    def add_group(self, *, name: str, kind: str = CUSTOM, path: str = "") -> GroupRecord:
        with self._lock:
            rec = GroupRecord(id=new_id(), name=name, kind=kind, path=path,
                              sort_key=self._next_sort_key(self.groups))
            self.groups.append(rec)
            self._save()
            return rec

    def remove_group(self, group_id: str) -> bool:
        """Ungroups its members rather than leaving a dangling id — a shell
        pointing at a group that no longer exists would be invisible to
        every view keyed on `group`."""
        with self._lock:
            before = len(self.groups)
            self.groups = [g for g in self.groups if g.id != group_id]
            if len(self.groups) == before:
                return False
            for r in self.shells:
                if r.group == group_id:
                    r.group = ""
            self._save()
            return True

    def rename_group(self, group_id: str, name: str) -> bool:
        with self._lock:
            group = self.get_group(group_id)
            if group is None:
                return False
            group.name = name
            self._save()
            return True

    def reorder_groups(self, ids: list[str]) -> None:
        with self._lock:
            by_id = {g.id: g for g in self.groups}
            for i, gid in enumerate(ids):
                if gid in by_id:
                    by_id[gid].sort_key = float(i)
            self._save()

    # ---- reconcile: ask tmux, don't trust the file (§4) --------------------

    def reconcile(self, sessions: list[tmux.SessionInfo] | None = None) -> ReconcileResult:
        """Three outcomes, matching §4 exactly:
        - a recorded shell whose tmux session still exists -> `status`
          confirmed `running`, `died_at` cleared back to 0.0 (a session
          reappearing after a dead reading is not expected, but a record
          that is alive has no business still claiming a death time);
        - a recorded shell whose tmux session is gone -> `status` set
          `dead`, and `died_at` stamped wall-clock on the transition into
          that state (left alone on every later pass that finds it still
          dead, so it always reads as *when it died*, not *when it was last
          checked*). The record is KEPT — a shell that exits on its own is
          not the user closing it (assumption 21), and it stays until they
          do.
        - a `vori-*` tmux session with no matching record -> adopted:
          `provenance` stamped `ADOPTED` right here, at construction — never
          left for something later to guess from `tmux_session` looking the
          same as a `CREATED` one, which is what let a stray test session
          read as indistinguishable from a real shell in the first place. Named from its
          `pane_current_path`, ungrouped, appended at the end of the sort
          order. This is the vori-crashed-before-writing case; the
          alternative is an invisible orphan tmux would otherwise carry
          forever with nothing in vori able to show or close it.

        `sessions` is overridable so callers (and tests) can hand in a
        result from `tmux.list_sessions()` they already have rather than
        paying for a second call.
        """
        if sessions is None:
            sessions = tmux.list_sessions()
        by_name = {s.name: s for s in sessions}
        result = ReconcileResult()
        with self._lock:
            known_names = {r.tmux_session for r in self.shells}
            for rec in self.shells:
                live = by_name.get(rec.tmux_session)
                if live is None:
                    state, code = LOST, None
                elif live.dead:
                    state, code = STOPPED, live.exit_status
                else:
                    state, code = RUNNING, None
                if state != RUNNING and rec.state == RUNNING:
                    rec.died_at = time.time()
                elif state == RUNNING:
                    rec.died_at = 0.0
                rec.state, rec.exit_code = state, code
                rec.status = RUNNING if state == RUNNING else DEAD
                (result.alive if state == RUNNING else result.dead).append(rec.id)
            for s in sessions:
                if not s.name.startswith(tmux.SESSION_PREFIX) or s.name in known_names:
                    continue
                rec = ShellRecord(
                    id=new_id(),
                    name=os.path.basename(s.cwd.rstrip("/")) or s.slug,
                    tmux_session=s.name, cwd=s.cwd, group="",
                    sort_key=self._next_sort_key(self.shells),
                    created_at=s.created, last_input_at=0.0,
                    user_named=False,
                    provenance=ADOPTED,
                    died_at=time.time() if s.dead else 0.0,
                    state=STOPPED if s.dead else RUNNING,
                    exit_code=s.exit_status if s.dead else None,
                    status=DEAD if s.dead else RUNNING,
                )
                self.shells.append(rec)
                result.adopted.append(rec.id)
            self._save()
        return result
