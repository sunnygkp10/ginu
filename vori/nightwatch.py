"""The night watcher: an OUT-OF-PROCESS observer for tasks that go quiet.

WHY THIS EXISTS. The ordinary notification path — `vori/janitor.py`,
`vori/outbound.py`, the whole worker-event funnel in `session.py` — lives
INSIDE the vori session process. The task registry under `~/.vori/tasks/`
is written by that same process. So every failure mode where the SESSION
itself is the thing that broke is invisible to it: nothing is left to
notice. The concrete case is a lane that sits for an hour with a live process
and nobody waiting on an answer, and the
only thing that notices is the harness's blunt turn timeout. This
module is a second, independent witness: its own process, its own clock,
watching from outside.

SHAPE. One module, stdlib only — no new dependencies. Run it as its own OS
process (`python -m vori.nightwatch run`), NOT a thread and NOT anything
inside the session; its entire value is surviving the session's death. It
is a single loop on a fixed tick (default 30s) — no threads, no async, no
subprocess supervision. Every tick is wrapped in `except Exception`: a
malformed record, a vanished directory, a permission error, a half-written
JSON file must never end the loop. The watcher crashing is the one failure
it exists to make impossible to happen unnoticed, so it must not happen to
itself either.

FIVE SIGNALS. The first three are per LIVE task (status
spawned/running/blocked in `~/.vori/tasks/<label>.json`), trusted
independently:
  1. the DECLARED status, read from the record;
  2. PROCESS LIVENESS, `os.kill(pid, 0)` from the outside — a record
     claiming `running` behind a dead pid is `tasks.py`'s ORPHANED case,
     caught here without any cooperation from vori;
  3. PROGRESS, the newest mtime across the record file, its transcript and
     its worktree — the signal that catches ALIVE BUT STUCK, which is the
     case that actually caused the incident above.
The fourth is per TERMINAL task (status finished/failed/cancelled) and
exists for a different incident: `bas1` finished and committed
while nobody was watching, and the session that spawned it never said so —
not because delivery failed, but because it never got the chance. The
in-process delivery path (`vori/outbound.py`'s queue) is pure memory and
does not survive a restart, and its own disk-backed backstop
(`session.py`'s `_maybe_poke_attention_queue`) only ever speaks from the
same conversational-gap-gated loop, which can go unspent for hours through
a long unbroken working stretch — exactly the shape a session watching its
own gap can never notice about itself. So:
  4. AN UNMERGED BRANCH, on a terminal task nobody has dealt with.
     `seen_at` is written only by a person's own action (opening the
     task's detail); `closed_at` is usually that too (closing the task
     out of the attention queue) but `janitor.done_event` also sets it
     automatically on auto-close, so it is not proof of a person's
     attention on its own. Neither is written by the act of speaking the
     news, and their absence after a grace window is the closest thing
     to proof of silence this module can read from disk —
     the same honesty every other signal here settles for. But silence is
     not the same as loss, and previously this signal confused the
     two: it fired on any terminal task nobody had clicked, and told the user
     four times in one night that work they had already merged and reaped
     was never delivered. MERGING IS DELIVERY (`vori/delivery.py`), so the
     question is now the one the repository can actually answer — has this
     work reached the integration branch? — and only a proven `UNMERGED`
     branch raises a word.
The fifth is per CHAIN, not per task, and reasons over records the other
four never look at together: every member queued for a multi-step run
shares one `source=f"chain:{slug}"` tag,
and the failure this closes the loop on is a long unattended chain that stops
being advanced part-way — nothing crashed, nothing errored, the next `taskctl
run` was simply never called, and a
watcher that only looks at LIVE tasks (signals 1-3) or newly-terminal ones
(signal 4) has nothing to see: by then lane-46 was a quiet, fully
delivered success and lane-47…75 were sitting exactly as filed,
`queued`, which none of the other four signals ever inspect:
  5. CHAIN PROGRESS, read across every record sharing one `chain:` source
     regardless of live/closed — the highest-`sort_key` member in a closed
     state is the chain's last completed hop; if a lower-`sort_key` member
     is still `queued` and nothing in the chain is currently live, the
     chain has stopped advancing itself. `quiet_after` is reused as the
     "how long is too long since that hop closed" threshold — the same
     unit signal 3 already uses for "no progress", generalised from one
     task to a chain of them.

ITS OWN CLOCKS. Per-task thresholds, read from THIS process's own
`time.time()`, never from a notification: `quiet_after` (default 15m — no
change in signal 3 for this long, also signal 5's stalled-chain window),
`hard_after` (default 3h — total wall time since spawn), and
`undelivered_after` (default 10m — signal 4's grace window, since even a
healthy delivery is not instant). `watch`/`unwatch` REGISTER a task to TUNE
these; they do not gate whether a task is watched at all. An unregistered
task still gets the defaults — a watcher that only watches what it was
told about reproduces exactly the bug it exists to fix. A chain has no
label of its own to register, so signal 5 always runs at the `quiet_after`
default; not tunable today.

REPORTING. One short line into vori's conversation, over the same unix
socket `taskctl` uses (`verb: "notify"` on `VerbServer`, wired to
`session.py`'s `_notify_verb`) — delivered exactly like an existing
background-task update, folded into the model's next turn rather than read
verbatim. If the socket is unreachable (vori gone, wedged, refusing), the
line is appended to `~/.vori/nightwatch/pending.md` with a timestamp and
the tick moves on — no retry loop, no exception, no exit. The file is read
back by `session._read_nightwatch_pending()` at boot, through
`take_pending()` here: consumed by rename so nothing is read twice, aged
(three days), dropped where the task or stream has since been resolved,
capped at four named lines, and delivered through the ordinary outbound
door. `python -m vori.nightwatch status` shows the parked count. Before this,
nothing read the file at all — the watcher's eyes
worked with vori dead and only its mouth was missing.
Each (label, signal) pair is reported at most once per
occurrence — state.json remembers what has already been said so a stuck
task doesn't get re-announced every 30 seconds — but progress resuming
after a report clears that memory, so a task that stalls, recovers, and
stalls again for a different reason gets told about twice, correctly.

DECIDED, not open: the watcher does not relaunch vori. Something that can
start processes unattended is a much bigger thing to trust than
this problem needs.

WHAT IT MUST NEVER DO — the whole mandate is observe and speak:
  - never cancel, kill, interrupt or signal a task or any other process
  - never merge, commit, push, or touch a git worktree
  - never modify a task record or any file under `~/.vori/tasks/`
  - never spawn anything
Being purely advisory is why a false positive is cheap here: the cost of
being wrong is one unnecessary sentence. The moment a watcher can act,
false positives become expensive, the code has to get clever to avoid them,
and clever is how a watcher starts crashing itself.

    python -m vori.nightwatch run [--tick 30] [--once]
    python -m vori.nightwatch watch <label> [--quiet 10m] [--hard 2h]
                                     [--undelivered 10m] [--note "..."]
    python -m vori.nightwatch unwatch <label>
    python -m vori.nightwatch status
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from typing import Callable

from . import delivery, ipc, winproc
from .state import disk
from .storage import paths

# -- where everything lives ---------------------------------------------------
#
# Resolved per call, not cached at import (same rule as storage/paths.py):
# tests point VORI_HOME at a scratch directory, and a module-level constant
# would freeze the real one in place before that override ever ran.


def _home() -> str:
    return str(paths.home())


def tasks_dir() -> str:
    return os.path.join(_home(), "tasks")


def worktrees_root() -> str:
    return os.path.join(_home(), "worktrees")


def nightwatch_dir() -> str:
    return os.path.join(_home(), "nightwatch")


def watch_config_path() -> str:
    return os.path.join(nightwatch_dir(), "watch.json")


def state_path() -> str:
    return os.path.join(nightwatch_dir(), "state.json")


def pending_path() -> str:
    return os.path.join(nightwatch_dir(), "pending.md")


def pid_path() -> str:
    return os.path.join(nightwatch_dir(), "nightwatch.pid")


def root_path() -> str:
    """Sidecar to the pid file: the code root the live watcher was launched
    from, so a new session can tell a watcher running another install's
    code (an app bundle since moved into backups) from its own."""
    return os.path.join(nightwatch_dir(), "nightwatch.root")


def log_path() -> str:
    return os.path.join(nightwatch_dir(), "nightwatch.log")


def socket_path() -> str:
    # Deliberately not imported from vori.workers: that module pulls in the
    # whole session dependency graph (the CLI bridge, extensions, audio
    # state), and this process's entire reason to exist is to keep running
    # when all of that is dead or absent. The value must stay in sync with
    # `vori.workers.SOCKET_PATH` by hand — both resolve to the same
    # `~/.vori/run/session.sock`.
    return os.path.join(_home(), "run", "session.sock")


LIVE_STATUSES = {"spawned", "running", "blocked"}

# Deliberately hardcoded, same reasoning as LIVE_STATUSES above: not
# imported from `vori.tasks.ATTENTION_STATES`, which also includes
# ORPHANED — a task that never finished under supervision has nothing to
# "deliver" in the sense this signal means, and it is already signal 2's
# case. DONE (a queue reminder's own terminal state) never had a spoken
# finish to lose either.
TERMINAL_UNDELIVERED_STATUSES = {"finished", "failed", "cancelled"}

# Mirrors `tasks.CLOSED_STATES` (`vori/tasks.py:63`) by value, not import —
# same distance-keeping as LIVE_STATUSES and TERMINAL_UNDELIVERED_STATUSES
# above. Used only to find a chain's last-completed hop; DONE is included
# here (unlike TERMINAL_UNDELIVERED_STATUSES) because a `queue`d reminder
# finishing is still a hop whose story is over, for chain-progress purposes.
CHAIN_CLOSED_STATUSES = {"finished", "failed", "cancelled", "orphaned", "done"}

# The `source` convention a chain files itself under (`tasks.py:93`): every
# member of one chain is queued with `source=f"chain:{slug}"`, one shared tag,
# no schema change. Nothing else in the registry uses this prefix today.
CHAIN_SOURCE_PREFIX = "chain:"

DEFAULT_TICK_S = 30.0
DEFAULT_QUIET_S = 15 * 60.0
DEFAULT_HARD_S = 3 * 60 * 60.0
DEFAULT_UNDELIVERED_S = 10 * 60.0


# -- durations -----------------------------------------------------------

_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$", re.IGNORECASE)
_DURATION_UNITS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def parse_duration(text: str) -> float | None:
    """"10m" / "2h" / "90" (bare seconds) -> seconds. None if unparseable —
    the caller decides whether that means "keep the default"."""
    m = _DURATION_RE.match(text or "")
    if not m:
        return None
    value, unit = m.groups()
    return float(value) * _DURATION_UNITS[unit.lower()]


def humanize_s(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 90:
        return f"{int(seconds)}s"
    minutes = seconds / 60.0
    if minutes < 90:
        return f"{int(minutes)}m"
    hours = minutes / 60.0
    if hours < 48:
        return f"{hours:.1f}".rstrip("0").rstrip(".") + "h"
    return f"{(hours / 24):.1f}".rstrip("0").rstrip(".") + "d"


# -- small tolerant JSON I/O ---------------------------------------------


def _read_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_json(path: str, obj: dict) -> None:
    disk.write_json_atomic(path, obj)


# -- registration: watch / unwatch tune thresholds, never gate them ---------


def load_watches(path: str | None = None) -> dict:
    return _read_json(path or watch_config_path()) or {}


def save_watches(watches: dict, path: str | None = None) -> None:
    _write_json(path or watch_config_path(), watches)


def watch_task(label: str, quiet_s: float | None = None,
               hard_s: float | None = None, undelivered_s: float | None = None,
               note: str = "", path: str | None = None) -> dict:
    watches = load_watches(path)
    entry = dict(watches.get(label, {}))
    if quiet_s is not None:
        entry["quiet_s"] = quiet_s
    if hard_s is not None:
        entry["hard_s"] = hard_s
    if undelivered_s is not None:
        entry["undelivered_s"] = undelivered_s
    if note:
        entry["note"] = note
    entry.setdefault("quiet_s", DEFAULT_QUIET_S)
    entry.setdefault("hard_s", DEFAULT_HARD_S)
    entry.setdefault("undelivered_s", DEFAULT_UNDELIVERED_S)
    entry["registered_at"] = time.time()
    watches[label] = entry
    save_watches(watches, path)
    return entry


def unwatch_task(label: str, path: str | None = None) -> bool:
    watches = load_watches(path)
    if label not in watches:
        return False
    del watches[label]
    save_watches(watches, path)
    return True


def thresholds_for(label: str, watches: dict) -> tuple[float, float]:
    """Registered thresholds for `label`, or the defaults — an unregistered
    label is watched exactly as hard as a registered one, just untuned."""
    entry = watches.get(label) or {}
    try:
        quiet = float(entry.get("quiet_s", DEFAULT_QUIET_S))
    except (TypeError, ValueError):
        quiet = DEFAULT_QUIET_S
    try:
        hard = float(entry.get("hard_s", DEFAULT_HARD_S))
    except (TypeError, ValueError):
        hard = DEFAULT_HARD_S
    return quiet, hard


def undelivered_threshold_for(label: str, watches: dict) -> float:
    """Same rule as `thresholds_for`, split out rather than folded in: it
    applies to a terminal record, not a live one, so a caller evaluating a
    live task never has to know it exists."""
    entry = watches.get(label) or {}
    try:
        return float(entry.get("undelivered_s", DEFAULT_UNDELIVERED_S))
    except (TypeError, ValueError):
        return DEFAULT_UNDELIVERED_S


# -- reading the task registry, read-only, from the outside ------------------
#
# Deliberately not `vori.tasks.TaskStore`: that module is owned by the
# session process and this one exists specifically to keep working when
# that process is gone or wedged. Reading the JSON directly also makes the
# "never modify a file under ~/.vori/tasks/" rule trivially true — there is
# no write path here at all.


def load_task_records(directory: str | None = None) -> list[dict]:
    """Every well-formed record directly under `directory`. A record that
    fails to parse — mid-write, truncated, corrupt — is skipped, not
    fatal: the registry belongs to another process and this may catch it
    at any instant."""
    directory = directory or tasks_dir()
    out: list[dict] = []
    try:
        names = sorted(os.listdir(directory))
    except Exception:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        full = os.path.join(directory, name)
        try:
            if not os.path.isfile(full):
                continue
        except Exception:
            continue
        rec = _read_json(full)
        if not rec or not rec.get("label"):
            continue
        rec = dict(rec)
        rec["_record_path"] = full
        out.append(rec)
    return out


def pid_alive(pid: int) -> bool | None:
    """True/False when the kernel can answer, None when it can't say.

    A `PermissionError` means the pid exists but belongs to someone else —
    that is evidence of life, not death. Anything else unreadable is
    treated as "not proven" rather than "proven dead", the same rule
    `vori/janitor.py`'s worktree reaper uses for its own git calls: an
    orphan verdict this module cannot back up must never be reported.
    """
    if not pid or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return None


# -- launching and stopping the watcher's own OS process ---------------------
#
# The session calls `ensure_running` on the way up and `stop_if_running` on
# the way down. Nothing in between: a session that dies without reaching
# `stop_if_running` — a crash, a `kill -9`, the terminal closing — leaves the
# watcher running on purpose, which is the entire point of it being a
# separate process rather than a thread (see the module docstring). A
# thread dies with its process automatically; a detached process does not,
# and that difference is the only thing being bought here.

# The parent of the `vori/` package directory THIS FILE lives in — not
# whatever a global `PYTHONPATH` or the session's own working directory
# (`CFG.WORKDIR`, which follows the project the model is pointed at, not
# vori's own source) would resolve `-m vori.nightwatch` against. `-m`
# prepends the interpreter's cwd to `sys.path`, so an unpinned `cwd` would
# make the spawned watcher's identity depend on where vori happened to be
# launched from, including — on this machine — a stale checkout on
# `PYTHONPATH`.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read_pid(path: str | None = None) -> int | None:
    try:
        with open(path or pid_path(), encoding="utf-8") as f:
            return int(f.read().strip())
    except Exception:
        return None


def _read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return None


def is_running(path: str | None = None) -> int | None:
    """The pid of a live watcher, or None. Trusts `pid_alive`'s own
    tri-state read — a permission error still counts as live."""
    pid = _read_pid(path)
    if pid and pid_alive(pid):
        return pid
    return None


def ensure_running(pid_file: str | None = None,
                   log_file: str | None = None) -> int | None:
    """Start `python -m vori.nightwatch run` as its own OS process, unless
    one is already alive — checked first, so two sessions started back to
    back never produce two watchers. Returns the live pid either way, or
    None if a launch was attempted and failed.

    `start_new_session=True` (POSIX `setsid`) is the one load-bearing flag:
    it detaches the child into its own session, immune to a SIGHUP the
    session's controlling terminal would otherwise send to everything in
    its process group on close, and immune to any signal aimed at this
    process's own group. Without it, "survives the session dying" would
    only be true for the failure modes that happen to leave the terminal
    alone.
    """
    pid_file = pid_file or pid_path()
    root_file = os.path.join(os.path.dirname(pid_file) or nightwatch_dir(),
                             "nightwatch.root")
    existing = is_running(pid_file)
    if existing:
        # Adopt only a watcher running THIS install's code. One with no
        # recorded root (started before the sidecar existed, or by hand)
        # or a different one is replaced, not trusted.
        if _read_text(root_file) == _PROJECT_ROOT:
            return existing
        stop_if_running(pid_file)
    directory = os.path.dirname(pid_file) or nightwatch_dir()
    os.makedirs(directory, exist_ok=True)
    try:
        log = open(log_file or log_path(), "a", encoding="utf-8")
    except Exception:
        log = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "vori.nightwatch", "run"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            cwd=_PROJECT_ROOT, start_new_session=True, close_fds=True,
            creationflags=winproc.creationflags())
    except Exception:
        return None
    finally:
        if log is not subprocess.DEVNULL:
            log.close()
    try:
        disk.write_text_atomic(root_file, _PROJECT_ROOT)
        disk.write_text_atomic(pid_file, str(proc.pid))
    except Exception:
        pass
    return proc.pid


def _wait_gone(pid: int, deadline: float) -> bool:
    """Blocks (in short slices) until `pid` is gone or `deadline` passes.

    Tries `waitpid(WNOHANG)` first on every slice: when the caller is
    this pid's actual OS parent — true whenever the same session both
    started and is now stopping it, the ordinary case — that reaps it the
    instant it exits, instead of `pid_alive`'s `kill(pid, 0)` spinning for
    the whole grace period on a zombie that only its parent can clear.
    Falls back to `pid_alive` alone once `waitpid` says this isn't our
    child (`ChildProcessError`), which is the best any process can do for
    one it didn't spawn.
    """
    while True:
        try:
            reaped, _ = os.waitpid(pid, os.WNOHANG)
            if reaped == pid:
                return True
        except Exception:
            pass
        if not pid_alive(pid):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.05)


def stop_if_running(pid_file: str | None = None, grace: float = 3.0) -> None:
    """The clean-shutdown half of the contract. SIGTERM (nightwatch has no
    handler for it, so this is an immediate exit, not a request the tick
    loop has to notice); SIGKILL only if something wedged that badly."""
    pid_file = pid_file or pid_path()
    pid = is_running(pid_file)
    if not pid:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    if not _wait_gone(pid, time.time() + grace):
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
        _wait_gone(pid, time.time() + 1.0)
    try:
        os.remove(pid_file)
    except Exception:
        pass


def _mtime(path: str) -> float | None:
    try:
        return os.path.getmtime(path)
    except Exception:
        return None


# A worktree this large is not the case this module exists for; the cap
# just keeps one enormous tree from turning a 30s tick into a stall.
_WALK_CAP = 20000


def newest_mtime_in_tree(root: str) -> float | None:
    if not root:
        return None
    try:
        if not os.path.isdir(root):
            return None
    except Exception:
        return None
    best: float | None = None
    visited = 0
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            # Git's own bookkeeping for a worktree lives in the main repo's
            # `.git/worktrees/<name>/`, not inside the worktree tree itself
            # — but skip any `.git` found here anyway, in case this is ever
            # pointed at a plain (non-worktree) checkout.
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for name in filenames:
                visited += 1
                if visited > _WALK_CAP:
                    return best
                m = _mtime(os.path.join(dirpath, name))
                if m is not None and (best is None or m > best):
                    best = m
    except Exception:
        return best
    return best


def progress_signature(rec: dict, worktrees_dir: str) -> float | None:
    """The newest mtime across the record, its transcript, and its
    worktree — the signal that catches alive-but-stuck."""
    candidates: list[float] = []
    record_path = rec.get("_record_path", "")
    if record_path:
        m = _mtime(record_path)
        if m is not None:
            candidates.append(m)
    transcript = rec.get("transcript_path", "")
    if transcript:
        m = _mtime(transcript)
        if m is not None:
            candidates.append(m)
    worktree = rec.get("worktree_path") or os.path.join(
        worktrees_dir, rec.get("label", ""))
    m = newest_mtime_in_tree(worktree)
    if m is not None:
        candidates.append(m)
    return max(candidates) if candidates else None


# -- delivering a report -------------------------------------------------


def send_notify(label: str, text: str, sock_path: str | None = None,
                timeout: float = 5.0) -> bool:
    """One JSON line out, one back — the shape `taskctl.request()` uses.
    True only on a confirmed `ok` reply; never raises."""
    payload = {"verb": "notify", "label": label, "text": text}
    s = None
    try:
        s = ipc.connect(sock_path or socket_path(), timeout)
        s.sendall((json.dumps(payload) + "\n").encode())
        reply = json.loads(s.makefile("r").readline())
        return bool(reply.get("ok"))
    except Exception:
        return False
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


def _append_pending(label: str, text: str, path: str | None = None) -> None:
    path = path or pending_path()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"- {stamp} — [{label}] {text}\n"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        existing = ""
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                existing = f.read()
        disk.write_text_atomic(path, existing + line)
    except Exception:
        pass    # parking is itself best-effort; one lost line is not fatal


# How many consumed spools survive. `pending.md.<stamp>.read` is the only
# thing anything in this module ever deletes, it is the session's own
# consumed copy, and five is enough to go back and read what was said
# after the fact without the directory growing forever.
PENDING_KEEP_READ = 5

# The exact shape `_append_pending` writes, and nothing else. A line that
# does not match is kept anyway (stamp None, no label) rather than
# discarded — a parked notice nobody can date is still a parked notice,
# and this file exists precisely because something went wrong.
_PENDING_LINE_RE = re.compile(
    r"^- (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) — \[([^\]]*)\] (.*)$")


def _pending_stamp_epoch(stamp: str) -> float | None:
    """`_append_pending` writes `time.strftime` with no `%z`, so the stamp
    is LOCAL time. `mktime` is the matching inverse; anything it cannot
    read is dated None rather than guessed at."""
    try:
        return time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return None


def _rotate_read_spools(directory: str, keep: int = PENDING_KEEP_READ) -> None:
    try:
        names = [n for n in os.listdir(directory)
                 if n.startswith("pending.md.") and n.endswith(".read")]
    except Exception:
        return
    # The stamp is `%Y%m%dT%H%M%S`, so a plain name sort IS a time sort.
    for name in sorted(names, reverse=True)[keep:]:
        try:
            os.remove(os.path.join(directory, name))
        except Exception:
            pass


def take_pending(path: str | None = None) -> tuple[list[dict], str]:
    """Consume `pending.md` — everything the watcher parked while vori was
    unreachable — and hand it back parsed. Design A.3.

    RENAME FIRST, PARSE SECOND, and that order is the whole correctness
    argument. `os.replace` is atomic, so a watcher tick that appends a
    microsecond later writes into a fresh `pending.md` for the next boot
    rather than into a file being read out from under it, and nothing
    already consumed can be consumed twice. The cost of the residual race
    is one repeated sentence; the cost of the other order is a lost notice,
    which is the exact defect this whole part exists to close.

    Returns `(rows, consumed_path)` where each row is
    `{"at": epoch|None, "label": str, "text": str}`. `([], "")` when there
    was nothing to read. Never raises: a session must boot whatever state
    this directory is in.
    """
    path = path or pending_path()
    directory = os.path.dirname(path) or nightwatch_dir()
    try:
        if not os.path.isfile(path):
            _rotate_read_spools(directory)
            return [], ""
    except Exception:
        return [], ""
    consumed = f"{path}.{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}.read"
    try:
        os.replace(path, consumed)
    except Exception:
        return [], ""
    rows: list[dict] = []
    try:
        with open(consumed, encoding="utf-8") as f:
            text = f.read()
    except Exception:
        text = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        m = _PENDING_LINE_RE.match(line)
        if m:
            stamp, label, body = m.groups()
            rows.append({"at": _pending_stamp_epoch(stamp),
                         "label": label, "text": body.strip()})
        else:
            rows.append({"at": None, "label": "", "text": line.strip()})
    _rotate_read_spools(directory)
    return rows, consumed


def pending_count(path: str | None = None) -> int:
    """How many notices are parked right now, without consuming them —
    `python -m vori.nightwatch status`'s read (design A.3)."""
    try:
        with open(path or pending_path(), encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())
    except Exception:
        return 0


