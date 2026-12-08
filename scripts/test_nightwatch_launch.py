"""The night watcher comes up with the session and goes down cleanly with
it — vori/nightwatch.py's `ensure_running`/`stop_if_running`, and the two
call sites in `vori/session.py` that actually reach them.
The module once sat fully built and fully tested while nothing ever launched it
— the only copy that ever ran was
started by hand. This file drives the REAL launcher against a real OS process,
not a mock of `subprocess.Popen`: a launch that "worked" against a stub would
have been just as green the whole time this bug existed.

    python scripts/test_nightwatch_launch.py
"""
from __future__ import annotations

import inspect
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Before anything under vori/ resolves a path from it — never the real store.
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-nightwatch-launch-test-")

from vori import nightwatch as nw  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def check_true(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}" + (f" — {detail}" if detail and not ok else ""))


def ps_has(pid: int) -> bool:
    """The OS's own answer, independent of anything this module tracks —
    `ps` finding the row is the actual claim "a process exists" makes."""
    r = subprocess.run(["ps", "-p", str(pid)], capture_output=True, text=True)
    return r.returncode == 0


print("\n  ensure_running / stop_if_running — a real process, not a mock\n")

check("nothing running before the first session starts",
      nw.is_running(), None)

# "start a session" — a genuine `subprocess.Popen` of `python -m
# vori.nightwatch run`, nothing faked or stubbed out: a passing check here
# means an OS process actually exists, found by the kernel and by `ps`.
pid1 = nw.ensure_running()
check_true("the first session's boot produced a live pid", bool(pid1))
time.sleep(0.3)   # give the child a moment to actually be scheduled
check_true("...and the kernel agrees a process with that pid exists",
           pid1 and nw.pid_alive(pid1))
check_true("...and so does `ps`, independently",
           pid1 and ps_has(pid1))

# "start a second session" — same pid file, same live pid: it must be
# FOUND, not relaunched. If `ensure_running` ever spawned unconditionally,
# this would come back as a fresh, different pid instead — that mismatch
# is the whole test, not `ps` counting rows by eye.
pid2 = nw.ensure_running()
check("a second session's boot finds the same watcher, not a new one",
      pid2, pid1)
check("...the one now on record is the one first started",
      nw.is_running(), pid1)

print("\n  clean shutdown stops it\n")

nw.stop_if_running()
check("stop_if_running takes the pid file back to empty",
      nw.is_running(), None)
check_true("...and the OS agrees the process is actually gone",
           not ps_has(pid1) if pid1 else True)

print("\n  a launch failure does not raise, and reports nothing running\n")

real_popen = nw.subprocess.Popen


def _boom(*a, **kw):
    raise OSError("no such interpreter")


nw.subprocess.Popen = _boom
try:
    failed = nw.ensure_running()
finally:
    nw.subprocess.Popen = real_popen
check("a failed spawn returns None rather than raising", failed, None)
check("...and leaves nothing behind to be mistaken for a live watcher",
      nw.is_running(), None)

print("\n  stopping when nothing is running is a clean no-op\n")

try:
    nw.stop_if_running()
    check_true("stop_if_running on an empty pid file does not raise", True)
except Exception as e:
    check_true("stop_if_running on an empty pid file does not raise", False, repr(e))

print("\n  the session actually calls these, in the right places\n")

# The functions above work in isolation; this is what makes them not just
# another copy of the same bug — `nightwatch.py` was fully built and fully
# tested for days with nothing calling it from `session.py` at all.
start_src = inspect.getsource(VoiceSession.start)
# `shutdown()` sets the flag and delegates to `_shutdown_teardown()`, which is
# where the stops live — so the body is both, and the reachability claim is that
# shutdown() calls the teardown unconditionally.
shutdown_entry_src = inspect.getsource(VoiceSession.shutdown)
shutdown_src = shutdown_entry_src + inspect.getsource(
    VoiceSession._shutdown_teardown)
check_true("VoiceSession.start launches it",
           "nightwatch.ensure_running()" in start_src)
check_true("VoiceSession.start gates it on CFG.NIGHTWATCH",
           "if CFG.NIGHTWATCH:" in start_src)
check_true("VoiceSession.shutdown stops it",
           "nightwatch.stop_if_running()" in shutdown_src)
check_true("...unconditionally reachable from shutdown() — not nested "
           "behind an object that only exists when something else "
           "succeeded, which is exactly how a wired-looking call ends up "
           "dead on every real boot (see the vault-verbs bug this file "
           "sits next to)",
           "def shutdown(self" in shutdown_entry_src
           and "    self._shutdown_teardown()" in shutdown_entry_src
           and "nightwatch" in shutdown_src)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
