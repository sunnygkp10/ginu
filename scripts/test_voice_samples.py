"""Voice preview clips: rotation, disk cache hit/miss, invalidation, recovery.

    python scripts/test_voice_samples.py
"""
from __future__ import annotations

import pathlib
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import voice_samples as vs  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.storage import paths  # noqa: E402
from vori.voice_sample_lines import DEFAULT_LINES, LINES  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'✓' if ok else '✗'} {what}")
    if not ok:
        FAILS.append(what)


class FakeMouth:
    def __init__(self, tts_id="kokoro_onnx"):
        self.calls = 0
        self._tts = type("T", (), {"id": tts_id})()

    def render_sample(self, text, voice):
        self.calls += 1
        return np.zeros(24_000 * 3, dtype=np.float32) + 0.1


with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    paths.cache = lambda name=None: root / name if name else root  # type: ignore[assignment]
    m = FakeMouth()

    print("rotation")
    seen = [vs.next_line("af_bella") for _ in range(len(LINES["af_bella"]) + 1)]
    check(all(a != b for a, b in zip(seen, seen[1:])), "consecutive plays differ")
    check(seen[0] == seen[-1], "rotation wraps round")
    check(vs.lines_for("nobody") == DEFAULT_LINES, "unknown voice falls back to defaults")
    check(all(len(v) >= 4 for v in LINES.values()) and len(LINES) == 11, "four+ lines for each of eleven voices")

    print("cache")
    a = vs.clip(m, "af_heart", "Hello there.")
    check(a is not None and abs(a["duration"] - 3.0) < 0.01 and a["wav_b64"], "miss generates a clip with its duration")
    check(m.calls == 1, "miss synthesised once")
    b = vs.clip(m, "af_heart", "Hello there.")
    check(m.calls == 1 and b == a, "hit replays from disk, no synthesis")
    check(len(list((root / "voice-samples" / "af_heart").glob("*.wav"))) == 1, "one file on disk")
    m2 = FakeMouth()
    vs.clip(m2, "af_heart", "Hello there.")
    check(m2.calls == 0, "a fresh process (new mouth) still hits the disk")

    print("invalidation")
    vs.clip(m, "af_heart", "Different line.")
    check(m.calls == 2, "changed line regenerates")
    vs.clip(m, "af_bella", "Hello there.")
    check(m.calls == 3, "changed voice regenerates")
    m3 = FakeMouth(tts_id="other_tts")
    vs.clip(m3, "af_heart", "Hello there.")
    check(m3.calls == 1, "changed TTS backend regenerates")
    old = CFG.SPEECH_SPEED
    CFG.SPEECH_SPEED = old + 0.25
    try:
        vs.clip(m, "af_heart", "Hello there.")
    finally:
        CFG.SPEECH_SPEED = old
    check(m.calls == 4, "changed speed regenerates")

    print("recovery")
    f = vs._path(m, "af_heart", "Hello there.")
    f.write_bytes(b"not a wav")
    c = vs.clip(m, "af_heart", "Hello there.")
    check(c is not None and m.calls == 5, "corrupt file regenerates silently")
    f.unlink()
    check(vs.clip(m, "af_heart", "Hello there.") is not None and m.calls == 6, "missing file regenerates silently")
    check(vs._read(f) is not None, "regenerated file is readable again")

    print("size cap")
    for i in range(vs.KEEP_PER_VOICE + 4):
        vs.clip(m, "bm_lewis", f"Line {i}.")
    check(len(list((root / "voice-samples" / "bm_lewis").glob("*.wav"))) == vs.KEEP_PER_VOICE, "per-voice files capped")

    print("unloaded voice")
    class Dead(FakeMouth):
        def render_sample(self, text, voice):
            return None
    check(vs.clip(Dead(), "am_adam", "x") is None, "no audio gives None, not a crash")

print("FAIL" if FAILS else "ok")
sys.exit(1 if FAILS else 0)
