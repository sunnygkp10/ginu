#!/usr/bin/env python3
"""The reply hold follows the ASR's measured delay, and the cadence recovers.
The hold's fixed 5 s "no words" cap expired before
words could arrive at a 2.91 s pass, so the reply talked over the user.
One slow boot pass also latched the live tail
off for the whole session.

    python scripts/test_hold_asr_latency.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = os.path.join(tempfile.mkdtemp(prefix="vori-holdasr-"), "home")

from vori import clock  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.inference import budget  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def ears_at(pass_s: float | None, opened_ago: float, words: int = 0) -> Ears:
    e = Ears(on_utterance=lambda *a, **k: None, on_chunk=lambda t: None)
    e._cadence = budget.compute_cadence(pass_s)
    e._capturing = True
    e._capture_opened_at = clock.now() - opened_ago
    e._live_word_count = words
    e._live_words_at = clock.now() - opened_ago
    return e


# The production defaults, which is where the bug lived.
print("\n  \033[1mhold timers follow the measured ASR delay\033[0m\n")

# This session's numbers: 2.91 s pass, tail switched off, chunk cut at 8.7 s.
slow = ears_at(2.91, opened_ago=6.0)
check("slow ASR, 6 s in, no words yet: the hold is still holding",
      VoiceSession._hold_lapsed(slow) == "", VoiceSession._hold_lapsed(slow))
first, gap = slow.words_timing()
check("the unconfirmed bound is never under the first-words delay",
      first >= 8.7 + 2.91, f"first {first:.1f}s")

late = ears_at(2.91, opened_ago=first + 1.0)
check("...and still releases a latched mic once that delay has passed",
      VoiceSession._hold_lapsed(late) == "no words behind the sound")

# Fast ASR keeps the configured floor, not something shorter.
fast = ears_at(1.0, opened_ago=CFG.HOLD_UNCONFIRMED_MS / 1000 + 0.2)
check("fast ASR still releases at the configured cap",
      VoiceSession._hold_lapsed(fast) == "no words behind the sound")

# Words side: a confirmed speaker between two slow partial updates.
between = ears_at(2.91, opened_ago=7.0, words=4)
between._live_words_at = clock.now() - 6.0
check("slow ASR: words 6 s old are not yet 'your words stopped'",
      VoiceSession._hold_lapsed(between) == "", VoiceSession._hold_lapsed(between))
stale = ears_at(2.91, opened_ago=30.0, words=4)
stale._live_words_at = clock.now() - (stale.words_timing()[1] + 1.0)
check("...but words stale past the cadence-scaled window do release",
      VoiceSession._hold_lapsed(stale) == "your words stopped")

print("\n  \033[1mthe cadence recovers from a slow boot sample\033[0m\n")

e = ears_at(2.91, opened_ago=0.0)
check("a 2.91 s boot pass starts with the tail off", e._cadence.tail_on is False)
e._note_pass(3.0, 1.4)
e._note_pass(3.0, 1.5)
check("two live passes are not yet enough to revise it",
      e._cadence.tail_on is False)
e._note_pass(3.0, 1.3)
check("a third fast live pass brings the tail back on",
      e._cadence.tail_on is True and e._cadence.pass_s == 1.4,
      str(e._cadence))
check("...and the hold windows shrink with it",
      e.words_timing()[0] < slow.words_timing()[0])

e = ears_at(1.0, opened_ago=0.0)
for _ in range(3):
    e._note_pass(3.0, 3.5)
check("it works the other way: sustained slow passes switch the tail off",
      e._cadence.tail_on is False)

e = ears_at(2.91, opened_ago=0.0)
for _ in range(5):
    e._note_pass(0.5, 0.05)     # clips too short to represent a real pass
check("clips under the minimum length are not sampled", e._cadence.tail_on is False)

failed = len([r for r in _results if not r])
print(f"\n  \033[1m{len(_results) - failed}/{len(_results)} passed\033[0m\n")
sys.exit(1 if failed else 0)
