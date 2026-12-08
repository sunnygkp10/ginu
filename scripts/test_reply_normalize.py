"""One loudness stage,
upstream of every sink, replacing `REMOTE_REPLY_GAIN_DB`
(`vori/remote/audio.py`) and `LOCAL_REPLY_GAIN_DB` (`vori/mouth.py`) — two
flat per-leg gains, each sized from one measured sentence, each pushed
through a memoryless tanh knee when a loud passage arrived (waveshaping,
not limiting) whenever it stacked past the other's headroom guess.

Part one is synthetic and deterministic: `audio_dsp.normalize_sentence`
brings a quiet sentence and a loud one to the same target regardless of
where they started, with peaks held under the ceiling.

Part two is the red-proof the task asked for: the OLD shape (flat +9 dB,
then the old memoryless tanh knee, ceiling 0.98 / knee 0.35) applied to the
SAME two sentences, to show concretely what it got wrong — the loud one
clears the new peak ceiling, the quiet one misses the new level target by
more than a whisker, because a flat gain cannot know what a given sentence
needs.

Part three is the wiring: `CFG.REMOTE_REPLY_GAIN_DB`/`LOCAL_REPLY_GAIN_DB`
and their apply functions are gone, `Mouth._synth_loop` normalises before
the item ever reaches `_audio_q` (upstream of the sink split), and that
call durably logs one row per utterance (fix 4).

Part four, real Kokoro output, measured — skips itself if `kokoro` isn't
importable.

Run:  python scripts/test_reply_normalize.py
"""
from __future__ import annotations

import math
import os
import pathlib
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

# Sandboxed, like every other test that can touch a durable log — see
# vori/storage/paths.py's VORI_HOME override, resolved per call.
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-normalize-test-")

from vori import audio_dsp  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.inference import roles  # noqa: E402
from vori.mouth import Mouth  # noqa: E402
from vori.storage import audio_events  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def peak(a: np.ndarray) -> float:
    return float(np.max(np.abs(a))) if len(a) else 0.0


def rms(a: np.ndarray) -> float:
    return float(np.sqrt(np.mean(a.astype(np.float64) ** 2))) if len(a) else 0.0


def dbfs(x: float) -> float:
    return 20.0 * math.log10(x) if x > 0 else float("-inf")


# A shape that stands in for a real sentence: mostly moderate voiced
# content with a few brief loud syllables — the same reason a single flat
# scale cannot hit both a level target and a peak ceiling at once (a
# sustained tone at the same crest factor genuinely can't; real speech's
# loud moments are brief, which is exactly what a look-ahead limiter can
# exploit and a memoryless one cannot).
def _make_sentence(peak_scale: float) -> np.ndarray:
    sr = CFG.TTS_SAMPLE_RATE
    n = sr * 2
    rng = np.random.default_rng(0)
    body = (0.09 * peak_scale * np.sin(2 * np.pi * 180 * np.arange(n) / sr)).astype(np.float32)
    body += (0.004 * peak_scale * rng.standard_normal(n)).astype(np.float32)
    for start_ms in (250, 900, 1500):
        s = int(sr * start_ms / 1000)
        e = s + int(sr * 0.004)
        t = np.arange(e - s) / sr
        body[s:e] += 0.30 * peak_scale * np.sin(2 * np.pi * 1200 * t)
    return body


LOUD = _make_sentence(1.0)          # peak ~-8 dBFS, rms ~-24 dBFS — Kokoro's own range
QUIET = _make_sentence(10 ** (-15 / 20))  # the same sentence, said 15 dB quieter


def _old_path(x: np.ndarray, gain_db: float = 9.0) -> np.ndarray:
    """The shape being replaced: flat gain, then the old memoryless tanh
    knee (ceiling 0.98, knee 0.35) — exactly what `REMOTE_REPLY_GAIN_DB`
    and `LOCAL_REPLY_GAIN_DB` did before this change."""
    boosted = x * (10.0 ** (gain_db / 20.0))
    threshold = 0.98 - 0.35
    mag = np.abs(boosted)
    over = mag > threshold
    if not np.any(over):
        return boosted
    bent = threshold + 0.35 * np.tanh((mag - threshold) / 0.35)
    return np.where(over, np.sign(boosted) * bent, boosted).astype(np.float32)


