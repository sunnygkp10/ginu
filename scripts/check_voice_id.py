"""Can pitch actually tell your voice from Kokoro's — on your voice, in your room?

The whole voice check rests on one assumption: that you and the configured
Kokoro voice are far enough apart in pitch to separate. That's true for most
people against `af_heart` at ~199 Hz, and it is emphatically not a law. This
prints the numbers so you can see where you sit rather than find out mid-session.

    python scripts/check_voice_id.py               # record 8 s from the mic
    python scripts/check_voice_id.py --wav some.wav

Read the separation figure. Under VOICEID_MIN_SEPARATION the check will abstain
on everything, which is safe but does nothing — pick a lower-pitched Kokoro voice
(or leave VOICEID off and rely on the level and text tests).
"""
from __future__ import annotations

import argparse
import sys
import wave

import numpy as np

sys.path.insert(0, __file__.rsplit("/scripts/", 1)[0])

from vori.config import CFG, resolve_device
from vori.mouth import Mouth
from vori.voice_id import VoicePrint, estimate_f0


def load_wav(path: str) -> tuple[np.ndarray, int]:
    with wave.open(path) as w:
        sr = w.getframerate()
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0, sr


def record(seconds: float) -> tuple[np.ndarray, int]:
    import sounddevice as sd

    print(f"speak normally for {seconds:.0f}s — a sentence or two, not one word…")
    audio = sd.rec(
        int(seconds * CFG.SAMPLE_RATE),
        samplerate=CFG.SAMPLE_RATE,
        channels=1,
        dtype="float32",
        device=resolve_device(CFG.INPUT_DEVICE, want_input=True),
    )
    sd.wait()
    return audio.reshape(-1), CFG.SAMPLE_RATE


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav")
    ap.add_argument("--seconds", type=float, default=8.0)
    args = ap.parse_args()

    you, sr = load_wav(args.wav) if args.wav else record(args.seconds)

    print(f"\nsynthesising a reference from {CFG.KOKORO_VOICE}…")
    mouth = Mouth()
    ours = mouth.sample(
        "Reading through the file now, and this looks about right to me."
    )

    vp = VoicePrint()
    mine = vp.calibrate_mine(ours, CFG.TTS_SAMPLE_RATE)
    vp.observe_yours(you, sr)
    yours = estimate_f0(you, sr)

    if not mine or not yours:
        print("couldn't find a pitch in one of them — too quiet, or too short.")
        return

    octaves = abs(np.log2(yours / mine))
    print(f"\n  ours  ({CFG.KOKORO_VOICE}): {mine:6.0f} Hz")
    print(f"  yours:                  {yours:6.0f} Hz")
    print(f"  separation:             {octaves:6.2f} octaves "
          f"(need {CFG.VOICEID_MIN_SEPARATION} to use the check at all)")
    print(f"  verdict on your audio:  {vp.whose(you, sr)}")
    print(f"  verdict on our audio:   {vp.whose(ours, CFG.TTS_SAMPLE_RATE)}")

    if octaves < CFG.VOICEID_MIN_SEPARATION:
        print(
            "\n→ too close. The check will abstain on everything, which costs "
            "nothing but buys nothing either. Try a different KOKORO_VOICE."
        )
    else:
        print("\n→ usable. Both verdicts above should name the right speaker.")


if __name__ == "__main__":
    main()
