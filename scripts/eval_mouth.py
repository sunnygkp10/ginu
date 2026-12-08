#!/usr/bin/env python3
"""Phase 1 mouth eval — Kokoro voices vs Apple's `say`, judged by ear.

Plays the same paragraph through a set of Kokoro voices and then through Apple's
native TTS, reporting how much faster than real time each one generates. The
plan's expectation to verify: Apple is the "fine" tier, Kokoro is the jump to
something you'd actually listen to for an hour.

    .venv/bin/python scripts/eval_mouth.py                          # the good ones
    .venv/bin/python scripts/eval_mouth.py --preset male            # male shootout
    .venv/bin/python scripts/eval_mouth.py --preset male --repeat   # A/B vs af_heart
    .venv/bin/python scripts/eval_mouth.py --voices af_heart,am_michael
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori.config import CFG  # noqa: E402

# A paragraph shaped like something it would actually say to you.
SAMPLE = (
    "Found it — the cache isn't clearing on logout, so the next user picks up "
    "the previous session's token. It's a two line fix in the auth router. "
    "I've got the diff ready, want to see it?"
)

# Grades are Kokoro's own, from VOICES.md in the model repo.
#
# af_heart is the only **A** in the entire model — there is no male equivalent,
# and nothing else is graded above B. So the male shootout is a B-tier contest,
# and af_heart plays first in it as the reference you're measuring against.
GRADES = {
    "af_heart": "A", "af_bella": "A-", "af_nicole": "B-", "bf_emma": "B-",
    "am_michael": "B", "am_fenrir": "B", "am_puck": "B",
    "bm_fable": "B", "bm_george": "B",
    "am_adam": "D", "am_echo": "C", "am_eric": "C", "am_liam": "C",
    "am_onyx": "C", "am_santa": "C", "bm_daniel": "C", "bm_lewis": "C",
}

PRESETS = {
    # every male voice graded B, American then British, anchored by af_heart
    "male": ["af_heart", "am_michael", "am_fenrir", "am_puck",
             "bm_fable", "bm_george"],
    "female": ["af_heart", "af_bella", "af_nicole", "bf_emma"],
    "best": ["af_heart", "af_bella", "am_michael", "am_fenrir", "am_puck",
             "bm_fable", "bm_george", "bf_emma"],
    # the whole C/D tail too, if you want to hear where the floor is
    "all-male": ["af_heart", "am_michael", "am_fenrir", "am_puck", "bm_fable",
                 "bm_george", "am_echo", "am_eric", "am_liam", "am_onyx",
                 "bm_daniel", "bm_lewis", "am_adam", "am_santa"],
}


def speed_ladder(args) -> int:
    """Same voice, same words, climbing speeds — pick the fastest one that still
    sounds like a person rather than someone reading a disclaimer.

    Kokoro's `speed` scales the duration predictor, so pitch doesn't shift and it
    doesn't chipmunk. It does start clipping consonants somewhere past ~1.3;
    where exactly is a matter of taste, which is why this plays rather than tells.
    """
    import sounddevice as sd
    from kokoro import KPipeline

    speeds = [float(s) for s in args.speeds.split(",") if s.strip()]
    pipeline = KPipeline(lang_code=CFG.KOKORO_LANG)

    print(f"\n\033[1m{args.voice}\033[0m at {len(speeds)} speeds")
    print(f"\033[2m  current default is {CFG.SPEECH_SPEED}\033[0m")
    print(f"\n  {args.text}\n")

    for speed in speeds:
        chunks = []
        for _, _, audio in pipeline(args.text, voice=args.voice, speed=speed):
            arr = audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio)
            chunks.append(arr.astype(np.float32).reshape(-1))
        wav = np.concatenate(chunks)
        dur = len(wav) / CFG.TTS_SAMPLE_RATE
        here = "  \033[2m← current\033[0m" if abs(speed - CFG.SPEECH_SPEED) < 0.005 else ""
        print(f"  \033[36mspeed {speed:.2f}\033[0m  {dur:4.1f}s{here}")
        sd.play(wav, CFG.TTS_SAMPLE_RATE)
        sd.wait()
        time.sleep(0.35)

    print(f"""
  Set the winner:

    export VORI_SPEECH_SPEED=1.2

  Add it to your shell profile to make it stick.
""")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="presets: " + " · ".join(PRESETS),
    )
    ap.add_argument("--preset", choices=sorted(PRESETS), default="best",
                    help="which set to audition (default: best)")
    ap.add_argument("--voices", help="explicit comma-separated list, overrides --preset")
    ap.add_argument("--text", default=SAMPLE)
    ap.add_argument("--repeat", action="store_true",
                    help="replay af_heart between each candidate, to A/B properly")
    ap.add_argument("--speeds",
                    help="audition ONE voice at several speeds, e.g. 1.1,1.2,1.3")
    ap.add_argument("--voice", default=CFG.KOKORO_VOICE,
                    help="the voice used by --speeds (default: %(default)s)")
    ap.add_argument("--skip-apple", action="store_true")
    args = ap.parse_args()

    if args.speeds:
        return speed_ladder(args)

    if not args.voices:
        args.voices = ",".join(PRESETS[args.preset])

    import sounddevice as sd
    from kokoro import KPipeline

    print(f"\n\033[1mText\033[0m\n  {args.text}\n")
    print("\033[1mKokoro-82M\033[0m")
    pipeline = KPipeline(lang_code=CFG.KOKORO_LANG)
    cache: dict[str, np.ndarray] = {}

    def synth(voice: str) -> np.ndarray:
        if voice in cache:
            return cache[voice]
        chunks = []
        for _, _, audio in pipeline(args.text, voice=voice, speed=CFG.SPEECH_SPEED):
            arr = audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio)
            chunks.append(arr.astype(np.float32).reshape(-1))
        cache[voice] = np.concatenate(chunks)
        return cache[voice]

    voices = [v.strip() for v in args.voices.split(",") if v.strip()]
    reference = voices[0] if voices else None

    for n, voice in enumerate(voices):
        try:
            # A/B properly: hear the voice you already like immediately before
            # each candidate, instead of trying to remember it four voices later.
            if args.repeat and reference and n > 0:
                print(f"\n  \033[2m(reference: {reference})\033[0m")
                sd.play(synth(reference), CFG.TTS_SAMPLE_RATE)
                sd.wait()
                time.sleep(0.4)

            t0 = time.time()
            wav = synth(voice)
            gen = time.time() - t0
            dur = len(wav) / CFG.TTS_SAMPLE_RATE
            grade = GRADES.get(voice, "?")
            anchor = "  \033[2m← the one you liked\033[0m" if voice == "af_heart" else ""
            speed = (f"  generated {dur:.1f}s in {gen:.2f}s "
                     f"({dur / gen:.1f}x real time)" if gen > 0.01 else "  (cached)")
            print(f"\n  \033[36m{voice}\033[0m \033[2mgrade {grade}\033[0m{anchor}")
            print(f"  \033[2m{speed.strip()}\033[0m")
            sd.play(wav, CFG.TTS_SAMPLE_RATE)
            sd.wait()
        except Exception as e:
            print(f"  {voice}: FAILED — {e}")

    if not args.skip_apple:
        print("\n\033[1mApple native TTS\033[0m (`say`)")
        input("  press enter to hear it…")
        t0 = time.time()
        subprocess.run(["say", args.text])
        print(f"  spoke in {time.time() - t0:.1f}s (generation and playback are"
              f" not separable with `say`)")

    print("\n  Verdict is yours. Set the winner:  "
          "export VORI_KOKORO_VOICE=<voice>\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
