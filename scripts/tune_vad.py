#!/usr/bin/env python3
"""Tune turn-end patience and the barge-in threshold, by watching it work.

Prints a live VAD meter and marks every turn boundary it detects, without
involving Whisper or the CLI. Use it to answer two of the plan's open questions:

  - Does END_OF_TURN_SILENCE_MS cut you off when you pause mid-thought?
    Talk with deliberate thinking pauses. If it fires during one, raise it.
  - Does BARGE_IN_VAD_THRESHOLD false-trigger on your room?
    Sit quietly with music/typing/traffic going. The bar shows what noise scores.

    .venv/bin/python scripts/tune_vad.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402

turns = 0
t_last = time.time()
playing = [False]   # tune_vad never plays audio; kept for the shared meter


def on_utterance(audio: np.ndarray, during_output: bool = False, *_rest,
                 **_kw) -> None:
    global turns, t_last
    turns += 1
    secs = len(audio) / CFG.SAMPLE_RATE
    print(f"\n  \033[32m▪ turn {turns} ended\033[0m — captured {secs:.1f}s "
          f"({time.time() - t_last:.1f}s since last)          ")
    t_last = time.time()


def on_speech_start() -> None:
    print(f"\n  \033[36m▸ speech started\033[0m                    ")


def main() -> int:
    print(f"""
  turn-end silence : \033[1m{CFG.END_OF_TURN_SILENCE_MS} ms\033[0m   (VORI_END_OF_TURN_SILENCE_MS)
  vad threshold    : \033[1m{CFG.VAD_THRESHOLD}\033[0m       (VORI_VAD_THRESHOLD)
  barge-in thresh  : \033[1m{CFG.BARGE_IN_VAD_THRESHOLD}\033[0m      (VORI_BARGE_IN_VAD_THRESHOLD)
  barge-in loudness: \033[1m{CFG.BARGE_IN_SNR}x\033[0m over floor  (VORI_BARGE_IN_SNR)
  barge-in sustain : \033[1m{CFG.BARGE_IN_SUSTAIN_MS} ms\033[0m    (VORI_BARGE_IN_SUSTAIN_MS)

  Interrupting needs BOTH tests to pass, held for the sustain time:
    \033[1mS\033[0m = Silero thinks it's speech      \033[1mL\033[0m = loud enough vs the room

  \033[1mTo tune out a ticking clock:\033[0m sit quietly and let it run. If you see
  \033[31mWOULD INTERRUPT\033[0m while you're silent, raise VORI_BARGE_IN_SNR until
  it stops. Then talk normally and confirm you still trip it easily.

  Ctrl-C to stop.
""")
    ears = Ears(on_utterance=on_utterance, on_speech_start=on_speech_start)
    ears.load()

    # Wrap the prob function to draw a meter as it goes.
    original = ears._speech_prob

    def metered(frame):
        p = original(frame)
        level = ears._rms(frame)
        floor = ears._noise_floor
        bar_level = ears.interrupt_bar(while_playing=playing[0])

        filled = int(p * 20)
        bar = "█" * filled + "·" * (20 - filled)

        loud = level >= bar_level
        # Both tests must pass to interrupt — show them separately so it's
        # obvious which one a given noise is failing.
        speech_ok = "\033[33mS\033[0m" if p >= CFG.BARGE_IN_VAD_THRESHOLD else "\033[2ms\033[0m"
        loud_ok = "\033[33mL\033[0m" if loud else "\033[2ml\033[0m"
        verdict = ""
        if p >= CFG.BARGE_IN_VAD_THRESHOLD and loud:
            verdict = " \033[31m<< WOULD INTERRUPT\033[0m"
        elif p >= CFG.VAD_THRESHOLD:
            verdict = " \033[36mvoice\033[0m"

        print(f"  {bar} p={p:.2f} [{speech_ok}{loud_ok}]  "
              f"lvl={level:.4f} need>{bar_level:.4f} room={floor:.5f} "
              f"echo={ears._echo_floor:.4f}{verdict}      ",
              end="\r", flush=True)
        return p

    ears._speech_prob = metered  # type: ignore[method-assign]
    ears.start()
    try:
        while True:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        ears.stop()
        print(f"\n\n  {turns} turns detected.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
