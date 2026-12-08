#!/usr/bin/env python3
"""Owner detection judges on the mic that heard the voice (per-mic plan T6).

End to end through a real `VoiceSession` (no ears, no model, fake devices):

  §1  The owner on their own mic is accepted (`mode=own`).
  §2  Mid-session switch to a mic with no print: the same voice at 0.62 is
      accepted under fallback, and the row says `mode=fallback`. (Red before
      T6: the single strict 0.70 line refused it.)
  §3  Switch to a mic WITH a print: only that print is used — a voice that
      matches the other mic's print and not this one is refused.
  §4  The pre-Whisper gate and the barge check follow the same rule.
  §5  Regression pins: phone audio abstains with both prints present; the
      toggle's file is never touched by any of it.
  §6  Recording (T7): a recording starts for the mic in use, and a device
      re-read that finds a different mic stops it, saving nothing.

Run:  .venv/bin/python scripts/test_owner_per_mic_gate.py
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
from vori.transport import LocalTransport, Transport  # noqa: E402

built_in, airpods = F.standard_refs()
usb = F.ref("USB-1234", "USB Desk Mic")
BUILT, AIR = "BuiltInMicrophoneDevice", "AA-BB-CC-DD:input"
A, B = F.unit(1), F.unit(2)              # the owner on each mic
fake = F.FakeDevices(built_in)
saved_embed = owner.embed
heard = {"vec": A}
owner.embed = lambda audio, sr: heard["vec"]
voice = np.zeros(3 * CFG.SAMPLE_RATE, dtype=np.float32)
try:
    sess = VoiceSession(no_ears=True)
    sess._owner.install(A, n=5, loo_median=0.95, key=BUILT, label="MacBook Pro Microphone")
    sess._owner.install(B, n=5, loo_median=0.95, key=AIR, label="AirPods Pro")
    owner.set_preference(owner.PREF_ON)
    pref_bytes = open(CFG.OWNER_PREF_PATH, "rb").read()

    print("\n\033[1m1. own mic\033[0m")
    heard["vec"] = F.vec_at(A, 0.94, 1)
    check("owner on the built-in mic: accepted", sess._check_owner(voice)[0])
    row = last("owner_accept")
    check("...row says mode=own, judged by the built-in print",
          (row.get("mode"), row.get("print_mic")), ("own", owner.key_id(BUILT)))

    print("\n\033[1m2. switched mid-session to a mic with no print\033[0m")
    fake.switch_to(usb)
    heard["vec"] = F.vec_at(A, 0.62, 2)
    check("the same voice at 0.62 on the USB mic: accepted", sess._check_owner(voice)[0])
    row = last("owner_accept")
    check("...mode=fallback, line 0.55, on the USB mic",
          (row.get("mode"), row.get("threshold"), row.get("mic")),
          ("fallback", 0.55, owner.key_id("USB-1234")))
    heard["vec"] = F.vec_at(A, 0.40, 3)
    check("a stranger at 0.40 on the USB mic: refused", sess._check_owner(voice)[0], False)
    row = last("owner_rejection")
    check("...the notice was told the fallback line, not 0.70",
          (row.get("threshold"), row.get("mode")), (0.55, "fallback"))

    print("\n\033[1m3. a mic with its own print uses only that print\033[0m")
    fake.switch_to(airpods)
    heard["vec"] = F.vec_at(A, 0.95, 4)     # matches the built-in print only
    check("on the AirPods, a voice matching only the built-in print: refused",
          sess._check_owner(voice)[0], False)
    check("...judged by the AirPods print",
          last("owner_rejection").get("print_mic"), owner.key_id(AIR))
    heard["vec"] = F.vec_at(B, 0.93, 5)
    check("...the AirPods voice: accepted", sess._check_owner(voice)[0])

    print("\n\033[1m4. pre-Whisper gate and barge check, same rule\033[0m")
    saved_gate = CFG.OWNER_GATE_PRE_ASR
    CFG.OWNER_GATE_PRE_ASR = True
    try:
        fake.switch_to(usb)
        heard["vec"] = F.vec_at(A, 0.56, 6)
        ok, score, why = sess._speaker_gate(voice, 3.0)
        check("pre-ASR on a print-less mic: 0.56 passes the 0.50 fallback line", ok)
        fake.switch_to(airpods)
        heard["vec"] = F.vec_at(A, 0.95, 7)
        ok, _, _ = sess._speaker_gate(voice, 3.0)
        check("pre-ASR on the AirPods: the other mic's voice is refused", ok, False)
    finally:
        CFG.OWNER_GATE_PRE_ASR = saved_gate
    fake.switch_to(usb)
    heard["vec"] = F.vec_at(A, 0.62, 8)
    check("barge on a print-less mic: the owner at 0.62 may interrupt",
          sess._is_own_voice(voice), False)
    fake.switch_to(airpods)
    heard["vec"] = F.vec_at(A, 0.95, 9)
    check("barge on the AirPods: the other mic's voice is ignored",
          sess._is_own_voice(voice), True)

    print("\n\033[1m5. regression pins\033[0m")
    sess._active_transport = Transport(source=None, sink=None,
                                       text=lambda s: None, display=None)
    heard["vec"] = F.unit(9)
    check("phone audio with only desk prints: accepted, not judged by them "
          "(its own print is the only judge; see test_owner_phone_print.py)",
          sess._check_owner(voice), (True, "abstain (no phone voiceprint)"))
    sess._active_transport = LocalTransport(sess)
    check("the toggle's file is byte-identical after every switch and verdict",
          open(CFG.OWNER_PREF_PATH, "rb").read(), pref_bytes)
    check("...and detection is still on", owner.preference(), owner.PREF_ON)

    print("\n\033[1m6. recording follows the mic it started on\033[0m")
    from types import SimpleNamespace
    saved_available = owner.available
    owner.available = lambda: True
    sess.mouth = SimpleNamespace(say=lambda text: None,
                                 wait_until_quiet=lambda timeout=0: True)
    try:
        fake.switch_to(airpods)
        ok, _ = sess._owner_enrol_start()
        enrol = sess._owner_enrol
        check("recording starts for the in-use mic",
              (ok, enrol.mic_key, enrol.mic_label), (True, AIR, "AirPods Pro"))
        sess._publish_audio_choice()
        check("a device re-read on the same mic leaves it running", enrol.active)
        fake.switch_to(usb)
        sess._publish_audio_choice()
        enrol.join(5)
        check("a device re-read that finds another mic stops it: nothing saved",
              (enrol.state, enrol.message),
              ("error", "The microphone changed while recording. Nothing was saved."))
        check("...both prints exactly as they were",
              sorted(sess._owner.entries()), sorted([BUILT, AIR]))
    finally:
        owner.available = saved_available
finally:
    owner.embed = saved_embed
    fake.restore()

sys.exit(F.finish("owner per-mic gate"))
