#!/usr/bin/env python3
"""Phase 4 check — does interruption actually cut the audio dead?

Two parts. First a mechanical test: start a long sentence, call stop() after
1.5 s, confirm it goes silent immediately instead of finishing the sentence.
Then a live test: it talks, you talk over it, and it should stop mid-word.

Wear earphones for the live half — that's the whole echo strategy.

    .venv/bin/python scripts/test_barge_in.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori.config import CFG  # noqa: E402
from vori.mouth import Mouth  # noqa: E402

LONG = (
    "This is a deliberately long sentence, and it should be cut off partway "
    "through, roughly around here, rather than continuing all the way to the "
    "end, which is where it would otherwise arrive after quite some time."
)


def mechanical(mouth: Mouth) -> None:
    print("\n\033[1m1. Mechanical\033[0m — stop() after 1.5s")
    print("   you should hear it cut mid-sentence, not finish.")
    input("   press enter…")

    mouth.say(LONG)
    time.sleep(1.5)
    t0 = time.time()
    mouth.stop()
    print(f"   stop() returned in {(time.time() - t0) * 1000:.0f}ms")
    time.sleep(0.5)
    print(f"   is_speaking after stop: {mouth.is_speaking}  "
          f"({'\033[32mgood\033[0m' if not mouth.is_speaking else '\033[31mBAD\033[0m'})")


def live(mouth: Mouth) -> None:
    print("\n\033[1m2. Live barge-in\033[0m — talk over it")
    print(f"   thresholds: vad {CFG.BARGE_IN_VAD_THRESHOLD}, "
          f"sustain {CFG.BARGE_IN_SUSTAIN_MS}ms")
    print("   it'll start talking. say something halfway through.")
    input("   press enter…")

    from vori.ears import Ears

    fired = {"at": None, "t0": None}

    def on_barge_in():
        fired["at"] = time.time()
        mouth.stop()
        print(f"\n   \033[33m✂ barge-in fired after "
              f"{fired['at'] - fired['t0']:.1f}s\033[0m")

    ears = Ears(
        on_utterance=lambda a, *_args, **_kw: print(
            f"   captured {len(a) / CFG.SAMPLE_RATE:.1f}s of you talking"),
        is_output_active=lambda: mouth.is_speaking,
        on_barge_in=on_barge_in,
    )
    ears.load()
    ears.start()

    fired["t0"] = time.time()
    mouth.say(LONG + " " + LONG)
    deadline = time.time() + 25
    while time.time() < deadline and fired["at"] is None:
        time.sleep(0.1)

    if fired["at"] is None:
        print("\n   \033[31mnever fired.\033[0m Either you stayed quiet, or the "
              "threshold is too high —\n   lower VORI_BARGE_IN_VAD_THRESHOLD "
              "and try again.")
    else:
        time.sleep(1.5)
    ears.stop()


def main() -> int:
    if not sys.stdin.isatty():
        print("skip: test_barge_in.py is interactive (needs a TTY for "
              "input()) — skipping under a non-interactive shell.")
        return 0
    print(f"\n  voice: {CFG.KOKORO_VOICE}   output: "
          f"{CFG.OUTPUT_DEVICE or 'system default'}")
    mouth = Mouth()
    mouth.start()
    try:
        mechanical(mouth)
        live(mouth)
    except KeyboardInterrupt:
        pass
    finally:
        mouth.stop()
        mouth.close()
    print("\n  done.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
