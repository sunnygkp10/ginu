"""The mute question is asked once per mute intent, never once per turn.
After the model closed a reply with a quiet tag, Ginu asked to go on mute after
nearly every later turn, and a plain yes still did not mute — it went to the
model, whose speaker-off command parked at the consent gate: one more ask.

What this pins:
  A. A quiet tag is the model standing down, not evidence the user left. It never
     raises the mute question, however many turns follow.
  B. Being ignored (two unanswered nudges, a talking room) asks ONCE. The user's
     answer, whatever it is, settles it; a decline does not re-ask on the
     next turn.
  C. The user's own words are consent: a spoken mute request is a quiet
  request, and a plain yes answers a pending question.
  D. Nothing mutes without either of those.

Run:  python scripts/test_mute_ask_once.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import scratch_home  # noqa: E402

_TMP = scratch_home.make("vori-muteask-")

from vori import clock, ui, wake          # noqa: E402
from vori.config import CFG               # noqa: E402
from vori.session import VoiceSession     # noqa: E402

CFG.INCOGNITO = True
CFG.WORKERS = False
CFG.DEBUG = False
CFG.ABSENCE = False
CFG.ABSENCE_ASK = True

ASK = "Do you want me to go on mute?"
passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
        print(f"  ok  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n        got  {got!r}\n        want {want!r}")


def session():
    """A voice session with no engine: `_send_turn` runs its from-user
    bookkeeping and then refuses, which is all these checks need."""
    sess = VoiceSession(no_ears=True)
    sess._set_mic_mute(False)
    spoken = []
    sess.mouth.say = lambda text, *a, **k: spoken.append(text)
    sess.ears = SimpleNamespace(
        _last_voiced_at=0.0, quiet_for=0.0, frames_since_bind=1,
        submit_owner_embed=lambda voice: None)
    sess.bridge = SimpleNamespace(alive=True)
    sess._brain_error = "no engine in this test"
    sess._retry_brain = lambda: False
    return sess, spoken


def he_says(sess, text):
    """The user speaks (the ears hear voice) and the turn goes to the brain."""
    sess.ears._last_voiced_at = clock.now()
    sess._send_turn(text, from_user=True)


def tick(sess, seconds=0.9):
    """Let the outbound loop run for a few of its 0.4s ticks."""
    sess._shutdown.clear()
    t = threading.Thread(target=sess._outbound_loop, daemon=True)
    t.start()
    time.sleep(seconds)
    sess._shutdown.set()
    t.join(timeout=2)


def asks(spoken):
    return spoken.count(ASK)


# -- A. the sequence: a nudge earlier, then the quiet tag, then talk ---
sess, spoken = session()
sess._last_nudge_at = clock.now() - 120      # a silence nudge, long answered
he_says(sess, "Okay, see you.")
sess._pacing.stand_down()                    # the reply ended in <quiet>
tick(sess)
for line in ("No, I got a call, so I paused you, but now I'm back.",
             "About tomorrow's meeting.",
             "Just leave me for a while.",
             "Why you keep asking?"):
    he_says(sess, line)
    tick(sess)
check("A: a quiet tag followed by four turns of the user's never asks to mute",
      asks(spoken), 0)
check("A: and nothing was muted", (sess.mouth.muted, sess.mode),
      (False, ui.VOICE))

# The same, with the room (not the user) talking after the quiet tag: standing
# down is still not being ignored.
sess, spoken = session()
sess._last_nudge_at = clock.now() - 10
sess._pacing.stand_down()
sess.ears._last_voiced_at = clock.now()
tick(sess)
check("A: a quiet tag plus a talking room does not ask either", asks(spoken), 0)

# -- B. ignored for real: asked once, and the user's answer settles it -------------
sess, spoken = session()
sess._last_nudge_at = clock.now() - 10
sess._pacing._unanswered = CFG.OUTBOUND_IGNORED_LIMIT
sess.ears._last_voiced_at = clock.now() - 5  # the room talked, not to us
tick(sess)
tick(sess)
check("B: ignored in a talking room asks exactly once", asks(spoken), 1)
he_says(sess, "No.")
tick(sess)
he_says(sess, "Let's carry on with the code reading.")
tick(sess)
check("B: a decline does not re-ask on the next turns", asks(spoken), 1)
check("B: and nothing was muted", sess.mouth.muted, False)

# Ignored, AND a quiet tag from an earlier reply: still once.
sess, spoken = session()
sess._last_nudge_at = clock.now() - 10
sess._pacing._unanswered = CFG.OUTBOUND_IGNORED_LIMIT
sess._pacing.stand_down()
sess.ears._last_voiced_at = clock.now() - 5
tick(sess)
for line in ("No.", "What were we saying?", "Right."):
    he_says(sess, line)
    tick(sess)
check("B: ignored then three turns under a stood-down pacing asks once",
      asks(spoken), 1)

# -- C. the user's words are consent -----------------------------------------------
for phrase in ("Yes, please mute yourself.", "Please mute yourself.",
               "Okay, go quiet.", "Can you mute yourself please?",
               "Just mute yourself for a while."):
    check(f"C: quiet request: {phrase!r}", wake.is_quiet_request(phrase), True)
for phrase in ("yes", "please", "Yes, mute the build log.",
               "I will mute the TV", "please mute the tab",
               "can you mute the other tab", "what is mute"):
    check(f"C: not a quiet request: {phrase!r}",
          wake.is_quiet_request(phrase), False)

sess, _ = session()
sess._ask_about_mute()
for phrase in ("Yeah, please do.", "Yes please.", "Yes, go ahead."):
    check(f"C: answers the pending ask: {phrase!r}",
          sess._absence_said_yes(phrase), True)

# -- D. no question pending, no yes counts ----------------------------------
sess, _ = session()
check("D: 'yeah, please do' with nothing asked is nothing",
      sess._absence_said_yes("Yeah, please do."), False)

print(f"\n  {passed}/{passed + failed} passed")
sys.exit(1 if failed else 0)
