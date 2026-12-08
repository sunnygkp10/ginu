#!/usr/bin/env python3
"""Boot waits get a deadline (graceful-failure audit G9, §1 #9).

Three separate waits, all previously unbounded:

  1. `storage/git.py`'s only `subprocess.run` with no `timeout=` — on the
     boot path (`bootstrap._check_git`, `_repair_dirty`, the seed commit)
     and on every later vault write. Also inherited stdin (worse than
     useless for a non-interactive call) and ran with whatever
     `core.hooksPath` the machine happens to have configured, so a global
     hook could hang vori's own internal bookkeeping commits.
  2. `session._load_ears`'s join on the weight-prefetch thread — unbounded,
     so a trickling network held the whole "warming up" stage (and
     everything `start()` still had to do after it) open indefinitely,
     directly contradicting the neighbouring comment that a slow network
     "costs the download and not the session".
  3. `summarize.summarize()`'s `subprocess.run` inherited stdin — the exact
     hazard `oneshot.py`'s own call already documents and guards against.

Run:  python scripts/test_boot_waits_bounded.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scratch_home  # noqa: E402

_TMP = scratch_home.make("vori-bootwaits-")

from vori.config import CFG                        # noqa: E402
from vori.session import VoiceSession               # noqa: E402
from vori.storage import git as storage_git         # noqa: E402
from vori import summarize                          # noqa: E402
from vori import ui                                 # noqa: E402

CFG.INCOGNITO = True
CFG.WORKERS = False
CFG.NIGHTWATCH = False   # a booted session would leave a detached watcher
CFG.REMOTE = False
CFG.STATE_STORE = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def part_git_timeout_and_stdin() -> None:
    print("\n\033[1mstorage/git.py: timeout, stdin=DEVNULL, hooks disabled"
          "\033[0m")
    captured: dict = {}
    real_run = subprocess.run

    def spy_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return real_run(cmd, **kwargs)

    from pathlib import Path
    repo = Path(_TMP) / "gitrepo"
    with mock.patch("vori.storage.git.subprocess.run", spy_run):
        storage_git.init(repo)
    check("a timeout is passed to every git call",
          captured["kwargs"].get("timeout") is not None,
          repr(captured["kwargs"].get("timeout")))
    check("stdin is DEVNULL, not inherited",
          captured["kwargs"].get("stdin") == subprocess.DEVNULL,
          repr(captured["kwargs"].get("stdin")))
    check("core.hooksPath is disabled on every call",
          "-c" in captured["cmd"] and "core.hooksPath=" in captured["cmd"],
          captured["cmd"])

    print("\n\033[1mstorage/git.py: a real hook does not fire\033[0m")
    hooks_dir = os.path.join(repo, ".git", "hooks")
    with open(os.path.join(hooks_dir, "pre-commit"), "w") as fh:
        fh.write("#!/bin/sh\necho blocked >&2\nexit 1\n")
    os.chmod(os.path.join(hooks_dir, "pre-commit"), 0o755)
    with open(os.path.join(repo, "f.txt"), "w") as fh:
        fh.write("x")
    # A repo-local identity, as the real vault setup gives it (`desk.py`):
    # the test must not lean on the developer's global git config, which a
    # fresh CI box does not have.
    storage_git.config_set(repo, "user.name", "vori")
    storage_git.config_set(repo, "user.email", "vori@localhost")
    storage_git.add(repo)
    sha = storage_git.commit(repo, "test commit")
    check("the commit succeeds despite a repo-local pre-commit hook",
          bool(sha), sha)

    print("\n\033[1mstorage/git.py: a hung git raises GitError instead of "
          "hanging\033[0m")

    def hangs(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 1))

    with mock.patch("vori.storage.git.subprocess.run", hangs):
        raised = None
        try:
            storage_git._run(repo, "status")
        except Exception as e:      # noqa: BLE001
            raised = e
    check("a git call that times out raises GitError, not TimeoutExpired "
          "escaping uncaught",
          isinstance(raised, storage_git.GitError), repr(raised))


def part_summarize_stdin() -> None:
    print("\n\033[1msummarize.summarize(): stdin is DEVNULL\033[0m")
    captured: dict = {}
    real_run = subprocess.run

    def spy_run(cmd, **kwargs):
        captured["kwargs"] = kwargs
        # A real Popen would hang here if stdin were inherited from a
        # test runner whose own stdin is a pipe; short-circuit instead of
        # actually spawning the (probably absent) CLI binary.
        raise FileNotFoundError("no such binary — this is a spy")

    with mock.patch("vori.summarize.subprocess.run", spy_run):
        summarize.summarize("some-task", "a real result worth summarising "
                            "in more than one sentence of prose")
    check("stdin=DEVNULL is passed to the CLI subprocess",
          captured.get("kwargs", {}).get("stdin") == subprocess.DEVNULL,
          repr(captured.get("kwargs")))


def _boot_session(prefetch_thread=None):
    """Run a real `VoiceSession.start()` with the hardware and the network
    out of it, and report what the platform report build saw.

    `report.build()` is where an un-chosen audio service is selected and the
    embedding model is warmed: with a throwaway `VORI_HOME` that is a cold
    model download over the network and, on a Mac, the real microphone. The
    test is about start()'s own waits, so the build is replaced by a probe
    that records the audio deadline in force when it is called and then
    declines (start() degrades to "platform report unavailable").
    """
    from vori.inference import report as report_mod
    from vori.platform import audio as platform_audio

    seen: dict = {}

    def probe_build(*a, **kw):
        seen["time_left"] = platform_audio.time_left()
        raise RuntimeError("report.build stubbed: hermetic boot test")

    sess = VoiceSession(no_ears=False)
    errors: list[BaseException] = []

    def run() -> None:
        try:
            sess.start()
        except BaseException as e:      # noqa: BLE001
            errors.append(e)

    patches = [mock.patch.object(report_mod, "build", probe_build),
               mock.patch.object(VoiceSession, "_pick_microphone",
                                 lambda self: None)]
    if prefetch_thread is not None:
        patches.append(mock.patch.object(VoiceSession, "_start_weight_prefetch",
                                         prefetch_thread))
    started = time.monotonic()
    for p in patches:
        p.start()
    try:
        t = threading.Thread(target=run, name="boot", daemon=True)
        t.start()
        t.join(60)
    finally:
        for p in patches:
            p.stop()
    return t, errors, seen, time.monotonic() - started


def part_ears_weights_join_bounded() -> None:
    print("\n\033[1msession._load_ears: the weight-prefetch join has a "
          "deadline\033[0m")
    old_timeout = CFG.EARS_WEIGHTS_JOIN_TIMEOUT_S
    CFG.EARS_WEIGHTS_JOIN_TIMEOUT_S = 0.3
    CFG.SPEAKER_MODE = False
    CFG.DEVICE_WATCH = False
    CFG.VOICEID = False
    CFG.SPOKEN_ACKS = False
    # stt=fixture: start() only builds the platform report if the ears loaded
    # (_handle_ears_failure sets no_ears, which skips it). A runner with no
    # speech weights fetched failed that load and the report was never built.
    os.environ["VORI_BACKENDS"] = "tts=none,stt=fixture"

    logged: list[str] = []
    orig_event = ui.event
    ui.event = lambda kind, text, level=None: (
        logged.append(text), orig_event(kind, text, level))[0]

    stuck = threading.Event()      # never set — the prefetch "never finishes"

    def fake_prefetch(self) -> None:
        t = threading.Thread(target=stuck.wait, daemon=True,
                             name="weights-prefetch-stuck")
        self._weights_thread = t
        t.start()

    try:
        t, errors, seen, elapsed = _boot_session(fake_prefetch)
    finally:
        stuck.set()      # release the stuck thread so it doesn't leak
        ui.event = orig_event
        CFG.EARS_WEIGHTS_JOIN_TIMEOUT_S = old_timeout
        os.environ.pop("VORI_BACKENDS", None)

    check("start() finishes despite a weight-prefetch thread that never "
          "exits (bounded by the join deadline, not by the thread)",
          not t.is_alive(), f"still running after {elapsed:.1f}s")
    check("...and does not raise", not errors,
          f"raised: {errors[0]!r}" if errors else "")
    check("the timeout is on record",
          any("still running after" in x for x in logged), logged)
    from vori.platform import audio as platform_audio
    left = seen.get("time_left")
    check("the platform report (which selects audio nobody chose yet, "
          "waiting on a dead or busy microphone) is built under the "
          "startup audio deadline",
          left is not None and left <= platform_audio.STARTUP_DEADLINE_S,
          f"time_left() was {left!r} — an unbounded audio wait")


def main() -> int:
    part_git_timeout_and_stdin()
    part_summarize_stdin()
    part_ears_weights_join_bounded()

    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
