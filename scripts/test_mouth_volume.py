"""Output volume × duck: composition, clipping, the AEC-leg gap, and the
duck/unduck log.

Every check reads the level a block or item ACTUALLY comes out at — RMS or
peak on the returned array — never `mouth._gain` or `CFG.OUTPUT_VOLUME`
directly. A test that asserted the internal flag instead of the waveform
would still pass against a build that read the flag correctly but forgot to
multiply it into the samples, which is exactly the AEC-leg bug this file
exists to pin down (`_play_loop_aec`'s default branch used to hand the
helper `item` completely unscaled — CFG.OUTPUT_VOLUME set to anything had
zero effect on the built-in-speaker leg, the one leg this investigation is
about).

    python scripts/test_mouth_volume.py
"""

from __future__ import annotations

import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import audio_dsp, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.mouth import Mouth  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def rms(a: np.ndarray) -> float:
    return float(np.sqrt(np.mean(a.astype(np.float64) ** 2))) if len(a) else 0.0


def peak(a: np.ndarray) -> float:
    return float(np.max(np.abs(a))) if len(a) else 0.0


class FakeAECSink:
    """Same stand-in test_mouth_mute.py uses for `coreaudio_vpio`: records
    exactly what it's handed rather than writing to the Swift helper."""

    def __init__(self) -> None:
        self.played: list[np.ndarray] = []

    def play(self, audio: np.ndarray) -> None:
        self.played.append(audio.copy())

    def flush(self) -> None:
        pass


def settle(m: Mouth, block: np.ndarray, n: int = 20) -> np.ndarray:
    """Run enough blocks through `_apply_gain` for the ramp to finish, and
    return the last one — the steady-state level, not a transient."""
    out = block
    for _ in range(n):
        out = m._apply_gain(block.copy())
    return out


