#!/usr/bin/env python3
"""Measure YOUR setup, then set the thresholds from that data.

Three 4-second measurements — the room, its voice, your voice — and it works out
whether barge-in is even possible on your hardware, and what the numbers should
be. Beats tuning blind against a room nobody can hear.

    .venv/bin/python scripts/calibrate.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori.config import CFG  # noqa: E402

SPEECH = (
    "I'm going to keep talking for a few seconds so we can measure how loud "
    "this sounds to the microphone. Just stay quiet, or talk over me, depending "
    "on what the step asks for. This is only a measurement."
)


def collect(seconds: float, label: str) -> np.ndarray:
    import sounddevice as sd
    from vori.config import resolve_device

    frames: list[np.ndarray] = []
    stream = sd.InputStream(
        samplerate=CFG.SAMPLE_RATE, channels=1, dtype="float32", blocksize=512,
        device=resolve_device(CFG.INPUT_DEVICE, want_input=True),
        callback=lambda i, f, t, s: frames.append(i[:, 0].copy()),
    )
    stream.start()
    end = time.time() + seconds
    while time.time() < end:
        left = end - time.time()
        print(f"   {label} {left:3.0f}s ", end="\r", flush=True)
        time.sleep(0.1)
    stream.stop(); stream.close()
    print("                                        ", end="\r")
    return np.concatenate(frames) if frames else np.zeros(1, np.float32)


def levels(audio: np.ndarray) -> np.ndarray:
    """Per-frame RMS, matching what ears.py computes."""
    n = len(audio) // 512
    if n == 0:
        return np.zeros(1)
    return np.sqrt(np.mean(audio[: n * 512].reshape(n, 512).astype(np.float64) ** 2, axis=1))


def main() -> int:
    import sounddevice as sd
    from vori.mouth import Mouth

    print("\n\033[1mCalibrating\033[0m — three short measurements.\n")
    print(f"  input : {CFG.INPUT_DEVICE or 'system default'}")
    print(f"  output: {CFG.OUTPUT_DEVICE or 'system default'}\n")

    mouth = Mouth()
    print("  loading the voice…")
    mouth.load()
    speech = mouth._synth(SPEECH)
    if speech is None:
        print("  could not synthesise test speech")
        return 1

    # 1 — the room
    input("  \033[1m1/3\033[0m  Silence. Don't talk, don't play anything. [enter]")
    room = levels(collect(4, "measuring room"))
    room_floor = float(np.percentile(room, 50))
    print(f"       room noise: {room_floor:.4f}\n")

    # 2 — its own voice, as heard by the mic
    input("  \033[1m2/3\033[0m  It will talk. \033[1mStay silent.\033[0m [enter]")
    from vori.config import resolve_device
    sd.play(speech, CFG.TTS_SAMPLE_RATE,
            device=resolve_device(CFG.OUTPUT_DEVICE, want_input=False))
    echo = levels(collect(4, "measuring its voice"))
    sd.stop()
    echo_p15 = float(np.percentile(echo, 15))
    echo_p85 = float(np.percentile(echo, 85))
    print(f"       echo into mic: p15 {echo_p15:.4f}   p85 {echo_p85:.4f}\n")

    # 3 — your voice over the top
    input("  \033[1m3/3\033[0m  It will talk again. \033[1mTalk over it, normally.\033[0m [enter]")
    sd.play(speech, CFG.TTS_SAMPLE_RATE,
            device=resolve_device(CFG.OUTPUT_DEVICE, want_input=False))
    both = levels(collect(4, "measuring your voice"))
    sd.stop()
    you_p50 = float(np.percentile(both, 50))
    you_p85 = float(np.percentile(both, 85))
    print(f"       you over it:   p50 {you_p50:.4f}   p85 {you_p85:.4f}\n")

    mouth.close()

    # -- the verdict --
    print("\033[1m" + "─" * 58 + "\033[0m")
    headroom = you_p50 / echo_p85 if echo_p85 > 0 else 999

    if echo_p85 < max(room_floor * 2, 0.008):
        print("\n  \033[32mThe mic can't hear the speaker at all.\033[0m")
        print("  Nothing to do — barge-in works as-is. This is the earphones case.\n")
        return 0

    print(f"\n  Its voice reaches the mic at {echo_p85:.4f}.")
    print(f"  Your voice over it reads      {you_p50:.4f}.")
    print(f"  Headroom: \033[1m{headroom:.1f}x\033[0m\n")

    if headroom < 1.35:
        print("  \033[31mBarge-in is not reliably possible on this setup.\033[0m")
        print("  Your voice isn't meaningfully louder than the echo, so no threshold")
        print("  can separate them — anything that lets you in also lets it")
        print("  interrupt itself. Two real options:\n")
        print("    1. Use earphones. The echo path disappears entirely.")
        print("    2. Turn interruption off:\n")
        print("         export VORI_BARGE_IN=0\n")
        print("  It will then always finish its sentence, and you talk after.\n")
        return 0

    # Sit the bar between the echo and you, biased toward not self-interrupting.
    target = echo_p85 * 1.15
    snr = max(1.3, min(target / echo_p15 if echo_p15 > 0 else 2.0, headroom * 0.75))
    print(f"  \033[32mBarge-in should work.\033[0m Put this in ~/.zshrc:\n")
    print(f"    export VORI_ECHO_SNR={snr:.1f}")
    if headroom < 2.0:
        print(f"    export VORI_BARGE_IN_SUSTAIN_MS=600   # tight margin, be patient")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
