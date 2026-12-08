#!/usr/bin/env python3
"""The wait gets words — cheap ones, honest ones, never the same ones twice.

docs/input-gating-latency-spec.md §7, stage one: a bank of contentless
acknowledgement clips, synthesised once in the session's own voice, cached
on disk, played from RAM the moment a work turn commits. Guarded here:

  - the bank is the spec's size (fifty-plus variants) and every phrase is
    contentless — short, no claims to be wrong about
  - building is idempotent: a phrase already on disk is never re-synthesised,
    and one bad phrase doesn't stop the rest
  - the picker never repeats inside the no-repeat window, and prefers
    silence over repetition when the pool runs dry
  - playback failures and empty banks are silence, never an error

Run:  .venv/bin/python scripts/test_acks.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori import acks
from vori.config import CFG

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


_before = (CFG.ACK_DIR, CFG.ACK_NO_REPEAT)
CFG.ACK_DIR = tempfile.mkdtemp(prefix="vori-acks-")

try:
    # -- the bank itself ----------------------------------------------------
    print("\n\033[1m1. the bank: big, short, contentless\033[0m")
    check("fifty-plus variants, as the spec demands", len(acks.PHRASES) >= 50)
    check("...all of them short enough to be an ack, not a speech",
          all(len(p) <= 30 for p in acks.PHRASES))
    check("...and none repeated", len(set(acks.PHRASES)), len(acks.PHRASES))

    # -- building -----------------------------------------------------------
    print("\n\033[1m2. building: once per phrase, failures skipped\033[0m")
    synthed: list = []

    def synth(text):
        synthed.append(text)
        if text == acks.PHRASES[0]:
            raise RuntimeError("kokoro hiccup")
        return np.ones(1200, dtype=np.float32) * 0.1, []

    bank = acks.AckBank(synth)
    bank._build()
    check("every phrase was attempted", len(synthed), len(acks.PHRASES))
    made = len(os.listdir(CFG.ACK_DIR))
    check("...one clip on disk per phrase that synthesised",
          made, len(acks.PHRASES) - 1)

    synthed.clear()
    bank2 = acks.AckBank(synth)
    bank2._build()
    check("a second build re-records only what failed", len(synthed), 1)

    # -- picking ------------------------------------------------------------
    print("\n\033[1m3. picking: no repeats inside the window, "
          "silence over repetition\033[0m")
    CFG.ACK_NO_REPEAT = 10
    bank3 = acks.AckBank(synth)
    picked = [bank3.pick()[0] for _ in range(10)]
    check("ten picks, ten different phrases", len(set(picked)), 10)

    played: list = []
    mouth = SimpleNamespace(play_audio=lambda a: played.append(len(a)))
    check("play plays", bank3.play(mouth) and played == [1200])

    # a bank with nothing on disk stays silent, without complaint
    CFG.ACK_DIR = tempfile.mkdtemp(prefix="vori-acks-empty-")
    empty = acks.AckBank(synth)
    check("an empty bank is silence, not an error", empty.pick(), None)
    check("...and play reports it honestly", empty.play(mouth), False)

    # a mouth that throws is silence too
    broken = SimpleNamespace(play_audio=lambda a: (_ for _ in ()).throw(
        RuntimeError("device gone")))
    check("a broken device costs nothing", bank3.play(broken), False)

finally:
    CFG.ACK_DIR, CFG.ACK_NO_REPEAT = _before


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
