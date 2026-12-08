#!/usr/bin/env python3
"""The boot path has a catch-all now (graceful-failure audit G3).

Before this fix `VoiceSession.run()` caught exactly two things —
`VaultLockHeld` and `EngineNotFound` — and `__main__.main()` wrapped neither
`VoiceSession(...)` nor `session.run()` in anything at all
(`vori/__main__.py:146-153`, audit finding §1 #5). Anything else `start()`
raised (a bad `VORI_BACKENDS` -> `capability.SelectionRefused`, a Windows
device-watcher COM failure, or simply a bug) left a bare traceback, exit 1,
and — because `finally: self.shutdown()` wrapped only `ui.run()` — whatever
`start()` had already brought up (threads, a spawned bridge process, a
weight prefetch) was never torn down either.

`run()` now has a third `except Exception` after the two specific ones,
which prints the traceback (to stderr — the desktop shell already
redirects that into `session.log`, G2/G12) and then a single "Ginu cannot
start: `<Type>: <msg>`" line last, and the whole thing exits 2 through one
`try/finally` that always reaches `shutdown()`. `__main__.py` additionally
installs `faulthandler` (so a native crash leaves something) and a
`threading.excepthook` (so a thread's uncaught exception is logged instead
of silently eating that thread).

Run:  python scripts/test_boot_catchall.py
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-bootcatchall-"), "home")

from vori.config import CFG                # noqa: E402
from vori.session import VoiceSession      # noqa: E402

CFG.INCOGNITO = True
CFG.WORKERS = False
CFG.REMOTE = False
CFG.TRIGGERS = False
CFG.STATE_STORE = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def part_run_catchall() -> None:
    print("\n\033[1mrun(): an unanticipated boot exception\033[0m")
    sess = VoiceSession(no_ears=True)

    def boom() -> None:
        raise RuntimeError("a bug nobody anticipated")

    sess.start = boom
    shutdown_calls = []
    sess.shutdown = lambda *a, **k: shutdown_calls.append(True)

    buf = io.StringIO()
    exit_code = None
    with contextlib.redirect_stderr(buf):
        try:
            sess.run()
        except SystemExit as e:
            exit_code = e.code

    out = buf.getvalue()
    check("run() exits with code 2, not a bare traceback / exit 1",
          exit_code == 2, repr(exit_code))
    check("the traceback reached stderr (the log)",
          "RuntimeError" in out and "a bug nobody anticipated" in out, out)
    check("the last line is the one-sentence refusal",
          out.rstrip().splitlines()[-1]
          == "Ginu cannot start: RuntimeError: a bug nobody anticipated",
          repr(out.rstrip().splitlines()[-1] if out.strip() else ""))
    check("shutdown() still runs on a failed boot (it used to only run "
          "after ui.run())",
          shutdown_calls == [True])


def part_specific_refusals_unaffected() -> None:
    print("\n\033[1mrun(): the two specific refusals still take their own "
          "door, not the generic one\033[0m")
    from vori.cli_bridge import EngineNotFound
    sess = VoiceSession(no_ears=True)
    sess.start = lambda: (_ for _ in ()).throw(
        EngineNotFound("claude", "Ginu cannot start: the `claude` CLI "
                       "(Claude Code) is not installed, or not on PATH."))
    sess.shutdown = lambda *a, **k: None
    buf = io.StringIO()
    exit_code = None
    with contextlib.redirect_stderr(buf):
        try:
            sess.run()
        except SystemExit as e:
            exit_code = e.code
    out = buf.getvalue()
    check("still exits 2", exit_code == 2, repr(exit_code))
    check("...with EngineNotFound's own sentence, not a doubled-up "
          "'Ginu cannot start: EngineNotFound: Ginu cannot start: ...'",
          out.strip() ==
          "Ginu cannot start: the `claude` CLI (Claude Code) is not "
          "installed, or not on PATH.", out)


def part_thread_excepthook() -> None:
    print("\n\033[1m__main__'s threading.excepthook\033[0m")
    import vori.__main__ as main_mod
    import faulthandler

    check("faulthandler is enabled at import time",
          faulthandler.is_enabled())
    check("threading.excepthook is Ginu's own, not the default",
          threading.excepthook is main_mod._thread_excepthook)

    done = threading.Event()

    def crash() -> None:
        try:
            raise ValueError("thread-local boom")
        finally:
            done.set()

    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        t = threading.Thread(target=crash, name="crash-test")
        t.start()
        t.join(5)
        done.wait(5)
    out = buf.getvalue()
    check("the crash reached the log, naming the thread and the exception",
          "crash-test" in out and "ValueError" in out
          and "thread-local boom" in out, out)


def main() -> int:
    part_run_catchall()
    part_specific_refusals_unaffected()
    part_thread_excepthook()

    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
