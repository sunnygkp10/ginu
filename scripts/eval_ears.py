#!/usr/bin/env python3
"""Phase 1 ears eval — Whisper sizes vs Apple's native STT, on YOUR voice.

Records you reading a jargon-heavy line, then runs every Whisper size and prints
accuracy-by-eye plus the latency each one costs. The plan's expectation to
verify: Whisper wins clearly on accent + jargon + noise.

    .venv/bin/python scripts/eval_ears.py
    .venv/bin/python scripts/eval_ears.py --seconds 12
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori.config import CFG  # noqa: E402

MODELS = [
    "mlx-community/whisper-small.en-mlx",
    "mlx-community/whisper-medium.en-mlx",
    "mlx-community/whisper-large-v3-turbo",
]

# Deliberately loaded with the things generic STT fumbles.
PROMPTS = [
    "The async handler is registered through Guice, and the ReAct loop retries "
    "on a 429 before it falls back to the cached embedding.",
    "Check whether the idempotency key is propagating through the Kafka consumer, "
    "because the Postgres upsert is silently deduping.",
]


def record(seconds: float) -> np.ndarray:
    import sounddevice as sd

    print(f"\n  recording {seconds:.0f}s — speak now…", flush=True)
    audio = sd.rec(int(seconds * CFG.SAMPLE_RATE), samplerate=CFG.SAMPLE_RATE,
                   channels=1, dtype="float32")
    for remaining in range(int(seconds), 0, -1):
        print(f"  {remaining:2d}s ", end="\r", flush=True)
        time.sleep(1)
    sd.wait()
    print("  done.     ")
    return audio[:, 0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=14)
    ap.add_argument("--prompt", type=int, default=0)
    args = ap.parse_args()

    import mlx_whisper
    import soundfile as sf

    line = PROMPTS[args.prompt % len(PROMPTS)]
    print("\nRead this out loud, at your normal pace:\n")
    print(f"  \033[1m{line}\033[0m")
    input("\n  press enter when ready…")

    audio = record(args.seconds)
    out = Path(CFG.TRANSCRIPT_DIR) / "eval-ears.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(out, audio, CFG.SAMPLE_RATE)
    print(f"  saved {out}")

    print("\n\033[1mWhisper\033[0m")
    for model in MODELS:
        try:
            t0 = time.time()
            r = mlx_whisper.transcribe(
                audio, path_or_hf_repo=model, language="en",
                condition_on_previous_text=False, temperature=0.0,
            )
            dt = time.time() - t0
            name = model.split("/")[-1]
            rtf = dt / (len(audio) / CFG.SAMPLE_RATE)
            print(f"\n  \033[36m{name}\033[0m  {dt:.2f}s  (RTF {rtf:.2f}x)")
            print(f"    {r['text'].strip()}")
        except Exception as e:
            print(f"  {model}: FAILED — {e}")

    print("\n\033[1mApple native STT\033[0m (same wav, for comparison)")
    print("  Run this in a Terminal to compare by ear/eye:")
    print(f"    open -a 'Voice Memos'   # or dictate the same line with fn-fn")
    print("  Apple's Speech framework has no simple CLI; the honest test is to")
    print("  dictate the same sentence into any text field with fn-fn and look")
    print("  at what lands. Judge accent, jargon and noise handling yourself.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