def test_synthetic() -> None:
    print("\n\033[1mnormalize_sentence: quiet and loud land at the same "
          "target (synthetic)\033[0m\n")

    for label, sentence in (("loud", LOUD), ("quiet", QUIET)):
        out, info = audio_dsp.normalize_sentence(sentence, CFG.TTS_SAMPLE_RATE)
        post_rms_dbfs = dbfs(info["post_rms"])
        print(f"  '{label}': pre peak {dbfs(info['pre_peak']):.1f} rms "
              f"{dbfs(info['pre_rms']):.1f} dBFS -> post peak "
              f"{dbfs(info['post_peak']):.1f} rms {post_rms_dbfs:.1f} dBFS "
              f"(reduction {info['reduction_db']:.2f} dB)")
        check(abs(post_rms_dbfs - audio_dsp.TARGET_RMS_DBFS) <= 1.0,
              f"'{label}' sentence lands within 1 dB of "
              f"{audio_dsp.TARGET_RMS_DBFS} dBFS RMS (got {post_rms_dbfs:.2f})")
        check(info["post_peak"] <= audio_dsp.PEAK_CEILING + 1e-6,
              f"'{label}' sentence peak stays at or under "
              f"{audio_dsp.PEAK_CEILING} (got {info['post_peak']:.4f})")
        check(bool(np.all(np.abs(out) <= audio_dsp.PEAK_CEILING + 1e-6)),
              f"'{label}' sentence: literally zero samples in the returned "
              f"array exceed {audio_dsp.PEAK_CEILING} — not just the "
              f"reported metric (max {peak(out):.4f})")
        check(peak(out) <= 1.0 + 1e-6,
              f"'{label}' sentence: the hard np.clip safety net holds "
              f"regardless (peak {peak(out):.4f})")

    silence = np.zeros(4800, dtype=np.float32)
    out, info = audio_dsp.normalize_sentence(silence, CFG.TTS_SAMPLE_RATE)
    check(bool(np.all(out == 0)) and info["reduction_db"] == 0.0,
          "silence is left alone, not blown up chasing a target it has no "
          "level to reach")

    empty = np.zeros(0, dtype=np.float32)
    out, info = audio_dsp.normalize_sentence(empty, CFG.TTS_SAMPLE_RATE)
    check(out.size == 0, "an empty buffer is a no-op, not a crash")


def test_red_proof() -> None:
    print("\n\033[1mred proof: the shape being replaced fails on these "
          "same two sentences\033[0m\n")

    old_loud = _old_path(LOUD)
    old_quiet = _old_path(QUIET)
    print(f"  old path 'loud':  peak {dbfs(peak(old_loud)):.2f} dBFS "
          f"({peak(old_loud):.4f})   rms {dbfs(rms(old_loud)):.2f} dBFS")
    print(f"  old path 'quiet': peak {dbfs(peak(old_quiet)):.2f} dBFS "
          f"({peak(old_quiet):.4f})   rms {dbfs(rms(old_quiet)):.2f} dBFS")

    check(peak(old_loud) > audio_dsp.PEAK_CEILING,
          f"OLD PATH FAILS: a flat +9 dB into the old tanh knee still "
          f"clears the new {audio_dsp.PEAK_CEILING} peak ceiling on the "
          f"loud sentence (peak {peak(old_loud):.4f}) — this is the bug "
          f"fix 3 removes")
    check(abs(dbfs(rms(old_quiet)) - audio_dsp.TARGET_RMS_DBFS) > 1.0,
          f"OLD PATH FAILS: the same flat +9 dB leaves the quiet sentence "
          f"{abs(dbfs(rms(old_quiet)) - audio_dsp.TARGET_RMS_DBFS):.1f} dB "
          f"off the {audio_dsp.TARGET_RMS_DBFS} dBFS target — a flat gain "
          f"cannot equalise two sentences that started at different levels")

    # And the new path fixes both, on the identical inputs.
    new_loud, _ = audio_dsp.normalize_sentence(LOUD, CFG.TTS_SAMPLE_RATE)
    new_quiet, _ = audio_dsp.normalize_sentence(QUIET, CFG.TTS_SAMPLE_RATE)
    check(peak(new_loud) <= audio_dsp.PEAK_CEILING + 1e-6,
          "NEW PATH: the loud sentence's peak is held at the ceiling "
          f"(got {peak(new_loud):.4f})")
    check(abs(dbfs(rms(new_quiet)) - audio_dsp.TARGET_RMS_DBFS) <= 1.0,
          "NEW PATH: the quiet sentence reaches the level target "
          f"(got {dbfs(rms(new_quiet)):.2f} dBFS)")


def test_gains_replaced() -> None:
    print("\n\033[1mthe two per-leg gains are gone, not just bypassed\033[0m\n")

    check(not hasattr(CFG, "REMOTE_REPLY_GAIN_DB"),
          "CFG.REMOTE_REPLY_GAIN_DB no longer exists")
    check(not hasattr(CFG, "LOCAL_REPLY_GAIN_DB"),
          "CFG.LOCAL_REPLY_GAIN_DB no longer exists")
    check(not hasattr(Mouth, "_apply_local_reply_gain"),
          "Mouth._apply_local_reply_gain no longer exists")
    from vori.remote import audio as remote_audio
    check(not hasattr(remote_audio, "_apply_reply_gain"),
          "vori.remote.audio._apply_reply_gain no longer exists")


