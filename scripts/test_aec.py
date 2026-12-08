#!/usr/bin/env python3
"""Does the echo canceller actually work? Measure it, don't assume it.

Plays a loud tone through the SPEAKERS (not earphones) while recording, and
compares the energy that leaks into the mic against a silent baseline.

If AEC works, the two are close: the mic barely hears the speaker, so the mic
staying open during playback won't make it interrupt itself.

    .venv/bin/python scripts/test_aec.py

Turn your speakers up to a normal listening volume first — a quiet test proves
nothing.

`--check-only` runs just the helper-resolution check below and skips the
hardware measurement — no speakers or microphone needed, safe for a plain CI
box with no Xcode command line tools:

    .venv/bin/python scripts/test_aec.py --check-only
"""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori.platform.darwin.audio import coreaudio_vpio  # noqa: E402

MIC_RATE = 16_000
TTS_RATE = 24_000


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) if len(x) else 0.0


def db(x: float) -> float:
    return 20 * np.log10(max(x, 1e-9))


def check_unresolvable_helper_raises_aecunavailable() -> bool:
    """A helper this machine cannot use reads as `AECUnavailable`, and the
    module reports it rather than trying to make one.

    This used to be the "no `swiftc` on PATH" guard: `ensure_helper` shelled
    out to the compiler and a missing toolchain escaped as a bare
    `FileNotFoundError`, which `session.py`'s speaker-mode fallback only
    caught as `AECUnavailable`, so the documented earphones fallback never
    fired. T2.6 deleted the compiling branch outright (FR-34, NFR-7), so the
    failure this replaces it with is the one that is left: no prebuilt
    helper. The claim is the same shape — one exception type, carrying the
    reason — plus the stronger one the deletion bought, that nothing is
    shelled out to at all.

    `subprocess.run` is a tripwire rather than a stub: a call is the failure.
    """
    from vori.platform.darwin import audio as audio_mod

    def tripwire(argv, *_a, **_k):
        raise AssertionError(f"shelled out to {argv!r}")

    real_run, audio_mod.subprocess.run = audio_mod.subprocess.run, tripwire
    real_bin, audio_mod.HELPER_BIN = audio_mod.HELPER_BIN, "/nonexistent/aec_io"
    real_bundled, audio_mod.bundled_helper = audio_mod.bundled_helper, lambda: None
    try:
        try:
            audio_mod.ensure_helper()
            return False           # should have raised, didn't
        except audio_mod.AECUnavailable:
            pass
        except Exception:
            return False
        # ...and the selector's own door says the same thing, with a hint.
        verdict = audio_mod.available()
        return (not verdict.ok) and "not built" in verdict.reason \
            and bool(verdict.hint)
    finally:
        audio_mod.subprocess.run = real_run
        audio_mod.HELPER_BIN = real_bin
        audio_mod.bundled_helper = real_bundled


def main() -> int:
    check_only = "--check-only" in sys.argv
    ok = check_unresolvable_helper_raises_aecunavailable()
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} an unresolvable helper raises AECUnavailable and reports "
          f"a reason, having compiled nothing")
    if check_only:
        return 0 if ok else 1
    if not ok:
        return 1

    print("\n  \033[1mAEC test\033[0m — play OUT LOUD on speakers, not earphones.")
    print("  Stay quiet during both phases.\n")

    dev = coreaudio_vpio()
    dev.start()
    captured: list[np.ndarray] = []
    dev.on_audio = lambda a: captured.append(a)

    time.sleep(1.0)  # let the canceller settle

    # -- baseline: silence --
    print("  1/2  measuring room with nothing playing…")
    captured.clear()
    time.sleep(2.5)
    baseline = np.concatenate(captured) if captured else np.zeros(1, np.float32)
    b = rms(baseline)
    print(f"       room noise floor: {db(b):6.1f} dB")

    # -- with speaker output --
    print("  2/2  measuring while a tone plays through the speakers…")
    dur = 3.0
    t = np.linspace(0, dur, int(TTS_RATE * dur), endpoint=False)
    # A speech-band sweep is a fairer test than a pure tone.
    tone = (0.35 * np.sin(2 * np.pi * (300 + 700 * t / dur) * t)).astype(np.float32)

    captured.clear()
    dev.play(tone)
    time.sleep(0.4)          # skip the ramp-in
    captured.clear()
    time.sleep(dur - 0.8)
    during = np.concatenate(captured) if captured else np.zeros(1, np.float32)
    d = rms(during)
    print(f"       mic during playback: {db(d):6.1f} dB")

    time.sleep(0.6)
    dev.stop()

    # A dead capture path measures 0.0 in both phases, and 0 − 0 used to come
    # out as "+0.0 dB leak: excellent". It did exactly that,
    # against a mic that was delivering pure zeros. A measurement that cannot
    # tell "cancelled" from "deaf" is worse than none, so refuse to conclude.
    if rms(baseline) < 1e-7 and rms(during) < 1e-7:
        print("\n  \033[31mmeasurement invalid\033[0m — the mic delivered no audio at all.")
        print("  That is a dead capture path, not good cancellation. Check the")
        print("  microphone permission and run again from your own terminal.\n")
        return 1

    leak = db(d) - db(b)
    print(f"\n  \033[1mecho leaking into mic: {leak:+.1f} dB above the noise floor\033[0m")
    if leak < 6:
        verdict = "\033[32mexcellent\033[0m — speaker mode should work"
    elif leak < 14:
        verdict = "\033[33mworkable\033[0m — raise BARGE_IN_VAD_THRESHOLD a little"
    else:
        verdict = "\033[31mpoor\033[0m — it will likely interrupt itself; use earphones"
    print(f"  verdict: {verdict}\n")
    print("  For reference, with NO cancellation this is typically +25 to +40 dB.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
