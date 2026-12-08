"""The barge-in duck on the Windows duplex sink is a real dip, and the log
says so when a duck is not.

The speaker-mode leg used to hand every sink whole sentences unless
DUCK_IN_SPEAKER_MODE was on, so on `WasapiDuplex` the `[duck]` line fired and
"six" and "seven" still played at full volume. That sink now takes the
chunked, gain-reading leg; other speaker sinks keep whole sentences and the
duck's log line and audio-log row say the gain was not applied.

    python scripts/test_duck_wasapi.py
"""

from __future__ import annotations

import pathlib
import sys
import threading
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import mouth as mouth_mod  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.mouth import Mouth, _capped_volume  # noqa: E402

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


class WholeSink:
    """A speaker-mode sink that takes whole items (the Mac helper's shape)."""

    def __init__(self) -> None:
        self.played: list[np.ndarray] = []
        self.flushes = 0

    def play(self, audio: np.ndarray) -> None:
        self.played.append(np.array(audio, copy=True))

    def flush(self) -> None:
        self.flushes += 1


class ChunkSink(WholeSink):
    chunked_duck = True


def capture_logs() -> tuple[list[str], list[dict]]:
    lines: list[str] = []
    rows: list[dict] = []
    mouth_mod.ui.event = lambda kind, text, *a, **k: lines.append(text)
    mouth_mod.audio_events.record = lambda kind, **f: rows.append({"kind": kind, **f})
    return lines, rows


def play_and_duck(m: Mouth, seconds: float, duck_at: float) -> None:
    item = np.ones(int(CFG.TTS_SAMPLE_RATE * seconds), dtype=np.float32) * 0.5
    m._audio_q.put(item)
    m._audio_q.put(None)
    th = threading.Thread(target=m._play_loop_aec, daemon=True)
    th.start()
    time.sleep(duck_at)
    m.duck()
    th.join(timeout=seconds + 3)


def main() -> int:
    CFG.DUCK_ON_BARGE_IN = True
    CFG.DUCK_IN_SPEAKER_MODE = False
    CFG.DUCK_ON_WASAPI = True
    vol = _capped_volume()
    lines, rows = capture_logs()

    print("\n\033[1mthe duck on a sink that plays whole sentences\033[0m\n")
    sink = WholeSink()
    m = Mouth(sink=sink)
    check(not m.duck_lands, "a whole-item speaker sink: the duck does not land")
    lines.clear(); rows.clear()
    play_and_duck(m, 0.4, 0.1)
    check(len(sink.played) == 1, "...the sentence went over in one piece",
          f"{len(sink.played)} pushes")
    check(any("[duck]" in s and "not applied" in s for s in lines),
          "...and the [duck] line says the gain was not applied", repr(lines))
    check(any(r["kind"] == "duck" and r.get("applied") is False for r in rows),
          "...and so does the audio-log row", repr(rows))
    m.unduck()

    print("\n\033[1mthe duck on the Windows duplex sink\033[0m\n")
    sink = ChunkSink()
    m = Mouth(sink=sink)
    check(m.duck_lands, "a chunked_duck sink: the duck lands")
    lines.clear(); rows.clear()
    play_and_duck(m, 1.0, 0.15)
    peaks = [float(np.max(np.abs(c))) for c in sink.played if len(c)]
    check(len(sink.played) > 3, "...the sentence is pushed in chunks",
          f"{len(sink.played)} pushes")
    check(peaks and abs(peaks[0] - 0.5 * vol) < 1e-3,
          "...the first chunk plays at full volume", repr(peaks[:3]))
    check(peaks and abs(peaks[-1] - 0.5 * vol * CFG.DUCK_GAIN) < 1e-3,
          "...and the chunks after the duck play at the ducked gain",
          repr(peaks[-3:]))
    check(any("[duck]" in s and "not applied" not in s for s in lines),
          "...and the [duck] line claims the dip only because it happened",
          repr(lines))
    check(any(r["kind"] == "duck" and r.get("applied") is True for r in rows),
          "...as does the audio-log row", repr(rows))
    m.unduck()

    CFG.DUCK_ON_WASAPI = False
    check(not Mouth(sink=ChunkSink()).duck_lands,
          "DUCK_ON_WASAPI off: back to whole sentences")
    CFG.DUCK_ON_WASAPI = True
    CFG.DUCK_ON_BARGE_IN = False
    check(not Mouth(sink=ChunkSink()).duck_lands,
          "DUCK_ON_BARGE_IN off: no duck to land")
    CFG.DUCK_ON_BARGE_IN = True
    check(Mouth().duck_lands, "the plain (PortAudio) leg reads the gain every block")

    print("\n\033[1mthe real WasapiDuplex\033[0m\n")
    from vori.platform.windows.audio import WasapiDuplex
    check(getattr(WasapiDuplex, "chunked_duck", False) is True,
          "WasapiDuplex declares chunked_duck (both candidates inherit it)")
    real = WasapiDuplex(api=object())   # never started: play/flush only
    m = Mouth(sink=real)
    item = np.ones(int(CFG.TTS_SAMPLE_RATE * 2.0), dtype=np.float32) * 0.5
    m._audio_q.put(item)
    th = threading.Thread(target=m._play_loop_aec, daemon=True)
    th.start()
    time.sleep(0.15)
    m.duck()
    time.sleep(0.4)
    with real._lock:
        tail = real._queue[-1].copy() if real._queue else np.zeros(0)
    check(len(tail) and abs(float(np.max(np.abs(tail))) - 0.5 * vol * CFG.DUCK_GAIN) < 1e-3,
          "a duck mid-sentence reaches the render queue at the ducked gain",
          f"tail peak {float(np.max(np.abs(tail))) if len(tail) else None}")
    queued_before = real._queued
    t0 = time.monotonic()
    m.stop(salvage=True)
    took = time.monotonic() - t0
    with real._lock:
        left = real._queued
    check(queued_before > 0 and left == 0,
          "a stop empties the render queue", f"{queued_before} -> {left}")
    check(m.has_salvage, "...and keeps the sentence for a resume")
    m._audio_q.put(None)
    th.join(timeout=3)
    print(f"      (stop returned in {took * 1000:.0f} ms)")

    print(f"\n  {N - len(FAILS)}/{N} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
