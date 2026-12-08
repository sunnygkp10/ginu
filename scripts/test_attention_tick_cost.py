#!/usr/bin/env python3
"""The 2-second attention tick (ginucpu fix 2).

It used to compute the whole view, then — on a change — compute it all again
inside `_state_attention_sync`, and that sync rewrote the slice (a version
bump, a disk write, an `attention_changed` patch to every browser) even when
the bytes were identical. Proven here:

  1. A tick that finds a change reads the task store ONCE, not twice.
  2. A tick that finds no change reads it once and does not touch the pen.
  3. `_state_attention_sync` with unchanged content does not bump the slice.
  4. A real change still publishes.

Run:  .venv/bin/python scripts/test_attention_tick_cost.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["VORI_HOME"] = tempfile.mkdtemp()

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import attention as A, outbound, tasks  # noqa: E402
from vori.session import VoiceSession as V  # noqa: E402
from vori.state import runtime  # noqa: E402


class Pool:
    def __init__(self, d):
        self.store = tasks.TaskStore(d)
        self.all_calls = 0
        real = self.store.all

        def counted():
            self.all_calls += 1
            return real()
        self.store.all = counted
        self._att = A.AttentionStore(d + "/att")

    def attention_store(self):
        return self._att


class S:
    pass


def main() -> None:
    runtime.reset()
    rt = runtime.get()
    w = rt.claim("attention")
    d = tempfile.mkdtemp()
    s = S()
    s._state_attention = w
    s._pacing = outbound.Pacing()
    s._await_candidate = False
    s._pending_consent = None
    s._pool = Pool(d)
    s._attention_closed_view = lambda: V._attention_closed_view(s)
    s._attention_items_view = lambda q, c: V._attention_items_view(s, q, c)
    s._state_attention_sync = lambda **kw: V._state_attention_sync(s, **kw)
    ver = lambda: rt.store.version("attention")  # noqa: E731
    pool = s._pool

    # a blocked lane makes a live item, so the first tick has a change
    for i in range(20):
        pool.store.save(tasks.TaskRecord(label=f"t{i}", title="t", prompt="p"))
    r = pool.store.load("t0")
    r.status = tasks.BLOCKED
    r.question = "which?"
    r.blocked_since = 1.0
    pool.store.save(r)

    pool.all_calls = 0
    v0 = ver()
    V._attention_items_tick(s)
    assert ver() == v0 + 1, "first tick should publish the new item"
    assert pool.all_calls == 1, f"changed tick read the store {pool.all_calls}x"

    pool.all_calls = 0
    v1 = ver()
    V._attention_items_tick(s)
    assert pool.all_calls == 1, f"quiet tick read the store {pool.all_calls}x"
    assert ver() == v1, "quiet tick rewrote the slice"

    # sync with identical content must not bump
    V._state_attention_sync(s)
    v2 = ver()
    V._state_attention_sync(s)
    assert ver() == v2, "identical sync still rewrote the slice"

    # a real change still publishes
    r = pool.store.load("t0")
    r.status = tasks.QUEUED
    pool.store.save(r)
    V._attention_items_tick(s)
    assert ver() > v2, "a real change was swallowed"
    print("ok")


main()
