#!/usr/bin/env python3
"""The phone has its own voiceprint, and the acceptance line is the person's.

End to end through a real `VoiceSession` (no ears, no model). The refusal
side first — each claim below is red if its guard is removed:

  §1  With a phone print, a non-owner phone clip is refused, at the normal
      line, by the phone print (never by a desk print).
  §2  Desk prints never judge phone audio: a clip that matches the desk
      print perfectly is still refused on the phone; and a phone print never
      judges the desk mic.
  §3  With no phone print the clip is ACCEPTED (not rejected) and the quiet
      notice fires — once per session — and the line is NOT lowered to make
      desk prints say something: the shadow row still goes out, tagged
      remote.
  §4  Strictness slider: moving the line below a refused score accepts the
      same clip; reset restores the automatic line; the value persists and
      is validated; the on/off preference is untouched; the recent scores
      are shown.

Run:  python scripts/test_owner_phone_print.py
"""
from __future__ import annotations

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
CFG.OWNER_SHADOW_LOG_PATH = os.path.join(tmp, "owner-log.jsonl")
CFG.OWNER_VERIFY = None
CFG.OWNER_SHADOW = False

from vori.session import VoiceSession  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402

built_in, _airpods = F.standard_refs()
BUILT = "BuiltInMicrophoneDevice"
DESK, PHONE = F.unit(1), F.unit(2)      # the owner's voice on each route
fake = F.FakeDevices(built_in)
saved_embed = owner.embed
heard = {"vec": DESK}
owner.embed = lambda audio, sr: heard["vec"]
voice = np.zeros(3 * CFG.SAMPLE_RATE, dtype=np.float32)


def phone(sess):
    sess._active_transport = Transport(source=None, sink=None,
                                       text=lambda s: None, display=None)


def desk(sess):
    sess._active_transport = LocalTransport(sess)


def notice(sess):
    return (sess._owner_view().get("notice") or {}).get("kind")


def fresh_session(*, desk_print=True, phone_print=True):
    for n in os.listdir(tmp):
        if n.startswith("owner") and not n.endswith(".py"):
            os.remove(os.path.join(tmp, n))
    s = VoiceSession(no_ears=True)
    if desk_print:
        s._owner.install(DESK, n=5, loo_median=0.95, key=BUILT, label="Built-in")
    if phone_print:
        s._owner.install(PHONE, n=5, loo_median=0.95, key=owner.REMOTE_KEY,
                         label=owner.REMOTE_LABEL)
    owner.set_preference(owner.PREF_ON)
    return s


