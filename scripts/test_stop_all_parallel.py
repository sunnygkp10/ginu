#!/usr/bin/env python3
"""Session teardown retires workers in parallel, each under a cap.

One wedged worker used to be retired first and alone, eating the shell's whole
10 s grace before the workers behind it were even asked to stop. Mutation: make
`_retire_parallel` call `w.retire()` in a plain loop and both sections go red.

Run:  python scripts/test_stop_all_parallel.py
"""
from __future__ import annotations

import sys
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.workers import WorkerPool  # noqa: E402


class FakeProc:
    def __init__(self):
        self.killed = False

    def kill(self):
        self.killed = True


class FakeWorker:
    def __init__(self, label, hang=0.0):
        self.rec = types.SimpleNamespace(label=label)
        self.bridge = types.SimpleNamespace(proc=FakeProc())
        self.hang = hang
        self.retired = threading.Event()

    def retire(self):
        time.sleep(self.hang)
        self.retired.set()


def test_wedged_worker_does_not_hold_up_the_rest():
    wedged = FakeWorker("wedged", hang=1.5)
    ok = [FakeWorker(f"ok{i}", hang=0.2) for i in range(4)]
    t0 = time.monotonic()
    WorkerPool._retire_parallel([wedged, *ok], cap=0.6)
    took = time.monotonic() - t0
    assert all(w.retired.is_set() for w in ok), "healthy workers all retired"
    assert took < 1.0, f"parallel teardown bounded by the cap, took {took:.2f}s"


def test_straggler_past_the_cap_is_killed_outright():
    wedged = FakeWorker("wedged", hang=1.5)
    fine = FakeWorker("fine", hang=0.0)
    WorkerPool._retire_parallel([wedged, fine], cap=0.3)
    assert wedged.bridge.proc.killed, "the straggler is SIGKILLed"
    assert not fine.bridge.proc.killed, "a worker that finished is left alone"


if __name__ == "__main__":
    test_wedged_worker_does_not_hold_up_the_rest()
    test_straggler_past_the_cap_is_killed_outright()
    print("ok")
