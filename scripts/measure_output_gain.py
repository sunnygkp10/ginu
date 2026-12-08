#!/usr/bin/env python3
"""Measure the level vori hands off, before and after gain — read-only.

SAFE TO RUN ALONGSIDE A LIVE SESSION. This script never opens an audio
device: it loads the Kokoro TTS model into THIS process's own memory and
runs inference only, the same thing `Mouth.sample()` already does for the
voice self-check. It never calls `sounddevice.OutputStream(...)`, never
spawns `native/aec_io`, and never touches CoreAudio. The only cost is a
few seconds of CPU/GPU time to load a model and synthesise one sentence.

WHAT THIS MEASURES, exactly:

  1. Raw Kokoro output for a fixed test sentence — before ANY gain, duck,
     or volume is applied. Vori's own voice, freshly synthesised, at
     whatever level the model produced it.
  2. The same audio after `Mouth._apply_gain`, at the volume currently
     persisted in ~/.vori/volume.json (or 1.0 if none exists yet) — this
     is exactly what gets written to the PortAudio stream on the plain
     (earphones) leg, and — after today's fix to `_play_loop_aec` — exactly
     what gets handed to the AEC helper's stdin on the built-in-speaker
     leg too.
  3. The same again with a duck engaged: CFG.DUCK_GAIN composed on top of
     whatever volume is set, proportionally.

WHAT THIS DOES NOT MEASURE, and cannot from here:

  native/aec_io.swift's wire protocol carries four tags over stdin/stdout:
  audio, flush, ping, micPermission (see its own header comment). Its
  stdout carries ONLY captured microphone audio, already processed by
  voice processing — there is no tag and no code path anywhere that
  echoes back what it actually rendered toward the speaker. So there is no
  digital signal available, from this script or anywhere else in the
  repo, that represents "what CoreAudio's VoiceProcessingIO unit did to
  the output" or "what actually reached the DAC". Answering that needs
  either a physical measurement (a microphone and a loudness meter aimed
  at the real speaker) or instrumenting aec_io.swift itself to log its
  render buffer before AudioUnitRender — this script does neither.

  What this script CAN answer with certainty: whether vori is already
  quiet on its own side, before that hand-off.

    .venv/bin/python scripts/measure_output_gain.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TEXT = ("This is a test of vori's spoken output level, "
        "measured before it ever reaches a device.")


def rms(a: np.ndarray) -> float:
    return float(np.sqrt(np.mean(a.astype(np.float64) ** 2))) if len(a) else 0.0


def peak(a: np.ndarray) -> float:
    return float(np.max(np.abs(a))) if len(a) else 0.0


def dbfs(x: float) -> str:
    return "-inf dBFS" if x <= 0 else f"{20 * np.log10(x):.1f} dBFS"


def run_through_gain(mouth, audio: np.ndarray, block_size: int) -> np.ndarray:
    """The whole utterance through `Mouth._apply_gain`, one block at a
    time — the same block size the plain PortAudio leg uses (`_BLOCK`)."""
    out = []
    for i in range(0, len(audio), block_size):
        out.append(mouth._apply_gain(audio[i:i + block_size].copy()))
    return np.concatenate(out) if out else np.array([], dtype=np.float32)


def main() -> int:
    print("measure_output_gain — read-only, opens no audio device\n")
    print("Loading the Kokoro voice (CPU/GPU inference only)…")

    from vori.config import CFG
    from vori.mouth import _BLOCK, Mouth, _capped_volume
    from vori.volume import OutputVolume

    m = Mouth()
    try:
        m.load()
    except Exception as e:
        print(f"Could not load the TTS backend: {type(e).__name__}: {e}")
        print("This measures vori's own pipeline — without a loaded model "
              "there is nothing to measure.")
        return 1

    # Loads whatever is actually in ~/.vori/volume.json, exactly like a
    # real session start (session.py constructs OutputVolume() the same
    # way) — so the numbers below reflect the real setting, not a
    # fresh default.
    vol = OutputVolume()
    print(f"Persisted volume: {vol.current:.3g}x "
          f"(bounds {CFG.OUTPUT_VOLUME_MIN}-{CFG.OUTPUT_VOLUME_MAX}, "
          f"default {vol.default:.3g})")
    print(f"DUCK_GAIN: {CFG.DUCK_GAIN}    TTS_SAMPLE_RATE: {CFG.TTS_SAMPLE_RATE} Hz\n")

    audio = m.sample(TEXT)
    if audio is None or not len(audio):
        print("Synthesis returned nothing — cannot measure.")
        return 1
    print(f"Synthesised {len(audio)} samples "
          f"({len(audio) / CFG.TTS_SAMPLE_RATE:.2f}s) of: {TEXT!r}\n")

    pre_rms, pre_peak = rms(audio), peak(audio)
    print("1. RAW Kokoro output — before any gain, duck, or volume:")
    print(f"     RMS  {pre_rms:.5f}  ({dbfs(pre_rms)})")
    print(f"     peak {pre_peak:.5f}  ({dbfs(pre_peak)})\n")

    # `_played_gain` starts at 1.0 on a freshly constructed Mouth — preset
    # it to the target so the very first block doesn't carry a one-block
    # ramp-in transient into the average. That transient is real (it
    # happens once, on literally the first block a session ever plays) but
    # it isn't what a full sentence sounds like, which is what this is
    # trying to measure. `_capped_volume()`, not raw CFG.OUTPUT_VOLUME —
    # `_apply_gain` caps at `audio_dsp.MAX_OUTPUT_GAIN`, so presetting to
    # the uncapped value would land this script on a target `_apply_gain`
    # itself would never actually hold.
    m._played_gain = _capped_volume()
    post = run_through_gain(m, audio, _BLOCK)
    post_rms, post_peak = rms(post), peak(post)
    print("2. AFTER Mouth._apply_gain, at the persisted volume — what gets "
          "written to the PortAudio stream (earphones leg) or handed to "
          "aec_io's stdin (built-in-speaker leg, after today's fix):")
    print(f"     RMS  {post_rms:.5f}  ({dbfs(post_rms)})")
    print(f"     peak {post_peak:.5f}  ({dbfs(post_peak)})")
    ratio = post_rms / pre_rms if pre_rms else float("nan")
    print(f"     ratio to raw: {ratio:.4f}  "
          f"(expected ~= capped volume {_capped_volume():.4f}, "
          f"asked-for {CFG.OUTPUT_VOLUME:.4f})\n")

    m.duck()
    m._played_gain = _capped_volume() * CFG.DUCK_GAIN
    ducked = run_through_gain(m, audio, _BLOCK)
    ducked_rms, ducked_peak = rms(ducked), peak(ducked)
    m.unduck()
    print("3. AFTER _apply_gain WITH a duck engaged "
          "(volume x DUCK_GAIN, proportional):")
    print(f"     RMS  {ducked_rms:.5f}  ({dbfs(ducked_rms)})")
    print(f"     peak {ducked_peak:.5f}  ({dbfs(ducked_peak)})")
    dratio = ducked_rms / post_rms if post_rms else float("nan")
    print(f"     ratio to (2): {dratio:.4f}  (expected ~= DUCK_GAIN {CFG.DUCK_GAIN:.4f})\n")

    print("NOT MEASURED: anything past (2)/(3). See this script's own "
          "docstring (top of the file) for exactly why aec_io.swift leaves "
          "no digital trace of what it renders toward the speaker.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