class _FakeTTS:
    """Stands in for a real backend (`roles.TextToSpeech`): yields exactly
    the buffer handed to it, once, with no word clock — the shape
    `test_inference_backends.py`'s `_Clockless` already established for
    driving `Mouth._synth` without a model loaded."""

    id = "fake"
    device = "cpu"
    has_word_timing = False
    voices = ()

    def __init__(self, audio: np.ndarray) -> None:
        self._audio = audio

    def synthesise(self, text, voice, speed):
        yield roles.Synthesis(audio=self._audio, sample_rate=CFG.TTS_SAMPLE_RATE,
                              words=None)


def test_synth_loop_wiring() -> None:
    print("\n\033[1mMouth._synth_loop normalises before the item reaches "
          "_audio_q, upstream of every sink\033[0m\n")

    m = Mouth()
    m._tts = _FakeTTS(LOUD.copy())
    m._text_q.put("a loud sentence")
    m._text_q.put(None)
    m._synth_loop()

    queued = m._audio_q.get_nowait()
    check(queued is not None and peak(queued) <= audio_dsp.PEAK_CEILING + 1e-6,
          f"the item _synth_loop queued is already normalised "
          f"(peak {peak(queued) if queued is not None else -1:.4f} <= "
          f"{audio_dsp.PEAK_CEILING})")
    check(bool(np.array_equal(queued, LOUD)) is False,
          "...and is not simply the raw Kokoro output untouched")

    # fix 4: one durable row per utterance.
    from datetime import datetime, timezone
    rows = [r for r in _read_jsonl(audio_events.path_for(datetime.now(timezone.utc)))
            if r.get("event") == "utterance_level"]
    check(len(rows) >= 1,
          "a durable 'utterance_level' row landed in logs/audio/<day>.jsonl")
    if rows:
        row = rows[-1]
        check(all(k in row for k in
                  ("pre_peak", "pre_rms", "post_peak", "post_rms", "reduction_db")),
              f"...carrying pre-gain peak/RMS, post-limiter peak/RMS and "
              f"reduction in dB (got keys {sorted(row.keys())})")


def _read_jsonl(rel: str) -> list[dict]:
    import json
    from vori.storage import paths
    p = paths.logs() / rel
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def test_duck_logged() -> None:
    print("\n\033[1mfix 4: duck/unduck get a durable structured row too"
          "\033[0m\n")

    m = Mouth()
    m.duck()
    m.unduck()
    from datetime import datetime, timezone
    rows = _read_jsonl(audio_events.path_for(datetime.now(timezone.utc)))
    kinds = [r["event"] for r in rows if r.get("event") in ("duck", "unduck")]
    check("duck" in kinds and "unduck" in kinds,
          f"both a 'duck' and an 'unduck' row landed durably (got {kinds})")


def test_real_tts() -> None:
    print("\n\033[1mmeasured: real Kokoro output, before and after\033[0m\n")
    try:
        from kokoro import KPipeline
    except Exception as e:
        print(f"  (skipped: kokoro not importable here — {e})")
        return

    import warnings
    warnings.filterwarnings("ignore")
    pipe = KPipeline(lang_code=CFG.KOKORO_LANG, repo_id="hexgrad/Kokoro-82M")

    sentences = {
        "even": "The migration finished and every single test passed.",
        "loud": ("I am so incredibly excited to tell you that this worked "
                 "perfectly! Everything is loud and clear now."),
        "quiet": "Okay.",
    }
    for label, text in sentences.items():
        chunks = []
        for result in pipe(text, voice=CFG.KOKORO_VOICE, speed=CFG.SPEECH_SPEED):
            arr = result.audio.detach().cpu().numpy().astype(np.float32).reshape(-1)
            chunks.append(arr)
        raw = np.concatenate(chunks)
        out, info = audio_dsp.normalize_sentence(raw, CFG.TTS_SAMPLE_RATE)
        post_rms_dbfs = dbfs(info["post_rms"])
        print(f"  '{label}': {len(raw) / CFG.TTS_SAMPLE_RATE:.2f}s  "
              f"pre peak {dbfs(info['pre_peak']):.1f} rms {dbfs(info['pre_rms']):.1f} "
              f"-> post peak {dbfs(info['post_peak']):.1f} rms {post_rms_dbfs:.1f} dBFS")
        check(post_rms_dbfs <= audio_dsp.TARGET_RMS_DBFS + 1.5,
              f"'{label}': real Kokoro output does not come out LOUDER than "
              f"the target plus slack (got {post_rms_dbfs:.2f} dBFS)")
        check(info["post_peak"] <= audio_dsp.PEAK_CEILING + 1e-6,
              f"'{label}': real Kokoro output's peak holds at the ceiling "
              f"(got {info['post_peak']:.4f})")


def main() -> int:
    test_synthetic()
    test_red_proof()
    test_gains_replaced()
    test_synth_loop_wiring()
    test_duck_logged()
    test_real_tts()

    n = len(FAILS)
    if n:
        print(f"\n  \033[31m{n} FAILED\033[0m\n")
        for f in FAILS:
            print(f"    - {f}")
        return 1
    print("\n  all checks passed\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
