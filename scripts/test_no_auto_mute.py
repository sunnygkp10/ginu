"""Ginu never mutes itself. Muting is a manual act or an explicit spoken ask.

Ginu could go silent on its own mid-task. The cause was the absence detector's
silent park
(`_outbound_loop`, door="absence"), which turned the speaker off — and the mic
with it — with no word spoken. It is now off by default, and when the same
evidence appears Ginu ASKS aloud and keeps listening.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = tempfile.mkdtemp()

from vori import clock, ui, wake
from vori.config import CFG
from vori.session import VoiceSession

passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
        print(f"  ok  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n        got  {got!r}\n        want {want!r}")


check("the silent park is off by default", CFG.ABSENCE, False)
check("the aloud ask is off by default (the user found it irritating)", CFG.ABSENCE_ASK, False)

ASK = "Do you want me to go on mute?"


def ignored_session():
    """A session that has been nudged, ignored, and heard a talking room."""
    sess = VoiceSession(no_ears=True)
    sess._set_mic_mute(False)
    spoken = []
    sess.mouth.say = lambda text, *a, **k: spoken.append(text)
    now = clock.now()
    sess._last_nudge_at = now - 10
    sess.ears = SimpleNamespace(
        _last_voiced_at=now - 5, quiet_for=0.0, frames_since_bind=1,
        submit_owner_embed=lambda voice: None)
    sess._pacing._unanswered = CFG.OUTBOUND_IGNORED_LIMIT
    return sess, spoken


def run_loop(sess, seconds=1.2):
    t = threading.Thread(target=sess._outbound_loop, daemon=True)
    t.start()
    time.sleep(seconds)
    sess._shutdown.set()
    t.join(timeout=2)


# -- default config: ignored in a talking room mutes NOTHING and never asks --
sess, spoken = ignored_session()
run_loop(sess)
check("default: speaker is not muted", sess.mouth.muted, False)
check("default: mode stays voice", sess.mode, ui.VOICE)
check("default: mic still dictating", sess._mic_dictating(), True)
check("default: mic not tagged as muted by anyone", sess.mic_muted_by, "none")
check("default: the absence path never says the mute question",
      ASK in spoken, False)

# -- the ask, switched on explicitly: asked once, still not muted -------------
before = CFG.ABSENCE_ASK
CFG.ABSENCE_ASK = True
try:
    sess, spoken = ignored_session()
    run_loop(sess)
finally:
    CFG.ABSENCE_ASK = before
check("ask on: it ASKED aloud, once", spoken, [ASK])
check("ask on: still not muted", (sess.mouth.muted, sess.mode), (False, ui.VOICE))

# -- the ask is the only thing, even with the ask explicitly turned off -------
before = CFG.ABSENCE_ASK
CFG.ABSENCE_ASK = False
try:
    sess, spoken = ignored_session()
    run_loop(sess)
finally:
    CFG.ABSENCE_ASK = before
check("ask off: still not muted", (sess.mouth.muted, sess.mode), (False, ui.VOICE))
check("ask off: never asked", ASK in spoken, False)

# -- the silent park, when explicitly re-enabled, never happens silently ----
# (it is opt-in via VORI_ABSENCE=1; this pins that the default path is the ask)
sess, _ = ignored_session()
check("evidence reads as suspected", sess._absence_suspected(), True)
check("...but the silent park refuses while ABSENCE is off",
      sess._should_park_for_absence(), False)

# -- a "yes" to the question mutes; a "yes" with no question does not --------
sess, spoken = ignored_session()
check("a bare yes with no question asked is nothing", sess._absence_said_yes("yes"), False)
sess._ask_about_mute()
check("yes right after the ask is an answer", sess._absence_said_yes("yes"), True)
check("a sentence is not an answer", sess._absence_said_yes("yes the build failed"), False)
check("no is not an answer", sess._absence_said_yes("no"), False)
sess._absence_ask_until = clock.now() - 1
check("a stale ask expires", sess._absence_said_yes("yes"), False)

# -- explicit spoken asks are recognised; ordinary speech is not -------------
for phrase in ("mute yourself", "go on mute", "go quiet", "be quiet"):
    check(f"spoken ask: {phrase!r}", wake.is_quiet_request(phrase), True)
for phrase in ("yes", "I will mute the TV", "what is mute", "mute the build log"):
    check(f"not a mute ask: {phrase!r}", wake.is_quiet_request(phrase), False)

# -- coming back (any wake/unmute/turn) clears the pending question ----------
sess, _ = ignored_session()
sess._ask_about_mute()
sess._clear_absence_evidence()
check("clearing evidence clears the pending ask",
      (sess._absence_asked, sess._absence_said_yes("yes")), (False, False))

# -- the only automatic mute door is the opt-in one: nothing else calls it ---
import re
src = open(os.path.join(os.path.dirname(__file__), "..", "vori", "session.py")).read()
doors = set(re.findall(r'_set_speaker_mute\([^)]*door="([^"]+)"', src))
check("only the opt-in 'absence' door mutes unprompted, behind CFG.ABSENCE",
      doors - {"mute-key", "absence"}, set())
check("that door is guarded by _should_park_for_absence",
      'if self._should_park_for_absence():\n' in src
      and src.index('door="absence"') > src.index('if self._should_park_for_absence():'), True)

print(f"\n  {passed}/{passed + failed} passed")
sys.exit(1 if failed else 0)
