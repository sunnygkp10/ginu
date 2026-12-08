#!/usr/bin/env python3
"""The word clock the mouth keeps, without loading Kokoro or opening a device.

`_synth`'s job here is narrow and worth pinning down: turn the tokens the
pipeline hands back — which are phoneme-shaped, normalised, and occasionally
unfindable in the text they came from — into cues the renderer can use by
slicing a string. Everything downstream of that (ui.py's highlight, the
freeze) is exercised in scripts/test_ui.py; this is the half that has to
survive a real synthesiser's idea of what a word is.

Run:  .venv/bin/python scripts/test_karaoke.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori.config import CFG
from vori.inference.backends.tts_kokoro_torch import KokoroTorchTTS
from vori.mouth import Mouth

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Token:
    """What misaki hands back: the grapheme, and when it is said."""

    def __init__(self, text, start=None, end=None):
        self.text, self.start_ts, self.end_ts = text, start, end
        self.whitespace = " "


class Result:
    """One `KPipeline.Result`, at the two attributes `_synth` reads."""

    def __init__(self, seconds, tokens):
        self.audio = np.zeros(int(seconds * CFG.TTS_SAMPLE_RATE), dtype=np.float32)
        self.tokens = tokens


def synth(text, *results):
    """Drive the REAL cue walk over the REAL backend, with only Kokoro's
    pipeline faked.

    Since T1.3 the token-to-`WordTiming` conversion lives in
    `backends/tts_kokoro_torch.py` and the cue walk stays in `mouth.py`, so
    a double planted at `Mouth._tts` would skip half of what this file is
    about. Planting it one level lower — at the backend's own `_pipeline`,
    which `_load()` returns as-is when it is already set — keeps both
    halves real and fakes only the model.
    """
    backend = KokoroTorchTTS()
    backend._pipeline = lambda *a, **kw: iter(results)
    m = Mouth()
    m._tts = backend
    return m._synth(text)


print("\n  the word clock\n")

audio, cues = synth(
    "The cache is stale.",
    Result(1.0, [Token("The", 0.0, 0.2), Token("cache", 0.2, 0.5),
                 Token("is", 0.5, 0.6), Token("stale", 0.6, 0.9),
                 Token(".", 0.9, 1.0)]),
)
check("a cue per word, at the moment it starts",
      cues, [(0.0, 3), (0.2, 9), (0.5, 12), (0.6, 18), (0.9, 19)])
check("...and the characters land on word boundaries",
      ["The cache is stale."[:n] for _, n in cues],
      ["The", "The cache", "The cache is", "The cache is stale",
       "The cache is stale."])

# Kokoro normalises what it says ("5" spoken as "five"), so a token that
# can't be found in the text must not drag the cursor backwards — but its
# TIMING is still real, so the span it covers crawls through the token's
# measured window instead of standing still and leaping at the next
# anchor (drift report: numbers, units, identifiers).
_, cues = synth(
    "It costs 5 dollars.",
    Result(1.0, [Token("It", 0.0, 0.1), Token("five", 0.1, 0.4),
                 Token("dollars", 0.4, 0.8)]),
)
check("an unfindable token crawls its measured span",
      (cues[0], cues[-1],
       all(0.1 <= t <= 0.4 for t, _ in cues[1:-1]),
       [n for _, n in cues] == sorted(n for _, n in cues)),
      ((0.0, 2), (0.4, 18), True, True))
check("...leaving the cues still in order",
      all(cues[k] <= cues[k + 1] for k in range(len(cues) - 1)), True)

_, cues = synth(
    "Hello there.",
    Result(1.0, [Token("Hello"), Token("there", 0.5, 0.9)]),
)
check("a token with no timing carries no cue", cues, [(0.5, 11)])

# Long text arrives as several results, each timed from its own zero. The
# offsets have to accumulate or the second half replays the first half's clock.
audio, cues = synth(
    "One. Two.",
    Result(1.0, [Token("One", 0.0, 0.5), Token(".", 0.5, 0.9)]),
    Result(1.0, [Token("Two", 0.1, 0.5), Token(".", 0.5, 0.9)]),
)
check("a second segment's clock starts where the first one's audio ended",
      cues, [(0.0, 3), (0.5, 4), (1.1, 8), (1.5, 9)])
check("...and its audio is concatenated", len(audio),
      2 * CFG.TTS_SAMPLE_RATE)

# One token, several seconds: a path or a figure being spelled out. Lighting
# it whole on its first syllable would stall the highlight for the rest of it.
_, cues = synth(
    "Open vori/ui.py now.",
    Result(3.0, [Token("Open", 0.0, 0.3), Token("vori/ui.py", 0.3, 2.3),
                 Token("now", 2.3, 2.6)]),
)
check("a spelled-out token crawls instead of jumping", len(cues), 12)
check("...starting when it starts", cues[1], (0.3, 6))
check("...ending where the token ends",
      (round(cues[-2][0], 3), cues[-2][1]), (2.1, 15))
check("...and still in order",
      all(cues[k] <= cues[k + 1] for k in range(len(cues) - 1)), True)

_, cues = synth("Hi.", Result(0.5, []))
check("no tokens at all means no clock, and the caller lights it whole",
      cues, [])

print("\n  what is playing, and for how long\n")

m = Mouth()
started: list[tuple] = []
ended: list[tuple] = []
m.on_item_start = lambda text, cues: started.append((text, cues))
m.on_item_end = lambda text, played: ended.append((text, played))

item = np.zeros(1000, dtype=np.float32)
m._labels[id(item)] = "Said out loud."
m._cues[id(item)] = [(0.0, 4)]
check("nothing is playing before anything plays", m.playback_position, None)
m._announce(item)
check("the sentence and its clock reach the listener",
      started, [("Said out loud.", [(0.0, 4)])])
check("...and the position starts running",
      m.playback_position is not None and m.playback_position < 0.5, True)
m._finish(0.75)
check("the end reports how much was actually said",
      ended, [("Said out loud.", 0.75)])
check("...and the position stops being a number", m.playback_position, None)
m._finish(1.0)
check("closing an already-closed item announces nothing twice", len(ended), 1)

# The earcon and the ambient pulse carry no label, and must not leave the last
# real sentence's position running underneath them.
m._labels[id(item)] = "Still here."
m._announce(item)
pulse = np.zeros(10, dtype=np.float32)
m._announce(pulse)
check("a wordless item clears the position", m.playback_position, None)
check("...and announces nothing", len(started), 2)

print(f"\n  {sum(_results)}/{len(_results)} passed\n")
sys.exit(0 if all(_results) else 1)
