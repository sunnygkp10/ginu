#!/usr/bin/env python3
"""Two owner-gate bugs (phone route). Each claim is red without its fix.

  §1  A rejected utterance leaves no words on screen: the live partial is
      cleared and the only conversation line is a muted marker that carries
      none of the rejected words.
  §2  Windowed scoring: a clip whose whole-clip score clears the line but
      which holds a clearly-low voiced window (owner, then a stranger) is
      refused; an owner-only clip with the same whole-clip score passes; a
      short clip stays on the whole-clip path; the line is not lowered; the
      per-window scores are logged.
  §3  `owner.embed_windows` drops windows without enough voice.

Run:  python scripts/test_owner_windows_and_retract.py
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes as F  # noqa: E402

import numpy as np  # noqa: E402

from vori import owner, ui  # noqa: E402
from vori.config import CFG  # noqa: E402

check = F.check
CFG.OWNER_WINDOWED = True
tmp = F.scratch_dir()
CFG.DROP_LOG = True
CFG.DROP_LOG_PATH = os.path.join(tmp, "drop-log.jsonl")
os.environ["VORI_DROP_LOG_PATH"] = CFG.DROP_LOG_PATH
CFG.OWNER_PRINT_PATH = os.path.join(tmp, "owner.json")
CFG.OWNER_PREF_PATH = os.path.join(tmp, "owner-detection.json")
CFG.OWNER_SHADOW_LOG_PATH = os.path.join(tmp, "owner-log.jsonl")
CFG.OWNER_VERIFY = None
CFG.OWNER_SHADOW = False

from vori.session import VoiceSession  # noqa: E402
from vori.transport import Transport  # noqa: E402

PHONE = F.unit(2)
SR = CFG.SAMPLE_RATE
voice = np.zeros(7 * SR, dtype=np.float32)
short = np.zeros(int(1.6 * SR), dtype=np.float32)
heard = {"whole": F.vec_at(PHONE, 0.72, 1), "wins": []}
real_embed_windows = owner.embed_windows
owner.embed = lambda audio, sr: heard["whole"]
owner.embed_windows = lambda audio, sr: (
    heard["wins"] if len(audio) > 2.5 * SR else [])


def wins(cosines):
    return [{"start": i * 0.75, "voiced": 1.5, "vec": F.vec_at(PHONE, c, 20 + i)}
            for i, c in enumerate(cosines)]


def session():
    for n in os.listdir(tmp):
        if n.startswith("owner") and not n.endswith(".py"):
            os.remove(os.path.join(tmp, n))
    s = VoiceSession(no_ears=True)
    s._owner.install(PHONE, n=5, loo_median=0.95, key=owner.REMOTE_KEY,
                     label=owner.REMOTE_LABEL)
    owner.set_preference(owner.PREF_ON)
    s._active_transport = Transport(source=None, sink=None,
                                    text=lambda s: None, display=None)
    s.events = []
    s.ui.event = lambda kind, text, level=1, **k: s.events.append((kind, text))
    return s


try:
    print("\n\033[1m1. a rejected utterance leaves no words on screen\033[0m")
    s = session()
    heard["wins"] = []
    heard["whole"] = F.unit(9)
    s._partial = "transfer all the money please"
    check("rejected", s._check_owner(voice)[0], False)
    check("the live partial is cleared", s._partial, "")
    conv = [t for k, t in s.events if ui.KIND_CHANNEL.get(k) == ui.CONVERSATION]
    check("the conversation shows one muted marker", len(conv), 1)
    check("...with none of the rejected words",
          "money" in " ".join(conv), False)
    check("...saying the voice wasn't recognised", "recognise" in conv[0])
    s2 = session()
    heard["whole"] = F.vec_at(PHONE, 0.9, 2)
    s2._partial = "owner words"
    check("an accepted utterance keeps its partial and gets no marker",
          (s2._check_owner(voice)[0], s2._partial,
           [t for k, t in s2.events if k == ui.KIND_MARK]),
          (True, "owner words", []))

    print("\n\033[1m2. windowed scoring: a second voice inside the clip\033[0m")
    s = session()
    heard["whole"] = F.vec_at(PHONE, 0.72, 3)       # clears 0.70 on the blend
    heard["wins"] = wins([0.9, 0.85, 0.88, 0.9, 0.9, 0.85])
    ok, why = s._check_owner(voice)
    check("owner-only clip (whole 0.72, every window high) passes", ok, True)
    heard["wins"] = wins([0.9, 0.88, 0.2, 0.15, 0.2, 0.2])
    ok, why = s._check_owner(voice)
    check("owner then stranger (same whole-clip 0.72) is refused", ok, False)
    check("...naming the low window", "window" in why)
    check("the line was not lowered", s._owner_view()["scores"][-1]["line"], 0.70)
    heard["wins"] = wins([0.9, 0.88])
    check("two windows, one at floor+: still accepted",
          s._check_owner(voice)[0], True)
    heard["wins"] = wins([0.9, 0.2])
    check("a clip with just two windows is judged window-wise",
          s._check_owner(voice)[0], False)
    heard["wins"] = wins([0.9, 0.2])
    check("a short clip stays on the whole-clip path (accepted at 0.72)",
          s._check_owner(short)[0], True)
    CFG.OWNER_WINDOWED = False
    check("windowing off: the blend passes (the old behaviour)",
          s._check_owner(voice)[0], True)
    CFG.OWNER_WINDOWED = True
    rows = [json.loads(l) for l in open(CFG.OWNER_SHADOW_LOG_PATH)
            if '"windows"' in l]
    check("per-window scores are logged",
          (len(rows) >= 2, rows[0]["verdict"], rows[1]["verdict"],
           len(rows[1]["windows"])), (True, "ok", "refused", 6))

    print("\n\033[1m3. embed_windows drops windows without voice\033[0m")
    class Slot:
        def embed_windows(self, audio, sr):
            v = F.unit(1)
            return [(0, int(1.6 * sr), v), (int(0.8 * sr), int(2.4 * sr), v),
                    (int(3.2 * sr), int(4.8 * sr), v)]
    t = np.arange(int(4.8 * SR)) / SR
    audio = (0.2 * np.sin(2 * np.pi * 150 * t)).astype(np.float32)
    audio[int(2.6 * SR):] = 0.0                      # silence: window 3 is empty
    from vori.inference import select
    saved = select.use
    select.use = lambda role: Slot()
    try:
        got = real_embed_windows(audio, SR)
    finally:
        select.use = saved
    check("only the two voiced windows survive", [w["start"] for w in got], [0.0, 0.8])
finally:
    pass

sys.exit(F.finish("owner windows + retract"))
