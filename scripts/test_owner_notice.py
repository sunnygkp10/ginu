#!/usr/bin/env python3
""""No voiceprint for this mic yet" (per-mic plan T8, §4.4).

Through a real `VoiceSession` with fake devices, no audio, no model:

  §1  Raised on a switch to a mic with no print, as soon as the switch is
      seen — not after a rejection.
  §2  Not raised: on a mic with its own print, with detection off, in guest
      mode, on a mic that can't be told apart, with no prints, while the
      phone holds the audio.
  §3  "Not now" silences that mic only, for the session; another print-less
      mic raises it again.
  §4  Clears on a save for that mic and when the last print is deleted.
  §5  A near miss judged on the fallback line reports in the banner's kind.
  §6  Never spoken, and the switch's file is never touched.

Run:  .venv/bin/python scripts/test_owner_notice.py
"""
from __future__ import annotations

import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes as F  # noqa: E402

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402

check = F.check
tmp = F.scratch_dir()
CFG.DROP_LOG = False
CFG.OWNER_PRINT_PATH = os.path.join(tmp, "owner.json")
CFG.OWNER_PREF_PATH = os.path.join(tmp, "owner-detection.json")
CFG.OWNER_VERIFY = None
CFG.OWNER_SHADOW = False

from vori.session import VoiceSession  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402

built_in, airpods = F.standard_refs()
usb = F.ref("USB-1234", "USB Desk Mic")
BUILT = "BuiltInMicrophoneDevice"
A = F.unit(1)
fake = F.FakeDevices(built_in)
spoken: list[str] = []


def kind(sess):
    n = sess._owner_view()["notice"]
    return (n or {}).get("kind")


def switch(sess, ref):
    fake.switch_to(ref)
    sess._publish_audio_choice()       # what a pick / device event ends in


try:
    sess = VoiceSession(no_ears=True)
    from types import SimpleNamespace
    sess.mouth = SimpleNamespace(say=spoken.append, say_now=spoken.append,
                                 wait_until_quiet=lambda timeout=0: True)
    sess._owner.install(A, n=5, loo_median=0.95, key=BUILT, label="MacBook Pro Microphone")
    owner.set_preference(owner.PREF_ON)
    pref = open(CFG.OWNER_PREF_PATH, "rb").read()
    pref_mtime = os.stat(CFG.OWNER_PREF_PATH).st_mtime_ns
    sess._publish_owner()                # session start

    print("\n\033[1m1. raised on a switch to a print-less mic\033[0m")
    check("on the mic with a print: nothing", kind(sess), None)
    switch(sess, airpods)
    n = sess._owner_notice.notice or {}
    check("switch to the AirPods: banner raised at once",
          (n.get("kind"), n.get("mic_label")), ("no_print_for_mic", "AirPods Pro"))
    check("...carrying the hashed key, never the raw id",
          (n.get("key_id"), "AA-BB" in str(n)), (owner.key_id("AA-BB-CC-DD:input"), False))
    switch(sess, built_in)
    check("back to the mic with a print: cleared", kind(sess), None)
    check("raising and clearing never wrote the switch's file",
          os.stat(CFG.OWNER_PREF_PATH).st_mtime_ns, pref_mtime)

    print("\n\033[1m2. not raised where it can't help\033[0m")
    owner.set_preference(owner.PREF_OFF)
    switch(sess, airpods)
    check("detection off: nothing", kind(sess), None)
    owner.set_preference(owner.PREF_ON)
    sess._publish_owner()
    check("detection back on: raised", kind(sess), "no_print_for_mic")
    sess._owner_open = True
    sess._publish_owner()
    check("guest mode: nothing", kind(sess), None)
    sess._owner_open = False
    switch(sess, F.ref("USB Mic", name_only=True))
    check("a mic this computer can't tell apart: nothing", kind(sess), None)
    switch(sess, airpods)
    sess._active_transport = Transport(source=None, sink=None,
                                       text=lambda s: None, display=None)
    sess._owner_transport_changed(False)
    check("audio on the phone: cleared", kind(sess), None)
    sess._active_transport = LocalTransport(sess)
    sess._owner_transport_changed(True)
    check("audio home again: raised again", kind(sess), "no_print_for_mic")
    empty = VoiceSession(no_ears=True)
    empty._owner = owner.OwnerPrints(os.path.join(F.scratch_dir(), "owner.json"))
    empty._publish_owner()
    check("no prints at all: nothing", kind(empty), None)

    print("\n\033[1m3. Not now: that mic, this session\033[0m")
    check("Not now", sess._owner_dismiss_notice()[0], True)
    check("...the AirPods banner is gone", kind(sess), None)
    switch(sess, built_in)
    switch(sess, airpods)
    check("...and stays gone for the AirPods this session", kind(sess), None)
    switch(sess, usb)
    check("another print-less mic raises it again",
          (sess._owner_notice.notice or {}).get("mic_label"), "USB Desk Mic")

    print("\n\033[1m4. cleared by a save and by deleting the last print\033[0m")
    sess._owner.install(F.unit(5), n=5, loo_median=0.95, key="USB-1234", label="USB Desk Mic")
    sess._owner_enrol_saved()
    check("a print saved for this mic: cleared", kind(sess), None)
    sess._owner.delete("USB-1234")
    switch(sess, usb)
    check("(print-less again: raised)", kind(sess), "no_print_for_mic")
    sess._owner_delete()
    check("delete every print: cleared", kind(sess), None)

    print("\n\033[1m5. a near miss on the fallback line\033[0m")
    tracker = owner.NoticeTracker(now=lambda: 100.0)
    tracker.show_mic_banner("k1", "AirPods Pro")
    tracker.dismiss()
    fb = {"key_id": "k1", "mic_label": "AirPods Pro"}
    for _ in range(3):
        tracker.record(0.50, 0.55, fallback_mic=fb)
    n = tracker.notice or {}
    check("after Not now, three fallback near misses: the banner's kind, not "
          "'record your voiceprint again'",
          (n.get("kind"), n.get("trigger"), n.get("mic_label")),
          ("no_print_for_mic", "near_miss", "AirPods Pro"))
    t2 = owner.NoticeTracker(now=lambda: 100.0)
    for _ in range(3):
        t2.record(0.65, 0.70)
    check("on a mic with its own print the near miss is unchanged",
          (t2.notice or {}).get("kind"), "near_miss")
    t2.show_mic_banner("k2", "USB")
    check("banner and notice never show together: the banner wins",
          (t2.notice or {}).get("kind"), "no_print_for_mic")

    print("\n\033[1m6. never spoken, never touches the switch\033[0m")
    check("nothing was said", spoken, [])
    src = (inspect.getsource(VoiceSession._owner_banner_sync)
           + inspect.getsource(VoiceSession._owner_mic_moved)
           + inspect.getsource(owner.NoticeTracker))
    code = "\n".join(line.split("#")[0] for line in src.splitlines()
                     if not line.strip().startswith(('"', "'", "-", "`"))
                     and "never" not in line)
    check("the banner path calls no mouth, speaker, turn, swallow or attention code",
          [w for w in ("mouth", ".speaker(", "_send_turn", "_remember_swallowed",
                       "attention", "set_preference") if w in code], [])
    owner.set_preference(owner.PREF_ON)
    check("the switch's file is as the person left it",
          open(CFG.OWNER_PREF_PATH, "rb").read(), pref)
finally:
    fake.restore()

sys.exit(F.finish("owner notice"))
