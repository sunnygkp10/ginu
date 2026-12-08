#!/usr/bin/env python3
"""A short clip that interrupted a reply is judged at the looser owner line
(OWNER_GATE_THRESHOLD, 0.60), never exempted (barge-lag diagnosis, : the
owner's own "Stop." scored 0.60-0.69 against 0.70).

End to end through a real `VoiceSession._check_owner` (no ears, fake
devices, scripted embedding):

  - an interrupting 1.5 s clip at 0.65: accepted, row threshold 0.60
  - the same clip not interrupting: refused at 0.70
  - an interrupting clip that is long (3 s): still 0.70
  - an interrupting stranger at 0.40: still refused — looser, not exempt
  - OWNER_BARGE_LOOSE off: 0.70 again
  - the utterance path passes `interrupting` from `_interrupted`

Run:  python scripts/test_owner_barge_line.py
"""
from __future__ import annotations

import inspect
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes as F  # noqa: E402

import numpy as np  # noqa: E402

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402

check = F.check
tmp = F.scratch_dir()
CFG.DROP_LOG = True
CFG.DROP_LOG_PATH = os.path.join(tmp, "drop-log.jsonl")
os.environ["VORI_DROP_LOG_PATH"] = CFG.DROP_LOG_PATH
CFG.OWNER_PRINT_PATH = os.path.join(tmp, "owner.json")
CFG.OWNER_PREF_PATH = os.path.join(tmp, "owner-detection.json")
CFG.OWNER_VERIFY = None
CFG.OWNER_SHADOW = False
TRACE = os.path.join(tmp, "drop-log.trace.jsonl")


def last(kind: str) -> dict:
    try:
        with open(TRACE) as fh:
            rows = [r for r in (json.loads(x) for x in fh if x.strip())
                    if r.get("kind") == kind]
    except FileNotFoundError:
        rows = []
    return rows[-1] if rows else {}


from vori.session import VoiceSession  # noqa: E402

built_in, _ = F.standard_refs()
BUILT = "BuiltInMicrophoneDevice"
A = F.unit(1)
fake = F.FakeDevices(built_in)
saved_embed = owner.embed
heard = {"vec": A}
owner.embed = lambda audio, sr: heard["vec"]
short = np.zeros(int(1.5 * CFG.SAMPLE_RATE), dtype=np.float32)
long_ = np.zeros(3 * CFG.SAMPLE_RATE, dtype=np.float32)
try:
    sess = VoiceSession(no_ears=True)
    sess._owner.install(A, n=5, loo_median=0.95, key=BUILT,
                        label="MacBook Pro Microphone")
    owner.set_preference(owner.PREF_ON)

    print("\n\033[1ma short interruption is held to the looser line\033[0m")
    heard["vec"] = F.vec_at(A, 0.65, 1)
    check("interrupting 1.5 s clip at 0.65: accepted",
          sess._check_owner(short, interrupting=True)[0])
    check("...at the 0.60 line", last("owner_accept").get("threshold"), 0.6)
    check("the same clip, not interrupting: refused at 0.70",
          sess._check_owner(short)[0], False)
    check("...the notice is told 0.70",
          last("owner_rejection").get("threshold"), 0.7)
    check("an interrupting 3 s clip at 0.65: refused, long clips keep 0.70",
          sess._check_owner(long_, interrupting=True)[0], False)

    print("\n\033[1mlooser, not exempt\033[0m")
    heard["vec"] = F.vec_at(A, 0.40, 2)
    check("an interrupting stranger at 0.40: refused",
          sess._check_owner(short, interrupting=True)[0], False)
    heard["vec"] = F.vec_at(A, 0.65, 3)
    CFG.OWNER_BARGE_LOOSE = False
    check("OWNER_BARGE_LOOSE off: the short interruption is held to 0.70",
          sess._check_owner(short, interrupting=True)[0], False)
    CFG.OWNER_BARGE_LOOSE = True

    print("\n\033[1mwired into the utterance path\033[0m")
    src = inspect.getsource(VoiceSession._process_utterance)
    check("the post-Whisper owner check passes interrupting=_interrupted",
          "interrupting=self._interrupted.is_set()" in src, True)
finally:
    owner.embed = saved_embed
    fake.restore()

sys.exit(F.finish("owner line for a short interruption"))