try:
    print("\n\033[1m1. with a phone print, the phone is judged by it\033[0m")
    sess = fresh_session()
    phone(sess)
    heard["vec"] = F.unit(9)
    check("a non-owner phone clip is refused", sess._check_owner(voice)[0], False)
    heard["vec"] = F.vec_at(PHONE, 0.93, 3)
    ok, _ = sess._check_owner(voice)
    check("the owner's phone clip is accepted", ok)
    check("...at the normal 0.70 line, by the phone print",
          (sess._owner_view()["scores"][-1]["line"], sess._owner_view()["phone"]),
          (0.70, {"in_use": True, "has_print": True}))
    heard["vec"] = F.vec_at(PHONE, 0.62, 4)
    check("0.62 on the phone is refused: the line is not lowered for the phone",
          sess._check_owner(voice)[0], False)
    saved = CFG.OWNER_GATE_PRE_ASR
    CFG.OWNER_GATE_PRE_ASR = True
    try:
        heard["vec"] = F.unit(9)
        check("pre-Whisper gate: a non-owner phone clip is refused",
              sess._speaker_gate(voice, 3.0)[0], False)
        heard["vec"] = F.vec_at(PHONE, 0.93, 5)
        check("pre-Whisper gate: the owner's phone clip passes",
              sess._speaker_gate(voice, 3.0)[0])
    finally:
        CFG.OWNER_GATE_PRE_ASR = saved

    print("\n\033[1m2. desk prints never judge the phone, nor it the desk\033[0m")
    heard["vec"] = F.vec_at(DESK, 0.99, 6)     # a perfect desk-print match
    check("a clip matching the desk print is still refused on the phone",
          sess._check_owner(voice)[0], False)
    desk(sess)
    sess._owner_notice.clear()
    heard["vec"] = F.vec_at(PHONE, 0.99, 7)    # a perfect phone-print match
    check("a clip matching the phone print is refused by the desk mic's print",
          sess._check_owner(voice)[0], False)
    s2 = fresh_session(desk_print=False)
    heard["vec"] = F.unit(9)
    check("desk mic with only a phone print: abstains, nothing judges it",
          s2._check_owner(voice), (True, "abstain (no voiceprint recorded)"))

    print("\n\033[1m3. no phone print: accepted, noticed once, line not lowered\033[0m")
    sess = fresh_session(phone_print=False)
    CFG.OWNER_SHADOW = True
    phone(sess)
    heard["vec"] = F.vec_at(DESK, 0.62, 8)     # would pass the 0.55 fallback line
    check("a phone clip with no phone print is accepted, not rejected",
          sess._check_owner(voice), (True, "abstain (no phone voiceprint)"))
    check("...and the quiet notice fired", notice(sess), "no_phone_print")
    sess._owner_dismiss_notice()
    check("...dismissed", notice(sess), None)
    heard["vec"] = F.unit(9)
    check("a second clip is accepted too", sess._check_owner(voice)[0])
    check("...and the notice does not come back this session", notice(sess), None)
    rows = [json.loads(x) for x in open(CFG.OWNER_SHADOW_LOG_PATH)]
    check("shadow scores keep logging with audio_path remote",
          (len(rows) >= 2, {r["audio_path"] for r in rows}), (True, {"remote"}))
    CFG.OWNER_SHADOW = False
    desk(sess)
    check("back at the desk the notice is gone and desk judging is unchanged",
          (notice(sess), sess._check_owner(voice)[0]), (None, False))
    sess = fresh_session(phone_print=False)
    phone(sess)
    sess._check_owner(voice)
    check("the notice offers Record: a phone recording starts under the phone key",
          (sess._owner_view()["can_record"], sess._owner_enrol_start()[0],
           sess._owner_enrol.mic_key), (True, True, owner.REMOTE_KEY))
    desk(sess)
    sess._owner_transport_changed(True)
    check("...and switching to the desk mic cancels it (stop requested)",
          sess._owner_enrol._stop.is_set(), True)

    print("\n\033[1m4. the strictness slider\033[0m")
    sess = fresh_session()
    desk(sess)
    heard["vec"] = F.vec_at(DESK, 0.62, 10)
    check("0.62 is refused at the automatic line", sess._check_owner(voice)[0], False)
    refused = sess._owner_view()["scores"][-1]
    check("...it shows in the recent scores as refused, with its line",
          (refused["score"], refused["accepted"], refused["line"]), (0.62, False, 0.70))
    pref_before = open(CFG.OWNER_PREF_PATH).read()
    check("line view: automatic", sess._owner_view()["line"],
          {"value": 0.70, "default": 0.70, "custom": False, "min": 0.4, "max": 0.9})
    check("moving the line below the refused score: accepted",
          (sess._owner_set_line(0.55)[0], sess._check_owner(voice)[0]), (True, True))
    check("...the same clip, judged at 0.55",
          sess._owner_view()["scores"][-1]["line"], 0.55)
    check("the value persists across a restart (a fresh session reads it)",
          (owner.line_override(), VoiceSession(no_ears=True)._owner_view()["line"]["value"]),
          (0.55, 0.55))
    check("the on/off preference is untouched",
          json.load(open(CFG.OWNER_PREF_PATH))["owner_detection"], "on")
    heard["vec"] = F.vec_at(DESK, 0.40, 11)
    check("a stranger below the new line is still refused", sess._check_owner(voice)[0], False)
    check("a raised line refuses what the default accepted",
          (sess._owner_set_line(0.85)[0],
           (lambda: (heard.update(vec=F.vec_at(DESK, 0.80, 12)), sess._check_owner(voice)[0])[1])()),
          (True, False))
    check("out-of-range values are refused and change nothing",
          (sess._owner_set_line(0.1)[0], sess._owner_set_line(0.99)[0],
           sess._owner_set_line("high")[0], owner.line_override()),
          (False, False, False, 0.85))
    check("reset restores the automatic line",
          (sess._owner_set_line(None)[0], owner.line_override(),
           sess._owner_view()["line"]["custom"]), (True, None, False))
    heard["vec"] = F.vec_at(DESK, 0.62, 13)
    check("...and the clip is refused again", sess._check_owner(voice)[0], False)
    check("the preference file keeps its on/off after reset",
          json.load(open(CFG.OWNER_PREF_PATH)), {"owner_detection": "on"})
    owner.set_preference(owner.PREF_OFF)
    owner.set_line(0.6)
    owner.set_preference(owner.PREF_ON)
    check("toggling the switch keeps the line", owner.line_override(), 0.6)
    owner.set_line(None)
    CFG.OWNER_VERIFY = None
finally:
    owner.embed = saved_embed

sys.exit(F.finish("owner phone print"))
