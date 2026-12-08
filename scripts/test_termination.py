#!/usr/bin/env python3
"""T10 (gap 4) — SIGHUP and
SIGTERM reach `VoiceSession.shutdown()`.

The child is a real `python -m vori`-shaped process: it runs the REAL
`vori.__main__.main()` (which installs the handlers) and the REAL
`VoiceSession.run()`; only what would need models, a `claude` binary and a
microphone is stubbed — `__init__`, `start`, the ui's `run`, and
`shutdown` itself, which prints the line the test looks for. Headless ui
(`Event().wait()`) is the same wait `ui.run` does without a TTY.

  1. SIGHUP to the child -> the shutdown line appears, exit is clean.
  2. SIGTERM likewise.
  3. A second signal during teardown does not cut it short.
  4. Red if `termination.install()` is removed from `__main__.main`: the
     child dies on the signal with no shutdown line.

    python scripts/test_termination.py
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CHILD = r'''
import sys, threading, time
sys.argv = ["vori"]
from vori import session as S

class Stub(S.VoiceSession):
    def __init__(self, **kw):
        self._go = threading.Event()
        class U:
            def run(u): self._go.wait()
        self.ui = U()
    def start(self):
        print("READY", flush=True)
    def shutdown(self, *a, **k):
        print("SHUTDOWN-LINE begin", flush=True)
        time.sleep(0.6)                 # a teardown a second signal could cut
        print("SHUTDOWN-LINE done", flush=True)

S.VoiceSession = Stub
from vori.__main__ import main
sys.exit(main())
'''

_results: list[bool] = []


def check(name, got, want):
    ok = got == want
    _results.append(ok)
    print(f"{'  ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def run_child(sig, twice=False):
    p = subprocess.Popen([sys.executable, "-u", "-c", CHILD], cwd=ROOT,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True)
    try:
        assert p.stdout.readline().strip() == "READY"
        p.send_signal(sig)
        if twice:
            time.sleep(0.2)
            p.send_signal(sig)
        out, _ = p.communicate(timeout=20)
    finally:
        if p.poll() is None:
            p.kill()
    return p.returncode, out


for name in ("SIGHUP", "SIGTERM"):
    print(f"\n  {name}\n")
    rc, out = run_child(getattr(signal, name))
    check("the shutdown line appears", "SHUTDOWN-LINE begin" in out, True)
    check("...teardown ran to the end", "SHUTDOWN-LINE done" in out, True)
    check("...and the exit is clean, not a signal death", rc, 0)

print("\n  a second signal mid-teardown\n")
rc, out = run_child(signal.SIGHUP, twice=True)
check("teardown still ran to the end", "SHUTDOWN-LINE done" in out, True)
check("...and the exit is clean", rc, 0)

print(f"\n  {sum(_results)}/{len(_results)} passed\n")
sys.exit(0 if all(_results) else 1)
