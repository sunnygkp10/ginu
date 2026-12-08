#!/usr/bin/env python3
"""ON-43 on the landing: nothing speaks before Start.
This needs VERIFYING rather than assuming, because the door had never been
proven: `_outbound_loop`, `_deliver_driving_item`
and `_speak_unprompted` had gates for pause and for a wave-off and none for
`_landing`. The boot brief is pushed at boot under exactly those conditions,
so on a landing session it could start a turn and talk into a room the user had
not entered yet — and the pending readback, pushed a few lines earlier,
would have inherited it.

So the landing now joins pause at those three gates. Nothing is lost by it:
both lines carry `ttl=0.0`, so they wait on the queue and go out on the
first gap after Start.

Run:  python scripts/test_landing_silence.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-landing-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import outbound, pause, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(is_speaking=False, muted=False, first_audio_at=None,
                         delivery_fault=lambda: "", silent_for=float("inf"),
                         has_salvage=False, cut_remaining=None,
                         output_level=0.0, playback_position=None,
                         said=[], stops=[], ducks=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: self.stops.append(salvage)
        self.duck = lambda: None
        self.unduck = lambda: None
        self.stop_bed = lambda: None
        self.play_audio = lambda a: None
        self.resume = lambda: None
        self.drop_salvage = lambda: None


def session():
    pause.clear()
    s = VoiceSession(no_ears=True)
    s.mouth = Mouth()
    s.ears = None
    s._log = lambda *a, **k: None
    sent: list = []
    silents: list = []
    s._send_turn = lambda text, *a, **k: (sent.append(text),
                                          silents.append(k.get("silent")))
    transcript: list = []
    s._log_turn = lambda who, text, *a, **k: transcript.append((who, text))
    # `no_ears=True` forces `_landing` False at construction (there is no
    # mic to hold closed), so the flag is set here directly — the gates
    # under test read the flag, not how it got there.
    s._landing = True
    return s, sent, silents, transcript


# ---------------------------------------------------------------------------
print("\n\033[1m1. the boot pushes — the readback and the brief — reach the "
      "model but not the room\033[0m")

sess, sent, silents, transcript = session()
sess._outbound.push("while Ginu was down the watcher parked 2 notices",
                    source=outbound.REPORT, tag="nightwatch:pending",
                    via_model=True, ttl=0.0, ref="nightwatch_pending")
check("the readback is queued", len(sess._outbound), 1)
check("the driving door takes it — the model still gets told",
      sess._deliver_driving_item(), True)
check("...but the turn ran SILENT", silents, [True])
check("...so nothing was spoken", sess.mouth.said, [])
check("...and the pacing was not spent on a line nobody heard",
      sess._pacing.gap, sess._pacing._base)

# ---------------------------------------------------------------------------
print("\n\033[1m2. an unprompted line is HELD, not spoken and not "
      "written to the transcript\033[0m")

sess, sent, silents, transcript = session()
held: list = []
sess._hold = lambda text, reply=True: held.append(text)
sess._speak_unprompted("morning — three things landed overnight")
check("nothing reached the mouth", sess.mouth.said, [])
check("nothing reached the transcript before Start", transcript, [])
check("...and the sentence was kept, not dropped",
      held, ["morning — three things landed overnight"])

# ---------------------------------------------------------------------------
print("\n\033[1m3. nothing is lost — Start opens the door and the same "
      "line goes out\033[0m")

sess, sent, silents, transcript = session()
sess._outbound.push("the 'signin3' task finished", source=outbound.TASK,
                    via_model=True, ttl=0.0, tag="signin3")
sess._deliver_driving_item()
check("delivered silently while landing", silents, [True])

sess, sent, silents, transcript = session()
sess._outbound.push("the 'signin3' task finished", source=outbound.TASK,
                    via_model=True, ttl=0.0, tag="signin3")
sess._leave_landing()
check("the landing is over", sess._landing, False)
check("the item survived it", len(sess._outbound), 1)
sess._deliver_driving_item()
check("...and now goes out NOT silent", silents, [False])

# ---------------------------------------------------------------------------
print("\n\033[1m4. the loop itself does not speak while landing\033[0m")

import threading, time  # noqa: E402

sess, sent, silents, transcript = session()
sess._outbound.push("a banked thought", source=outbound.BANKED)
sess._last_audio_at = 0.0
taken: list = []
_real = sess._outbound.take
sess._outbound.take = lambda: taken.append(_real())
t = threading.Thread(target=sess._outbound_loop, daemon=True)
t.start()
time.sleep(1.2)
sess._shutdown.set()
t.join(timeout=2)
check("the ordinary (speaking) door is never reached while landing", taken, [])
check("...and nothing was said", sess.mouth.said, [])
check("...while the item is still there for after Start",
      len(sess._outbound), 1)

# ---------------------------------------------------------------------------
print("\n\033[1m5. the boot trigger is wired, and is NOT part of the "
      "brief\033[0m")

import pathlib  # noqa: E402

src = pathlib.Path(sys.modules["vori.session"].__file__).read_text()
brief = src.index("compose_boot_brief")
nudge = src.index("_push_owned_nudge(\"Ginu just started")
check("boot pushes the owned-work nudge", nudge > brief)
# It must be its OWN push with its own ref — folded into the brief it would
# become one more clause of a status report, which is the shape the whole
# feature is not.
between = src[brief:nudge]
# Since resume T6 the brief's ref comes back from `_continuity_brief_push`
# (always "boot_brief") rather than being spelled at the push.
check("...after the brief's own push has closed",
      "ref=push_ref" in between
      and "_continuity_brief_push" in between)
check("...and behind its own try, so a register it cannot read never stops "
      "a session booting", between.count("except Exception") >= 1)
check("...stamping the idle clock, so the first quiet stretch does not "
      "immediately say it again", "_owned_nudge_at = clock.now()" in
      src[brief:nudge + 200])

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
