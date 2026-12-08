#!/usr/bin/env python3
"""C8 — the `test_speaker` act (plan §3.10).

Drives the real handler on a stub session with a fake mouth that records
`play_audio` calls and never plays. No device, no sound, no waits.

  §1  a normal press: exactly one call, the array non-silent (peak > 0.05),
      0.7–1.0 s at the TTS rate, finite; returns (True, "playing").
  §2  each refusal makes zero calls and returns its sentence, in the order
      remote, switching, blocked, speaking, output not live.
      RED-PROOF: drop the `is_speaking` check; the speaking case goes red.
  §3  cooldown: a second press inside it is refused, one after it succeeds.
  §4  the tone is the same object each time (built once, not per press).

Run:  python scripts/test_test_speaker.py
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG                       # noqa: E402
from vori.session import VoiceSession, make_test_tone  # noqa: E402
from vori.transport import LocalTransport         # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name, ok, detail=""):
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


class Mouth:
    def __init__(self):
        self.calls: list[np.ndarray] = []
        self.is_speaking = False
        self.output_live = True

    def play_audio(self, audio):
        self.calls.append(audio)


class Remote:
    pass


def make_session():
    s = VoiceSession.__new__(VoiceSession)
    s.no_ears = False
    s.mouth = Mouth()
    s._active_transport = LocalTransport(s)
    s._test_tone = make_test_tone()
    s._test_speaker_lock = threading.Lock()
    s._test_speaker_at = None
    return s


CFG.LOCAL_AUDIO = True
CFG.TEST_SOUND_COOLDOWN_S = 1.5

# §1 a normal press
s = make_session()
ok, msg = s._test_speaker()
a = s.mouth.calls[0] if s.mouth.calls else np.zeros(1, np.float32)
secs = len(a) / CFG.TTS_SAMPLE_RATE
check("press returns (True, 'playing')", (ok, msg) == (True, "playing"), (ok, msg))
check("exactly one play_audio call", len(s.mouth.calls) == 1)
check("tone is finite", bool(np.isfinite(a).all()))
check("tone is non-silent (peak > 0.05)", float(np.abs(a).max()) > 0.05)
check("tone lasts 0.7–1.0 s", 0.7 <= secs <= 1.0, secs)

# §2 refusals, one at a time
def refused(name, setup, sentence_part):
    s = make_session()
    setup(s)
    ok, msg = s._test_speaker()
    check(f"{name}: refused with its sentence",
          not ok and sentence_part in msg, (ok, msg))
    check(f"{name}: zero play_audio calls", s.mouth.calls == [])

refused("remote", lambda s: setattr(s, "_active_transport", Remote()), "phone")
refused("switching", lambda s: setattr(s, "_audio_switching", True), "Switching")
refused("blocked (no ears)", lambda s: setattr(s, "no_ears", True), "no microphone")
refused("speaking", lambda s: setattr(s.mouth, "is_speaking", True), "speaking")
refused("output not live", lambda s: setattr(s.mouth, "output_live", False),
        "No speaker is open yet.")

# order: remote beats everything else that is also true
s = make_session()
s._active_transport = Remote()
s._audio_switching = True
s.mouth.is_speaking = True
s.mouth.output_live = False
check("remote is checked first", "phone" in s._test_speaker()[1])
s._active_transport = LocalTransport(s)
check("then switching", "Switching" in s._test_speaker()[1])
s._audio_switching = False
check("then speaking before output-not-live", "speaking" in s._test_speaker()[1])

# §3 cooldown (the clock is moved by editing the stored timestamp)
s = make_session()
s._test_speaker()
ok2, msg2 = s._test_speaker()
check("second press inside the cooldown is refused", not ok2 and len(s.mouth.calls) == 1, msg2)
s._test_speaker_at -= CFG.TEST_SOUND_COOLDOWN_S + 0.1
ok3, _ = s._test_speaker()
check("a press after the cooldown succeeds", ok3 and len(s.mouth.calls) == 2)

# §4 built once
check("the same array object every press", s.mouth.calls[0] is s.mouth.calls[1])

sys.exit(0 if all(_results) else 1)