def main() -> int:
    print("\n\033[1moutput volume × duck composition\033[0m\n")
    saved_volume = CFG.OUTPUT_VOLUME
    block = np.ones(1024, dtype=np.float32)

    try:
        # -- volume alone scales the actual samples, not just a flag --------
        CFG.OUTPUT_VOLUME = 1.0
        m = Mouth()
        out = settle(m, block)
        check(abs(peak(out) - 1.0) < 1e-6, "volume 1.0 passes audio at full scale")

        CFG.OUTPUT_VOLUME = 0.5
        m = Mouth()
        out = settle(m, block)
        check(abs(peak(out) - 0.5) < 1e-3,
              f"volume 0.5 halves the actual peak (got {peak(out):.4f})")

        # -- a duck is PROPORTIONAL to volume, not a jump to an absolute floor
        CFG.OUTPUT_VOLUME = 1.0
        m = Mouth()
        settle(m, block)
        m.duck()
        ducked_at_full = peak(settle(m, block, n=5))
        check(abs(ducked_at_full - CFG.DUCK_GAIN) < 1e-3,
              f"at volume 1.0, a duck lands at DUCK_GAIN ({ducked_at_full:.4f} vs "
              f"{CFG.DUCK_GAIN})")

        CFG.OUTPUT_VOLUME = 0.5
        m = Mouth()
        settle(m, block)
        m.duck()
        ducked_at_half = peak(settle(m, block, n=5))
        expected = 0.5 * CFG.DUCK_GAIN
        check(abs(ducked_at_half - expected) < 1e-3,
              f"at volume 0.5, a duck lands at 0.5 * DUCK_GAIN "
              f"({ducked_at_half:.4f} vs {expected:.4f}), not at DUCK_GAIN alone "
              f"({CFG.DUCK_GAIN}) — a duck must not overwrite volume")
        # The ratio is the real claim: however loud "normal" is, ducking
        # drops it by the same factor.
        ratio_full = ducked_at_full / 1.0
        ratio_half = ducked_at_half / 0.5
        check(abs(ratio_full - ratio_half) < 1e-3,
              f"the duck's proportional drop is the same at both volumes "
              f"({ratio_full:.4f} vs {ratio_half:.4f})")
        m.unduck()

        # -- boosting above the ceiling is CAPPED, not clipped into distortion
        # (OUTPUT_VOLUME 2.0 used to flat-clip a near-ceiling
        # block at 1.0 for every sample — audible as a
        # broken-sounding speaker. _apply_gain now caps the effective multiplier at
        # audio_dsp.MAX_OUTPUT_GAIN, so a post-normalise block — whose peak
        # never exceeds PEAK_CEILING — never reaches the clip boundary.)
        CFG.OUTPUT_VOLUME = 2.0
        m = Mouth()
        # The real post-normalise peak ceiling, not an arbitrary near-1.0
        # value — that's the loudest input _apply_gain is ever actually
        # handed.
        ceiling_block = np.full(1024, audio_dsp.PEAK_CEILING, dtype=np.float32)
        out = settle(m, ceiling_block)
        expected = audio_dsp.PEAK_CEILING * audio_dsp.MAX_OUTPUT_GAIN
        check(abs(peak(out) - expected) < 1e-3,
              f"a 2x request on a ceiling-peak block is capped at "
              f"MAX_OUTPUT_GAIN ({audio_dsp.MAX_OUTPUT_GAIN:.4f}), landing "
              f"at {expected:.4f}, not flat-clipped at 1.0 (got {peak(out):.4f})")
        check(peak(out) <= 1.0 + 1e-6, "...and still never exceeds 1.0")

        # A real, non-constant sentence (transient peaks, not a flat tone)
        # through the actual normaliser, then _apply_gain at the cap: the
        # clip at the end of _apply_gain must be a never-fires safety net,
        # same as normalize_sentence's own — not doing any real work.
        sr = CFG.TTS_SAMPLE_RATE
        n_samp = sr * 2
        rng = np.random.default_rng(1)
        raw = (0.08 * np.sin(2 * np.pi * 170 * np.arange(n_samp) / sr)).astype(np.float32)
        raw += (0.01 * rng.standard_normal(n_samp)).astype(np.float32)
        for start_ms in (300, 800, 1400, 1800):
            s = int(sr * start_ms / 1000)
            e = s + int(sr * 0.005)
            t = np.arange(e - s) / sr
            raw[s:e] += 0.5 * np.sin(2 * np.pi * 1000 * t)
        sentence, _ = audio_dsp.normalize_sentence(raw, sr)

        m2 = Mouth()
        m2._played_gain = audio_dsp.MAX_OUTPUT_GAIN  # steady state, no ramp transient
        boosted_parts = []
        for i in range(0, len(sentence), 1024):
            boosted_parts.append(m2._apply_gain(sentence[i:i + 1024].copy()))
        boosted = np.concatenate(boosted_parts)
        expected_full = np.clip(sentence * audio_dsp.MAX_OUTPUT_GAIN, -1.0, 1.0)
        check(bool(np.allclose(boosted, expected_full, atol=1e-5)),
              "a real sentence boosted to the cap matches a flat multiply "
              "exactly — the safety-net clip never actually engages")

        def longest_flat_run(a: np.ndarray, threshold: float = 0.999) -> int:
            hot = np.abs(a) >= threshold
            best = run = 0
            for v in hot:
                run = run + 1 if v else 0
                best = max(best, run)
            return best

        run_len = longest_flat_run(boosted)
        check(run_len <= 3,
              f"OUTPUT_VOLUME 2.0 on a real sentence leaves no hard-clipped "
              f"run (longest run at/above 0.999 was {run_len} samples)")

        # -- stop()/resume() land on the CURRENT volume, not always 1.0 ------
        CFG.OUTPUT_VOLUME = 0.4
        m = Mouth()
        settle(m, block)          # steady-state at 0.4
        m.stop()
        # The very first block after stop() must already read 0.4 — landed
        # on directly, not ramped up from 1.0 and back down.
        first = m._apply_gain(block.copy())
        check(abs(peak(first) - 0.4) < 1e-6,
              f"the block right after stop() is already at the current "
              f"volume, not full scale (got {peak(first):.4f})")

        # -- the AEC leg (built-in speaker/coupled path): volume must reach --
        # the sink, not just the internal gain. This is the branch that used
        # to send `item` straight to `sink.play()` with nothing applied.
        CFG.OUTPUT_VOLUME = 0.3
        sink = FakeAECSink()
        aec = Mouth(sink=sink)
        item = np.ones(2048, dtype=np.float32)
        aec._audio_q.put(item)
        aec._audio_q.put(None)
        aec._play_loop_aec()
        check(bool(sink.played) and abs(peak(sink.played[0]) - 0.3) < 1e-3,
              f"AEC leg: a lowered volume reaches the sink "
              f"(peak {peak(sink.played[0]) if sink.played else -1:.4f}, want 0.3)")

        CFG.OUTPUT_VOLUME = 1.0
        sink2 = FakeAECSink()
        aec2 = Mouth(sink=sink2)
        aec2._audio_q.put(item.copy())
        aec2._audio_q.put(None)
        aec2._play_loop_aec()
        check(bool(sink2.played) and abs(peak(sink2.played[0]) - 1.0) < 1e-6,
              "AEC leg: volume 1.0 is still a no-op copy, unchanged behaviour")

        # -- duck() / unduck() log the edge, not every redundant call --------
        seen: list[tuple[str, str]] = []
        real_event = ui.event

        def spy(kind: str, text: str, level: int = 1) -> None:
            seen.append((kind, text))

        ui.event = spy
        try:
            m2 = Mouth()
            m2.duck()
            m2.duck()          # already ducked — must not log a second time
            m2.unduck()
            m2.unduck()        # already unducked — must not log a second time
        finally:
            ui.event = real_event
        duck_lines = [t for _, t in seen if "[duck]" in t]
        unduck_lines = [t for _, t in seen if "[unduck]" in t]
        check(len(duck_lines) == 1 and len(unduck_lines) == 1,
              f"duck/unduck log exactly one line per edge "
              f"(got {len(duck_lines)} duck, {len(unduck_lines)} unduck): {seen}")
        check(any(kind == ui.KIND_NOTICE for kind, _ in seen),
              "the duck/unduck log rides the same KIND_NOTICE machine-channel "
              "route as the pause banner, not a new mechanism")

    finally:
        CFG.OUTPUT_VOLUME = saved_volume

    n = 14
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