def report(label: str, text: str, sock_path: str | None = None,
          pending: str | None = None,
          notify: Callable[..., bool] = send_notify) -> bool:
    """Deliver one line: live over the socket if anything answers `ok`,
    parked to pending.md otherwise. Never raises, never retries in a
    tight loop — a park now is exactly as correct as a send. Returns True
    when delivered live (tests use this; the tick loop does not care)."""
    try:
        delivered = bool(notify(label, text, sock_path))
    except Exception:
        delivered = False
    if not delivered:
        _append_pending(label, text, pending)
    return delivered


# -- one task's slice of one tick --------------------------------------------


def evaluate_task(rec: dict, now: float, state: dict, watches: dict,
                  worktrees_dir: str) -> tuple[dict, list[str]]:
    """Returns (this label's updated state entry, report lines to send).

    Pure aside from the pid/mtime syscalls — a tick just calls this once
    per live label and folds the results together.
    """
    label = rec["label"]
    entry = dict(state.get(label, {}))
    reported = dict(entry.get("reported", {}))
    messages: list[str] = []
    status = rec.get("status", "")
    quiet_s, hard_s = thresholds_for(label, watches)

    # -- signal 2: process liveness, from the outside --------------------
    try:
        pid = int(rec.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    alive = pid_alive(pid) if pid else None
    if alive is False:
        if not reported.get("orphan"):
            messages.append(
                f"the '{label}' task's record still says {status or 'running'} "
                f"but its process (pid {pid}) is gone — it looks orphaned.")
            reported["orphan"] = True
    elif alive is True:
        # A record can get a fresh pid on resume; a task that was orphaned
        # under an old one and is genuinely alive under a new one deserves
        # to be re-caught if it orphans again.
        reported["orphan"] = False

    # -- signal 3: progress ------------------------------------------------
    sig = progress_signature(rec, worktrees_dir)
    prev_sig = entry.get("progress_sig")
    if sig is not None and (prev_sig is None or sig > prev_sig):
        entry["progress_sig"] = sig
        entry["progress_seen_at"] = now
        reported["quiet"] = False      # progress resumed: free to re-arm
    quiet_since = entry.get("progress_seen_at", now)
    quiet_elapsed = now - quiet_since
    if quiet_elapsed >= quiet_s and not reported.get("quiet"):
        messages.append(
            f"the '{label}' task has shown no progress for over "
            f"{humanize_s(quiet_elapsed)} — worth checking on.")
        reported["quiet"] = True

    # -- the hard wall-clock ceiling, independent of progress -------------
    spawned_at = rec.get("spawned_at") or 0.0
    if not spawned_at:
        spawned_at = entry.get("first_seen_at") or now
    entry["first_seen_at"] = spawned_at
    elapsed = now - spawned_at
    if elapsed >= hard_s and not reported.get("hard"):
        messages.append(
            f"the '{label}' task has been running for over "
            f"{humanize_s(elapsed)} — it may be overrunning.")
        reported["hard"] = True

    entry["reported"] = reported
    entry["last_status"] = status
    return entry, messages


def _was_never_born(rec: dict) -> bool:
    """`tasks.was_never_born`, on the raw dict this module reads directly
    rather than through TaskStore — no pid, no spawned_at, no worktree, but
    it did reach the queue. A real orphan always carries a pid or a
    worktree, which is what made it observable as dead, so this cannot
    match one."""
    no_process_evidence = (not rec.get("pid") and not rec.get("spawned_at")
                            and not rec.get("worktree_path"))
    return no_process_evidence and (rec.get("queued_at") or 0) > 0


def evaluate_undelivered(rec: dict, now: float,
                         state: dict, watches: dict) -> tuple[dict, list[str]]:
    """Signal 4: a task finished, and its work is STILL NOT IN THE
    INTEGRATION BRANCH.

    `seen_at` is written only by a person's own action — opening the
    task's detail (`session.py`'s `_mark_task_seen`). `closed_at` is
    usually that too (closing it out of the attention queue,
    `attention_close`), but `janitor.done_event` also writes it
    automatically on auto-close, so its presence alone isn't proof a
    person looked. Neither one is proof of delivery; what their absence
    past a grace window gives us is the same kind of inference every
    other signal here settles for; see the module docstring.
    MERGING IS DELIVERY, and that sentence is the correction.
    This signal used to fire on a plain terminal task with no `seen_at` and
    no `closed_at`, which made "a person opened the card" the only evidence
    that counted — and the board told the user four times in one night that
    `testscratch`, `distverify8`, `onbverify56` and `onbverify01` "was never
    delivered — no one has opened or closed it", every one of them reviewed,
    merged and reaped hours before. A board that cries wolf about
    undelivered work is one you stop reading, so the test is now the one
    that can be PROVEN from the repository (`vori/delivery.py`):

      - MERGED or EMPTY — the work landed, or there was none to land.
        Nothing is owed and this signal has nothing to say, whatever
        `seen_at` looks like.
      - UNKNOWN — the repository cannot say either way. Silent, and
        deliberately so: an alarm that fires on "we could not tell" is the
        same false alarm in a new coat. `taskctl delivery` answers on demand
        for anyone who wants the whole table, UNKNOWN included.
      - UNMERGED — the branch is there and carrying commits that are in no
        integration branch. This, and only this, is worth interrupting for,
        and the line names the branch because that is what makes it
        actionable.
    """
    label = rec["label"]
    entry = dict(state.get(label, {}))
    reported = dict(entry.get("reported", {}))
    status = rec.get("status", "")
    messages: list[str] = []

    if _was_never_born(rec):
        # Same exclusion `tasks.in_attention_queue` makes (vori/tasks.py
        # §407-408): a task cancelled before it ever ran had no news to
        # deliver, so "nothing shows it was ever delivered" is a false
        # statement about it.
        reported["undelivered"] = False
        entry["reported"] = reported
        entry["last_status"] = status
        return entry, messages

    if rec.get("seen_at") or rec.get("closed_at"):
        # Resolved, by whatever path — a person dealt with it. Cleared
        # rather than left true, so a label that gets reused for a fresh
        # terminal run later starts clean, same as `reported["orphan"]`
        # clearing on a resumed live task above.
        reported["undelivered"] = False
        entry["reported"] = reported
        entry["last_status"] = status
        return entry, messages

    state_now = _delivery_state(rec, entry, now)
    if state_now != delivery.UNMERGED:
        reported["undelivered"] = False
        entry["reported"] = reported
        entry["last_status"] = status
        return entry, messages

    # Same defensive shape as the hard wall-clock block above: trust the
    # record's own timestamp first, fall back to the first tick this
    # watcher happened to observe it, so a record with no `updated_at` at
    # all still gets a stable clock rather than a fresh one every tick.
    terminal_at = rec.get("updated_at") or 0.0
    if not terminal_at:
        terminal_at = entry.get("terminal_first_seen_at") or now
    entry["terminal_first_seen_at"] = terminal_at

    grace_s = undelivered_threshold_for(label, watches)
    elapsed = now - terminal_at
    if elapsed >= grace_s and not reported.get("undelivered"):
        # Names the branch, because by construction there is one and it is
        # what the user would have to merge. The old line ("nothing shows it was
        # ever delivered — no one has opened or closed it") described a
        # person's browsing history rather than the state of the work, which
        # is why it read as a lie four times in one night.
        branch = (rec.get("branch") or "").strip()
        where = f"its branch {branch}" if branch else "its work"
        messages.append(
            f"the '{label}' task {status or 'finished'} "
            f"{humanize_s(elapsed)} ago and {where} still has not reached "
            f"{' or '.join(delivery.targets_for(rec))} — nothing of it "
            f"has landed.")
        reported["undelivered"] = True

    entry["reported"] = reported
    entry["last_status"] = status
    return entry, messages


# How long nightwatch trusts its OWN read of a delivery verdict before asking
# git again. Nothing in this process may write a task record — "never modify
# a task record or any file under ~/.vori/tasks/" is the module's first rule —
# so a live verdict cannot be cached on the record the way `workers` and
# `janitor` cache theirs. It is cached in nightwatch's own `state.json`
# instead, which is this process's file to write.
#
# Deliberately longer than the janitor's UNMERGED interval: in a live session
# the in-process sweep keeps the record's own field current, and this only has
# to cover a session that is not running, where a merge is not something that
# happens hourly.
_DELIVERY_RECHECK_S = 300.0


def _delivery_state(rec: dict, entry: dict, now: float) -> str:
    """The delivery verdict for one record, cheapest source first:

    1. `done_at` — the janitor only closes a task out after proving the
       branch reachable, and this costs nothing at all;
    2. this watcher's own remembered verdict, while it is fresh;
    3. the record's own persisted verdict, when it is a SETTLED one — work
       that has landed cannot un-land, so a settled answer never goes stale;
    4. otherwise git, via `delivery.verdict`, remembered in `entry`.

    Mutates `entry` with what it learned, which is what `run_tick` persists.
    Never raises: a verdict that cannot be read is not a reason to end a
    tick, and every caller treats "no answer" as "no claim"."""
    if rec.get("done_at"):
        return delivery.MERGED
    remembered = entry.get("delivery_state", "")
    if remembered and (now - entry.get("delivery_at", 0.0)) < _DELIVERY_RECHECK_S:
        return remembered
    recorded = rec.get("delivery", "")
    if recorded in delivery.SETTLED:
        entry["delivery_state"] = recorded
        entry["delivery_at"] = now
        return recorded
    try:
        state, why = delivery.verdict(rec, delivery.default_project(),
                                     delivery.targets_for(rec))
    except Exception:
        return remembered or delivery.UNKNOWN
    entry["delivery_state"] = state
    # Kept because a verdict with no reason beside it cannot be argued with,
    # and this process has nowhere else to put one.
    entry["delivery_why"] = why
    entry["delivery_at"] = now
    return state


def evaluate_chains(records: list[dict], now: float,
                    chain_state: dict) -> tuple[dict, list[tuple[str, str]]]:
    """Signal 5: a chain that stopped being advanced.
    Unlike every signal above, this reasons over SIBLINGS — every record
    sharing one `source=f"chain:{slug}"` tag, live and closed alike — so it
    runs once per tick over the whole directory rather than once per label.
    3 step 6 and §11.5 are this function's
    spec; nothing here invents a definition of "stalled" beyond what they
    state:

    a chain is stalled when nothing in it is currently live, its
    highest-`sort_key` CLOSED member (the last completed hop) is older than
    `quiet_after`, and a lower-`sort_key` member is still `queued` — the
    next hop that should have been run and was not.

    `chain_state` is `state["_chains"]`, keyed by the full `source` string
    rather than a task label — a chain has no single record of its own to
    carry a `state[label]` entry the way every signal above does.
    """
    groups: dict[str, list[dict]] = {}
    for rec in records:
        source = rec.get("source") or ""
        if source.startswith(CHAIN_SOURCE_PREFIX):
            groups.setdefault(source, []).append(rec)

    new_chain_state: dict = {}
    messages: list[tuple[str, str]] = []
    for source, members in groups.items():
        slug = source[len(CHAIN_SOURCE_PREFIX):]
        entry = dict(chain_state.get(source, {}))
        reported = dict(entry.get("reported", {}))

        if any(m.get("status") in LIVE_STATUSES for m in members):
            # Something in the chain is actively running: advancing, not
            # stalled. Cleared rather than left true, the same re-arm rule
            # every signal above follows on progress resuming.
            reported["stalled"] = False
            entry["reported"] = reported
            new_chain_state[source] = entry
            continue

        closed = [m for m in members if m.get("status") in CHAIN_CLOSED_STATUSES]
        queued = [m for m in members if m.get("status") == "queued"]
        if closed and queued:
            head = max(closed, key=lambda m: m.get("sort_key", 0.0))
            next_up = min(queued, key=lambda m: m.get("sort_key", 0.0))
            elapsed = now - (head.get("updated_at") or 0.0)
            if elapsed >= DEFAULT_QUIET_S:
                if not reported.get("stalled"):
                    messages.append((slug,
                        f"chain '{slug}' stalled after '{head.get('label', '')}' "
                        f"— {humanize_s(elapsed)} ago, "
                        f"'{next_up.get('label', '')}' is still queued."))
                    reported["stalled"] = True
            else:
                reported["stalled"] = False
        # else: nothing has run yet, or the chain is simply done (§11.4 —
        # the highest-sort_key member closed, nothing behind it queued or
        # live) — neither is a stall, and `reported` is left as it was.

        entry["reported"] = reported
        new_chain_state[source] = entry

    return new_chain_state, messages


# -- signal 6: the register of owned work ---------------------------------
# The sixth signal reads `~/.vori/vault/streams/*.md` — the register of
# things the user asked to be worked on (`vori/streams.py`). It must do so WITHOUT
# importing `streams.py`, which pulls in `storage.schema` and with it `yaml`
# and `pydantic`. This process's whole value is that it cannot fail in
# interesting ways, and a dependency is an interesting way. So it gets its
# own twenty-line frontmatter reader, and the writer's side of the contract
# is that a stream record holds flat scalars and nothing else.
# WHAT FIRES IT, and this is the part that is not in the design document.
# The register nudge is EVENT-DRIVEN, not a cadence
# (Q2): a nudge days later is
# no use. Three events — session boot, the
# conversation going idle, and a lane finishing or the lanes emptying — and
# only the third of them is visible from out here. Boot and idleness are
# facts about a conversation this process deliberately cannot see, and are
# fired session-side (`session._maybe_nudge_owned_work`, `Work.marker`)
# against the same composer below, so there is exactly one definition of
# "what should be picked up next".
# WHAT IT SAYS. One entry, never a list. The nudge is aimed at the SESSION,
# not at the user: the correct response to it is to pick the work up and spawn
# the lane, not to tell the user about it (Q4). A watcher that hands over a
# backlog to read out has built the reporting feature this is not.

_FRONT_LINE_RE = re.compile(r"^([A-Za-z_][\w-]*):\s*(.*)$")


def _unquote(value: str) -> str:
    value = value.strip()
    for q in ("'", '"'):
        if len(value) >= 2 and value.startswith(q) and value.endswith(q):
            inner = value[1:-1]
            return inner.replace(q + q, q) if q == "'" else inner
    return value


def _read_flat_frontmatter(text: str) -> dict | None:
    """`---` fence, `key: value` lines, nothing else. None when the file is
    anything more complicated than that.

    Refuse, never guess — the same rule `load_task_records` follows for a
    half-written JSON file. A list, a block scalar or a nested map means
    somebody has changed the record format and this reader has NOT been
    taught about it; reporting on a file it half-understood would be worse
    than staying quiet about it and saying so in `status`.
    """
    if not text.startswith("---\n"):
        return None
    raw: dict[str, str] = {}
    last: str | None = None
    for line in text[4:].splitlines():
        if line.strip() == "---":
            return {k: _unquote(v) for k, v in raw.items()}
        if not line.strip():
            continue
        if (line[0] in " \t" and last is not None and raw[last]
                and not line.strip().startswith("- ")):
            # YAML folds a long scalar onto an indented continuation line
            # (the writer does it past ~80 columns, so any long `done_when`
            # does). Same value, one line: join with a single space. Under
            # an EMPTY value an indented line is a nested map or a list, and
            # that still refuses below.
            raw[last] += " " + line.strip()
            continue
        m = _FRONT_LINE_RE.match(line)
        if not m or line[0] in " \t":
            return None
        key, value = m.groups()
        raw[key] = value
        last = key
    return None                       # unterminated fence: not a record


def _as_float(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def streams_dir() -> str:
    return os.path.join(str(paths.vault()), "streams")


def load_streams(directory: str | None = None) -> tuple[list[dict], int]:
    """Every parseable stream record, and how many files were skipped.

    The skipped count is returned rather than swallowed so `status` can say
    so: a register this process silently cannot read is a register it is
    silently not watching.
    """
    directory = directory or streams_dir()
    out: list[dict] = []
    skipped = 0
    try:
        names = sorted(os.listdir(directory))
    except Exception:
        return out, 0
    for name in names:
        if not name.endswith(".md"):
            continue
        full = os.path.join(directory, name)
        try:
            with open(full, encoding="utf-8") as f:
                meta = _read_flat_frontmatter(f.read())
        except Exception:
            meta = None
        if meta is None or not meta.get("slug"):
            skipped += 1
            continue
        out.append({
            "slug": meta.get("slug", ""),
            "name": meta.get("name", "") or meta.get("slug", ""),
            "kind": meta.get("kind", ""),
            "project": meta.get("project", ""),
            "state": meta.get("state", ""),
            "done_when": meta.get("done_when", ""),
            "owned_at": _as_float(meta.get("owned_at", "")),
            "parked_at": _as_float(meta.get("parked_at", "")),
            "done_at": _as_float(meta.get("done_at", "")),
            "touched_at": (_as_float(meta.get("touched_at", ""))
                           or _as_float(meta.get("owned_at", ""))),
            "_path": full,
        })
    return out, skipped


def movement_for(stream: dict, records: list[dict], now: float,
                 vault_dir: str | None = None,
                 live_sigs: dict | None = None) -> float:
    """When this stream last moved, computed and never stored.

    Movement is a question about the WORLD, not about the record: a stream
    with three lanes committing every ten minutes is moving whether or not
    anyone has touched its file. So: the record's own mtime and its two
    stamped times, plus anything under its slug in the task registry, plus
    the project tree it is bound to — `tasks.md` being edited is somebody
    working on it.

    `live_sigs` is the progress signature `run_tick` already computed this
    tick for each live label; passing it in stops a second walk of the same
    worktrees.
    """
    best = max(stream.get("owned_at", 0.0) or 0.0,
               stream.get("touched_at", 0.0) or 0.0,
               stream.get("done_at", 0.0) or 0.0)
    m = _mtime(stream.get("_path", ""))
    if m is not None and m > best:
        best = m
    slug = stream.get("slug", "")
    for rec in records:
        if rec.get("stream") != slug:
            continue
        m = _mtime(rec.get("_record_path", ""))
        if m is not None and m > best:
            best = m
        sig = (live_sigs or {}).get(rec.get("label", ""))
        if sig is not None and sig > best:
            best = sig
    if stream.get("kind") == "project" and stream.get("project"):
        root = os.path.join(vault_dir or str(paths.vault()), "projects",
                            stream["project"])
        m = newest_mtime_in_tree(root)
        if m is not None and m > best:
            best = m
    return best


def _lanes_under(slug: str, records: list[dict]) -> int:
    return sum(1 for r in records
               if r.get("stream") == slug and r.get("status") in LIVE_STATUSES)


def pick_owned(streams: list[dict], records: list[dict], now: float,
               vault_dir: str | None = None,
               live_sigs: dict | None = None) -> dict | None:
    """The ONE owned stream most worth picking up right now, or None.

    Owned, nothing live running under it — capacity is the whole point of
    the moment this fires — and stalest first. One, because a list is the
    thing this feature must never produce.
    """
    free = [s for s in streams
            if s.get("state") == "owned" and not _lanes_under(s["slug"], records)]
    if not free:
        return None
    free.sort(key=lambda s: movement_for(s, records, now, vault_dir, live_sigs))
    return free[0]


def owned_nudge_line(stream: dict, records: list[dict], now: float,
                     lead: str, vault_dir: str | None = None,
                     live_sigs: dict | None = None) -> str:
    """One line, addressed to the session, telling it to WORK.
    Deliberately not a status sentence. It names one entry, how long it has
    been still, what would finish it, and then says what to do — because
    the failure this replaces is not the user being under-informed, it is work
    not moving until the user asks about it.
    """
    quiet = now - movement_for(stream, records, now, vault_dir, live_sigs)
    when = f" — done when: {stream['done_when']}" if stream.get("done_when") else ""
    return (f"{lead} you own '{stream['name']}', nothing running under it, "
            f"no movement for {humanize_s(quiet)}{when}. Pick it up now: "
            f"spawn the lane, or close it if it is already done. Don't read "
            f"the register out.")


# A burst of lanes finishing together is ONE occurrence, not five. This is
# de-duplication inside an event, not a cadence: nothing fires on this
# timer, it only stops the same event firing again while it is still the
# same event.
OWNED_NUDGE_DEDUP_S = 10 * 60.0

# The steady-state half (swapstall F9): nothing live, a free owned stream,
# and it has been still for at least OWNED_STALL_S. A transition happens
# once, so a chain whose last turn was killed mid-flight never produces
# another; this is the signal for "nothing is running and nothing is
# coming". Capped above by OWNED_STALL_MAX_S — a register entry untouched
# for days is backlog, not a stall, and a ping about it is the cadence
# this feature must never be. Reported once per distinct movement time.
OWNED_STALL_S = 20 * 60.0
OWNED_STALL_MAX_S = 12 * 3600.0


def _evaluate_owned_stall(streams, records, now, entry, live_now,
                          vault_dir, live_sigs):
    """No transition this tick: is the chain simply standing still?

    Its only evidence is the world — the session's own last turn is not
    visible from here — so "still" means the stream itself has not moved.
    """
    if live_now:
        return entry, []
    pick = pick_owned(streams, records, now, vault_dir, live_sigs)
    if pick is None:
        return entry, []
    moved = movement_for(pick, records, now, vault_dir, live_sigs)
    quiet = now - moved
    if quiet < OWNED_STALL_S or quiet > OWNED_STALL_MAX_S:
        return entry, []
    if entry.get("stall_reported") == [pick["slug"], round(moved, 1)]:
        return entry, []                # this stillness was already said
    last = float(entry.get("reported_at", 0.0) or 0.0)
    if last and (now - last) < OWNED_NUDGE_DEDUP_S:
        return entry, []
    entry["stall_reported"] = [pick["slug"], round(moved, 1)]
    entry["reported_at"] = now
    return entry, [(f"stream:{pick['slug']}",
                    owned_nudge_line(pick, records, now,
                                     "nothing is running and nothing has "
                                     "moved —", vault_dir, live_sigs))]


def evaluate_owned(streams: list[dict], records: list[dict], now: float,
                   owned_state: dict, vault_dir: str | None = None,
                   live_sigs: dict | None = None) -> tuple[dict, list[tuple[str, str]]]:
    """Signal 6, the half of it this process can see: a lane finished.

    The event is a label that was LIVE on the previous tick and is not now.
    That definition covers both halves of "the lanes empty, or one
    finishes" — emptying implies a last one finished — and it
    de-duplicates itself, because a transition happens once. A watcher
    that has just started has no previous tick and therefore no event,
    which is correct: boot is the session's trigger, not this one's.

    State lives under `state["_owned"]`: the live labels as of last tick,
    and when the nudge last went out.
    """
    live_now = sorted(r.get("label", "") for r in records
                      if r.get("status") in LIVE_STATUSES and r.get("label"))
    entry = dict(owned_state or {})
    live_before = list(entry.get("live_labels") or [])
    entry["live_labels"] = live_now
    if "live_labels" not in (owned_state or {}):
        # First tick of this watcher's life. Remember what is live and say
        # nothing: with no previous tick there is no transition, only a
        # snapshot, and firing on a snapshot is how a watcher greets every
        # restart with an announcement.
        return entry, []
    finished = [label for label in live_before if label not in live_now]
    if not finished:
        return _evaluate_owned_stall(streams, records, now, entry, live_now,
                                     vault_dir, live_sigs)
    last = float(entry.get("reported_at", 0.0) or 0.0)
    if last and (now - last) < OWNED_NUDGE_DEDUP_S:
        return entry, []
    pick = pick_owned(streams, records, now, vault_dir, live_sigs)
    if pick is None:
        # Nothing owned is free — every stream already has a lane, or the
        # register is empty. Either way there is nothing to pick up, and a
        # line saying so would be the count-with-no-action this must not be.
        return entry, []
    lead = ("a lane just finished and nothing is queued behind it —"
            if not live_now else "a lane just finished —")
    entry["reported_at"] = now
    return entry, [(f"stream:{pick['slug']}",
                    owned_nudge_line(pick, records, now, lead, vault_dir,
                                     live_sigs))]


def run_tick(now: float, tasks_directory: str, worktrees_dir: str,
            state: dict, watches: dict,
            report_fn: Callable[[str, str], None] | None = None) -> dict:
    """One full pass over every task currently either live or newly
    terminal-and-unresolved. Returns the state to persist next — a label
    drops out once its record is neither (closed and forgotten, or simply
    gone from disk), which is the whole cleanup story (a task someone
    already dealt with is someone else's problem, and a relabelled task
    starts fresh).

    Every record is evaluated inside its own try/except: one bad file, one
    unreadable worktree, must not cost its neighbours their turn or end
    the tick early.
    """
    if report_fn is None:
        report_fn = report
    records = load_task_records(tasks_directory)
    new_state: dict = {}
    for rec in records:
        label = rec.get("label", "")
        status = rec.get("status")
        if not label:
            continue
        if status not in LIVE_STATUSES and status not in TERMINAL_UNDELIVERED_STATUSES:
            continue
        try:
            if status in LIVE_STATUSES:
                entry, messages = evaluate_task(rec, now, state, watches,
                                                worktrees_dir)
            else:
                entry, messages = evaluate_undelivered(rec, now, state, watches)
            new_state[label] = entry
            for text in messages:
                try:
                    report_fn(label, text)
                except Exception:
                    pass
        except Exception:
            # Keep whatever this label's memory already was rather than
            # lose its reported-once state to one bad tick.
            if label in state:
                new_state[label] = state[label]

    try:
        chain_state, chain_messages = evaluate_chains(
            records, now, state.get("_chains", {}))
        new_state["_chains"] = chain_state
        for chain_label, text in chain_messages:
            try:
                report_fn(chain_label, text)
            except Exception:
                pass
    except Exception:
        # Same rule as a single bad task record above: one malformed chain
        # grouping must not cost every other signal its tick.
        if "_chains" in state:
            new_state["_chains"] = state["_chains"]

    try:
        streams, _skipped = load_streams()
        owned_state, owned_messages = evaluate_owned(
            streams, records, now, state.get("_owned", {}))
        new_state["_owned"] = owned_state
        for stream_label, text in owned_messages:
            try:
                report_fn(stream_label, text)
            except Exception:
                pass
    except Exception:
        if "_owned" in state:
            new_state["_owned"] = state["_owned"]

    return new_state


# -- the loop -----------------------------------------------------------


def _superseded(seen_pid_file: bool) -> bool:
    """True when this watcher has lost its place: its home is gone, its pid
    file was removed after it had been seen, or the file names another
    process. A watcher started by hand never gets a pid file, so a file that
    was never there is not a reason to exit. This is what stops a watcher
    whose test home was deleted, or which a newer one replaced, from
    outliving it forever."""
    if not os.path.isdir(nightwatch_dir()):
        return True
    recorded = _read_pid()
    if recorded is None:
        return seen_pid_file
    return recorded != os.getpid()


def run_forever(tick_s: float = DEFAULT_TICK_S, once: bool = False) -> None:
    seen_pid_file = False
    while True:
        try:
            state = load_state()
            watches = load_watches()
            new_state = run_tick(time.time(), tasks_dir(), worktrees_root(),
                                 state, watches)
            save_state(new_state)
        except Exception as e:
            # The one failure this module cannot let happen unnoticed:
            # itself dying. stderr is what a supervisor (launchd, a
            # terminal) already captures; there is no reason to invent a
            # second logging path for a line this rare.
            print(f"nightwatch: tick failed, continuing — {e!r}",
                  file=sys.stderr)
        if once:
            return
        time.sleep(tick_s)
        if _superseded(seen_pid_file):
            return
        seen_pid_file = seen_pid_file or _read_pid() == os.getpid()


def load_state(path: str | None = None) -> dict:
    return _read_json(path or state_path()) or {}


def save_state(state: dict, path: str | None = None) -> None:
    _write_json(path or state_path(), state)


# -- status: what is registered, what has been seen and said ----------------


def status_report(watches: dict, state: dict) -> str:
    chains = state.get("_chains") or {}
    task_labels = (set(watches) | set(state)) - {"_chains", "_owned"}
    # Parked notices are a backlog, not a registration, so they are reported
    # whether or not anything else is: "nothing currently observed" while
    # eleven lines sit in pending.md was the file being invisible twice over.
    parked = pending_count()
    parked_line = f"pending: {parked} parked notice(s) awaiting the next boot"
    owned_lines = _owned_status_lines(state)
    if not watches and not task_labels and not chains and not owned_lines:
        base = "nightwatch: nothing registered, nothing currently observed"
        return f"{base}\n{parked_line}" if parked else base
    lines = []
    for label in sorted(task_labels):
        w = watches.get(label, {})
        s = state.get(label, {})
        quiet_s = w.get("quiet_s", DEFAULT_QUIET_S)
        hard_s = w.get("hard_s", DEFAULT_HARD_S)
        undelivered_s = w.get("undelivered_s", DEFAULT_UNDELIVERED_S)
        flags = ",".join(k for k, v in s.get("reported", {}).items() if v) or "none"
        tuned = "" if label in watches else " (default thresholds, unregistered)"
        note = f" — {w['note']}" if w.get("note") else ""
        lines.append(f"{label}: quiet={humanize_s(quiet_s)} "
                     f"hard={humanize_s(hard_s)} "
                     f"undelivered={humanize_s(undelivered_s)} reported=[{flags}]"
                     f"{tuned}{note}")
    for source in sorted(chains):
        slug = source[len(CHAIN_SOURCE_PREFIX):]
        flag = "stalled" if chains[source].get("reported", {}).get("stalled") else "none"
        lines.append(f"chain {slug}: quiet={humanize_s(DEFAULT_QUIET_S)} "
                     f"reported=[{flag}]")
    lines.extend(owned_lines)
    if parked:
        lines.append(parked_line)
    return "\n".join(lines)


def _owned_status_lines(state: dict) -> list[str]:
    """The register as this process reads it: every owned stream, how long
    since it moved, how many lanes it has, and how many files could not be
    parsed at all — because a register the watcher silently cannot read is
    a register it is silently not watching."""
    try:
        streams, skipped = load_streams()
        records = load_task_records()
    except Exception:
        return []
    now = time.time()
    lines = []
    for s in sorted(streams, key=lambda x: x.get("slug", "")):
        if s.get("state") != "owned":
            continue
        quiet = humanize_s(now - movement_for(s, records, now))
        lines.append(f"stream {s['slug']}: quiet={quiet} "
                     f"lanes={_lanes_under(s['slug'], records)}"
                     + ("" if s.get("done_when") else " (no done-when)"))
    reported_at = float((state.get("_owned") or {}).get("reported_at", 0.0) or 0.0)
    if lines and reported_at:
        lines.append(f"stream nudge: last raised "
                     f"{humanize_s(now - reported_at)} ago")
    if skipped:
        lines.append(f"streams: {skipped} file(s) unreadable and NOT watched")
    return lines


# -- CLI ------------------------------------------------------------------


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m vori.nightwatch run|watch|unwatch|status")
        return 2
    verb, rest = argv[0], argv[1:]

    if verb == "run":
        tick_s = DEFAULT_TICK_S
        once = "--once" in rest
        if "--tick" in rest:
            i = rest.index("--tick")
            if i + 1 < len(rest):
                parsed = parse_duration(rest[i + 1])
                if parsed:
                    tick_s = parsed
        run_forever(tick_s=tick_s, once=once)
        return 0

    if verb == "watch":
        if not rest:
            print("watch wants a label")
            return 2
        label, flags = rest[0], rest[1:]
        quiet_s = hard_s = undelivered_s = None
        note = ""
        i = 0
        while i < len(flags):
            tok = flags[i]
            if tok == "--quiet" and i + 1 < len(flags):
                quiet_s = parse_duration(flags[i + 1])
                i += 2
            elif tok == "--hard" and i + 1 < len(flags):
                hard_s = parse_duration(flags[i + 1])
                i += 2
            elif tok == "--undelivered" and i + 1 < len(flags):
                undelivered_s = parse_duration(flags[i + 1])
                i += 2
            elif tok == "--note" and i + 1 < len(flags):
                note = " ".join(flags[i + 1:])
                break
            else:
                i += 1
        entry = watch_task(label, quiet_s=quiet_s, hard_s=hard_s,
                           undelivered_s=undelivered_s, note=note)
        print(json.dumps({"ok": True, "label": label, **entry}))
        return 0

    if verb == "unwatch":
        if not rest:
            print("unwatch wants a label")
            return 2
        ok = unwatch_task(rest[0])
        print(json.dumps({"ok": ok}))
        return 0 if ok else 1

    if verb == "status":
        print(status_report(load_watches(), load_state()))
        return 0

    print(f"unknown verb: {verb}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
