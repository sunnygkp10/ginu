"""`Mouth.stop()` returns when the play loop has let go, not after a fixed
60 ms.

The play loops set `_stop_seen` once they have seen `_stop`, written
`_cut_sentence` and flushed the sink; `stop()` waits on it with the old 60 ms
as the ceiling, which still covers the gap between sentences.

    python scripts/test_mouth_stop.py
"""

from __future__ import annotations

import pathlib
import sys
import threading
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.mouth import Mouth  # noqa: E402

FAILS: list[str] = []
N = 0


def check(ok: bool, what: str, detail: str = "") -> None:
    global N
    N += 1
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)
        if detail:
            print(f"      {detail}")


class Sink:
    def __init__(self, chunked: bool) -> None:
        self.chunked_duck = chunked
        self.played = 0
        self.flushes = 0

    def play(self, audio: np.ndarray) -> None:
        self.played += 1

    def flush(self) -> None:
        self.flushes += 1


def stop_mid_sentence(chunked: bool) -> tuple[float, Mouth, Sink]:
    sink = Sink(chunked)
    m = Mouth(sink=sink)
    item = np.ones(int(CFG.TTS_SAMPLE_RATE * 2.0), dtype=np.float32) * 0.3
    m._audio_q.put(item)
    th = threading.Thread(target=m._play_loop_aec, daemon=True)
    th.start()
    time.sleep(0.2)
    t0 = time.perf_counter()
    m.stop(salvage=True)
    took = time.perf_counter() - t0
    m._audio_q.put(None)
    th.join(timeout=3)
    return took, m, sink


def main() -> int:
    CFG.DUCK_ON_BARGE_IN = True
    CFG.DUCK_ON_WASAPI = True
    CFG.DUCK_IN_SPEAKER_MODE = False

    print("\n\033[1mstop() waits for the play loop, not the clock\033[0m\n")
    runs = [stop_mid_sentence(True) for _ in range(5)]
    worst = max(t for t, _, _ in runs)
    check(worst < 0.05, "chunked leg: stop returns once the loop has let go",
          f"slowest {worst * 1000:.1f} ms of 5")
    _, m, sink = runs[-1]
    check(sink.flushes >= 1, "...after the sink was flushed")
    check(m.has_salvage, "...with the cut sentence kept for a resume")

    runs = [stop_mid_sentence(False) for _ in range(5)]
    worst = max(t for t, _, _ in runs)
    check(worst < 0.06, "whole-sentence leg: no slower than the old fixed sleep",
          f"slowest {worst * 1000:.1f} ms of 5")
    check(all(s.flushes >= 1 for _, _, s in runs), "...and the sink is flushed")

    m = Mouth(sink=Sink(True))
    t0 = time.perf_counter()
    m.stop()
    took = time.perf_counter() - t0
    check(0.05 <= took < 0.2,
          "between sentences the 60 ms ceiling still applies",
          f"{took * 1000:.1f} ms")
    check(not m._stop.is_set(), "...and the stop flag is cleared after it")

    print(f"\n  {N - len(FAILS)}/{N} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
