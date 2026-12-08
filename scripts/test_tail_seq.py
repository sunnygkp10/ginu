#!/usr/bin/env python3
"""Tail frames carry `seq` and `run` (on-demand remote design, T3).

    python scripts/test_tail_seq.py
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import workers as W  # noqa: E402
from vori.screen import LineBuffer  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        FAILS.append(label)


class FakeState:
    def __init__(self):
        self.frames = []

    def publish(self, kind, payload=None):
        self.frames.append((kind, payload))


def worker(run_id: str, state: FakeState):
    pool = SimpleNamespace(_state=state)
    w = object.__new__(W.Worker)
    w.rec = SimpleNamespace(run_id=run_id)
    w.tail = LineBuffer()
    w.on_tail_line = W.WorkerPool._state_tail_publisher(pool, "a")
    return w


def main() -> int:
    b = LineBuffer(maxlen=3)
    seqs = [b.append(x) for x in ("a", "b", "c", "d", "e")]
    check(seqs == [1, 2, 3, 4, 5], "append returns a monotonic total, past trimming")
    check(b.append("x\ny") == 7, "a multi-line append advances by every line")

    st = FakeState()
    w = worker("a@100", st)
    for line in ("one", "two", "three"):
        w._tail_append(line)
    seqs = [p["seq"] for _, p in st.frames]
    check(seqs == [1, 2, 3], "published seq is monotonic per buffer")
    check(all(p["run"] == "a@100" and p["label"] == "a" for _, p in st.frames),
          "frames carry label and run")
    check(st.frames[0][1]["line"] == "one", "line still present (additive)")

    st2 = FakeState()
    w2 = worker("a@200", st2)
    w2._tail_append("again")
    p = st2.frames[0][1]
    check(p["run"] == "a@200" and p["run"] != "a@100", "run changes on respawn")
    check(p["seq"] == 1, "a respawn starts a new sequence space")
    print(f"\n  {'FAILED' if FAILS else 'all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
