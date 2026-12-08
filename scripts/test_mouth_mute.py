"""state/26 — the output mute: silence, not skip.

    python scripts/test_mouth_mute.py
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


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class FakeAECSink:
    """Stands in for `coreaudio_vpio` on the speaker-mode leg: records exactly what
    it's handed rather than writing to the Swift helper's stdin."""

    def __init__(self) -> None:
        self.played: list[np.ndarray] = []
        self.flushes = 0

    def play(self, audio: np.ndarray) -> None:
        self.played.append(audio.copy())

    def flush(self) -> None:
        self.flushes += 1


def main() -> int:
    print("\n\033[1mthe output mute (state/26, R1)\033[0m\n")
    m = Mouth()
    block = np.ones(1024, dtype=np.float32)

    out = m._apply_gain(block.copy())
    check(float(np.max(np.abs(out))) == 1.0, "unmuted passes audio through")

    m.muted = True
    out = m._apply_gain(block.copy())
    check(float(np.max(np.abs(out))) == 0.0 and len(out) == len(block),
          "muted writes silence of the SAME length — timing untouched")

    m.muted = False
    out = m._apply_gain(block.copy())
    check(float(out[-1]) == 1.0 and float(out[0]) < 1.0,
          "unmuting ramps back instead of clicking")

    m.duck()
    m.muted = True
    out = m._apply_gain(block.copy())
    check(float(np.max(np.abs(out))) == 0.0,
          "mute wins over the duck gain (composition is silence)")
    m.muted = False
    m.unduck()

    # state/26 follow-up: speaker mode with DUCK_IN_SPEAKER_MODE off (the
    # default, and the only posture a coupled speaker/mic pair runs) drove
    # `_play_loop_aec` down a branch that handed the sink raw audio and never
    # called `_apply_gain`. The four checks above never touch that loop —
    # they'd all still pass against the broken build. These do.
    sink = FakeAECSink()
    aec_muted = Mouth(sink=sink)
    aec_muted.muted = True
    item = np.ones(4096, dtype=np.float32)
    aec_muted._audio_q.put(item)
    aec_muted._audio_q.put(None)
    aec_muted._play_loop_aec()
    check(bool(sink.played) and all(float(np.max(np.abs(c))) == 0.0 for c in sink.played),
          "AEC leg, speaker mode: a muted item reaches the sink as silence, not full volume")

    sink_mid = FakeAECSink()
    aec_mid = Mouth(sink=sink_mid)
    item_mid = np.ones(int(CFG.TTS_SAMPLE_RATE * 0.3), dtype=np.float32)  # 300 ms
    aec_mid._audio_q.put(item_mid)
    aec_mid._audio_q.put(None)
    started = time.monotonic()
    th = threading.Thread(target=aec_mid._play_loop_aec)
    th.start()
    time.sleep(0.05)
    aec_mid.muted = True
    th.join(timeout=2.0)
    elapsed = time.monotonic() - started
    check(sink_mid.flushes >= 1 and elapsed < 0.25,
          "AEC leg: muting mid-sentence flushes the sink and cuts it short, not at the end")

    sink_clean = FakeAECSink()
    aec_clean = Mouth(sink=sink_clean)
    item_clean = np.ones(2048, dtype=np.float32)
    aec_clean._audio_q.put(item_clean)
    aec_clean._audio_q.put(None)
    aec_clean._play_loop_aec()
    check(bool(sink_clean.played) and float(np.max(np.abs(sink_clean.played[-1]))) == 1.0,
          "AEC leg: unmuted playback still reaches the sink at full gain — the fix is scoped to mute")

    n = 7
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
