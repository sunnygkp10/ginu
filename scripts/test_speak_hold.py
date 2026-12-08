#!/usr/bin/env python3
"""Don't speak over the user, don't queue behind yourself, don't bin the third nod.

The three session-side defects, replayed without a
microphone, a model or a speaker. Each one owns a piece of the same fault:
  §4.2 speaking in the middle — the mouth never asked the ears whether the user
       was mid-sentence. `ears._listen_loop` splits on `if busy and not
       in_speech`, so an utterance that was ALREADY OPEN when the reply
       started can never reach the barge path again: there is no mechanism by
       vori stops. It talked over an open, capturing sentence.
  §4.3 the user's reply queued behind the undelivered remainder of the previous
       one, whose audio was still reaching the device after the user stopped.

  §4.4 the thrown-away bids — several short acknowledgements over one reply,
  every one discarded
       as nodding along.

Opens no audio device: `VoiceSession(no_ears=True)`, with the mouth and ears
replaced by objects that record what was asked of them.

    python scripts/test_speak_hold.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-speakhold-"), "home")

from types import SimpleNamespace  # noqa: E402

from vori import barge, clock, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

# Not what this file is about, and it would judge (or mock) every utterance.
CFG.ADDRESSING = False


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


class FakeMouth:
    """Records what was said and whether it was cut, nothing else."""

    def __init__(self, speaking: bool = False) -> None:
        self.said: list[str] = []
        self.is_speaking = speaking
        self.stops = 0
        self.muted = False
        # Read by `_note_for_interruption` on the not-a-continuation path.
        self.first_audio_at = None

    def delivery_fault(self) -> str:
        return ""            # the stub speaker always delivers

    def say(self, text: str) -> None:
        self.said.append(text)

    def stop(self, *a, **k) -> None:
        self.stops += 1
        self.is_speaking = False

    def mark_turn_start(self) -> None:
        pass

    def stop_bed(self) -> None:
        pass

    def start_bed(self) -> None:
        pass

    def drop_salvage(self) -> None:
        pass

    def has_salvage(self) -> bool:
        return False

    @property
    def bed_running(self) -> bool:
        return False


class FakeEars:
    """`capturing` is the whole of the interface §4.2 needed and never used."""

    def __init__(self, capturing: bool = False) -> None:
        self.capturing = capturing


class Stop(Exception):
    """Raised by the fake bridge to end `_send_turn` at the send.

    Everything this file asserts about `_send_turn` happens before the payload
    leaves, so stopping there keeps the test off the model, the transcript
    logger and the whole post-turn path.
    """


def fake_bridge() -> SimpleNamespace:
    def _send(_payload):
        raise Stop()

    return SimpleNamespace(alive=True, send=_send, interrupt=lambda: None,
                           wait_for_turn=lambda *a, **k: None)


def send_turn(s: VoiceSession, text: str) -> None:
    try:
        s._send_turn(text)
    except Stop:
        pass


def voice_session() -> VoiceSession:
    """A session with the transcript captured in memory rather than on disk."""
    s = VoiceSession(no_ears=True)
    s.ui.set_mode(ui.VOICE, announce=False)
    s.logged: list[str] = []
    s._log = s.logged.append
    return s


# ---- §4.2 -----------------------------------------------------------------

print("\n  \033[1m§4.2 — the mouth asks the ears first\033[0m\n")

s = voice_session()
s.mouth = FakeMouth()
s.ears = FakeEars(capturing=False)
s._emit("The build finished cleanly.")
check("a quiet room is spoken to immediately", s.mouth.said != [])

# The user is mid-sentence. The reply waits — and this is the case that had NO
# mechanism at all before: `in_speech` is already True, so nothing in
# barge.py, floor.py or drops.py can be reached for the rest of the utterance.
s = voice_session()
s.mouth = FakeMouth()
s.ears = FakeEars(capturing=True)
done = threading.Event()
threading.Thread(
    target=lambda: (s._emit("The build finished cleanly."), done.set()),
    daemon=True).start()
time.sleep(0.3)
check("an open utterance holds the first sentence", s.mouth.said == [],
      f"said {s.mouth.said}")
check("...and nothing is written to the transcript either",
      not any("build finished" in line for line in s.logged))
# The user stops without it becoming a turn — a false capture, or an utterance the
# gates rejected. The reply is late, not lost.
s.ears.capturing = False
done.wait(2.0)
check("...and is released, whole, the moment the user stops",
      s.mouth.said == ["The build finished cleanly."], f"said {s.mouth.said}")

# The user stops, and what they said became a turn. `_on_utterance` calls
# `_preempt_turn` on the listen thread, which sets `_interrupted` BEFORE it
# touches the bridge — so the held sentence is dropped rather than said late,
# which is the point: it is an answer to a sentence the user has since extended.
s = voice_session()
s.mouth = FakeMouth()
s.ears = FakeEars(capturing=True)
done = threading.Event()
threading.Thread(
    target=lambda: (s._emit("The build finished cleanly."), done.set()),
    daemon=True).start()
time.sleep(0.3)
s._interrupted.set()
done.wait(2.0)
check("a held sentence the user interrupted is dropped, not said late",
      s.mouth.said == [], f"said {s.mouth.said}")
check("...and the transcript records the hold rather than the words",
      any("reply held" in line for line in s.logged),
      f"logged {s.logged}")

# Once we are audible the ordinary barge path owns the case. Holding here
# would chop one reply into several with gaps in it.
s = voice_session()
s.mouth = FakeMouth(speaking=True)
s.ears = FakeEars(capturing=True)
s._emit("And the tests pass.")
check("mid-reply, a capture does not hold the next sentence",
      s.mouth.said == ["And the tests pass."], f"said {s.mouth.said}")

# The wedge guard. A mic latched on room noise costs one late reply, not a
# session that never speaks again.
s = voice_session()
s.mouth = FakeMouth()
s.ears = FakeEars(capturing=True)
was, CFG.HOLD_FOR_OPEN_UTTERANCE_MAX_MS = CFG.HOLD_FOR_OPEN_UTTERANCE_MAX_MS, 120
started = clock.now()
s._emit("The build finished cleanly.")
took = clock.now() - started
CFG.HOLD_FOR_OPEN_UTTERANCE_MAX_MS = was
check("a capture that never clears gives up at the ceiling and speaks",
      s.mouth.said != [] and 0.1 <= took < 1.0, f"took {took:.2f}s")

# Text mode has no mouth to talk over the user with. The mouth goes in FIRST and
# the mode is set after: mode is a read of `mouth.muted` (modeone), so
# swapping the mouth in afterwards would have swapped the mode back with it.
s = voice_session()
s.mouth = FakeMouth()
s.ui.set_mode(ui.TEXT, announce=False)
s.ears = FakeEars(capturing=True)
started = clock.now()
s._emit("The build finished cleanly.")
check("text mode never holds — there is nothing to talk over the user with",
      clock.now() - started < 0.5)

# The switch, for a session that wants the old behaviour back.
s = voice_session()
s.mouth = FakeMouth()
s.ears = FakeEars(capturing=True)
was, CFG.HOLD_FOR_OPEN_UTTERANCE = CFG.HOLD_FOR_OPEN_UTTERANCE, False
s._emit("The build finished cleanly.")
CFG.HOLD_FOR_OPEN_UTTERANCE = was
check("HOLD_FOR_OPEN_UTTERANCE=0 restores talking over the user",
      s.mouth.said != [])


# ---- holdreply: words keep the hold, and what the user says next is their turn ----
# Sound opens the hold; only words may keep it,
# and while it holds, the user's carrying-on is the rest of their last turn. Driven
# through a real `Ears` so the word count comes from the same partial the
# conversation panel shows — `_publish_partial`, caption-corpus strip and all.

print("\n  \033[1mholdreply — words keep the hold\033[0m\n")

from vori import floor  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.prompts import continuation_note  # noqa: E402


def live_ears(s: VoiceSession, opened_ago: float = 0.0) -> Ears:
    """A real Ears, mid-capture, wired to the session the way `_start_ears`
    wires it for the two callbacks this section reads."""
    e = Ears(on_utterance=lambda *a, **k: None, on_chunk=lambda text: None,
             is_busy=lambda: s.mouth.is_speaking or s._turn_active.is_set(),
             in_continuation=s._in_continuation)
    e._capturing = True
    e._capture_opened_at = clock.now() - opened_ago
    return e


def he_says(e: Ears, text: str) -> None:
    """A committed chunk of the user's lands and the partial republishes."""
    with e._tail_lock:
        e._heard = text
    e._publish_partial()


def hold_in_background(s: VoiceSession, text: str) -> threading.Event:
    done = threading.Event()
    threading.Thread(target=lambda: (s._emit(text), done.set()),
                     daemon=True).start()
    return done


saved = (CFG.HOLD_UNCONFIRMED_MS, CFG.HOLD_FRESH_WORDS_MS,
         CFG.HOLD_FOR_OPEN_UTTERANCE_MAX_MS)
# Scaled down so the file runs in seconds. The ceiling sits well above both,
# so a pass here can only come from the word rules, never from the ceiling.
CFG.HOLD_UNCONFIRMED_MS, CFG.HOLD_FRESH_WORDS_MS = 400, 400
CFG.HOLD_FOR_OPEN_UTTERANCE_MAX_MS = 4000

# 1. The user is still talking: every new word renews the hold, well past the point
#    where either word rule alone would have let the reply go.
s = voice_session()
s.mouth = FakeMouth()
s.ears = e = live_ears(s)
he_says(e, "so on the")
done = hold_in_background(s, "It really was a big day.")
spoken = ["so on the", "Android", "app", "right", "the", "settings", "page"]
for i in range(2, len(spoken) + 1):         # 0.9 s, against 0.4 s windows
    time.sleep(0.15)
    he_says(e, " ".join(spoken[:i]))
check("fresh words keep the reply held past both word windows",
      s.mouth.said == [] and not done.is_set(), f"said {s.mouth.said}")
e._capturing = False
done.wait(2.0)
check("...and it is spoken once the user stops", s.mouth.said != [])

# 2a. The cap, words side: the user said enough to count, then nothing new while
#     the capture stayed open — a mic latched on the room after they finished.
s = voice_session()
s.mouth = FakeMouth()
s.ears = e = live_ears(s)
he_says(e, "and that is it")
started = clock.now()
s._emit("It really was a big day.")
took = clock.now() - started
check("words that stop arriving release the reply after the fresh window",
      s.mouth.said != [] and 0.3 <= took < 1.5, f"took {took:.2f}s")

# 2b. The cap, sound side: a capture with no words behind it gets
#     HOLD_UNCONFIRMED_MS from the moment it opened, then the reply goes.
s = voice_session()
s.mouth = FakeMouth()
s.ears = e = live_ears(s)
started = clock.now()
s._emit("It really was a big day.")
took = clock.now() - started
check("sound with no words is released at the unconfirmed cap",
      s.mouth.said != [] and 0.3 <= took < 1.5, f"took {took:.2f}s")

# 3. One word is not the user. Whisper will make "you" out of a chair creak, and
#    "Thank you." is its caption-corpus reflex — the strip removes that one
#    before it is ever counted. A capture open past the cap on either says
#    nothing at all, so the reply is not held for it.
for heard, label in (("you", "a single hallucinated word"),
                     ("Thank you.", "Whisper's 'Thank you.'")):
    s = voice_session()
    s.mouth = FakeMouth()
    s.ears = e = live_ears(s, opened_ago=1.0)
    he_says(e, heard)
    started = clock.now()
    s._emit("It really was a big day.")
    took = clock.now() - started
    check(f"{label} does not hold the reply",
          s.mouth.said != [] and took < 0.2,
          f"took {took:.2f}s, counted {e.live_words()[0]} words")

# 4. The merge. The user's last turn went out, the window `_in_continuation` used to
#    close on has long gone, and the reply is held for the sentence they are
#    still saying. That sentence is the rest of the user's message: priced as
#    CONTINUING while the user talks, and sent as a continuation when it lands.
payloads: list[str] = []


def recording_bridge() -> SimpleNamespace:
    def _send(payload):
        payloads.append(payload)
        raise Stop()

    return SimpleNamespace(alive=True, send=_send, interrupt=lambda: None,
                           wait_for_turn=lambda *a, **k: None)


s = voice_session()
s.mouth = FakeMouth()
s.bridge = recording_bridge()
s.ears = e = live_ears(s)
s._turn_active.set()
s._last_turn_at = s._first_text_at = clock.now() - 10.0
he_says(e, "I think since we built it on the Mac")
check("(control) outside a hold, ten seconds on is not a continuation",
      not s._in_continuation())
done = hold_in_background(s, "You're right.")
for more in ("we have this text", "in a lot of places"):
    time.sleep(0.1)
    he_says(e, f"I think since we built it on the Mac {more}")
# The listen loop's own reading, frame by frame (`ears._listen_loop`).
busy = e.is_busy()
continuation = busy and CFG.CONTINUATION_GRACE_MS > 0 and e.in_continuation()
state = e.turn_floor_state(False, continuation)
check("while the reply is held, the user's floor is CONTINUING, not INTERRUPT",
      state == floor.CONTINUING, f"state {state}")
# The user finishes; the endpointer commits and `_on_utterance` preempts.
e._capturing = False
s._preempt_turn()
done.wait(2.0)
check("...the held reply is dropped, never spoken", s.mouth.said == [],
      f"said {s.mouth.said}")
send_turn(s, "we have this text in a lot of places.")
merged = bool(payloads) and payloads[-1].startswith(continuation_note(""))
check("...and the user's words go out as the rest of their last turn",
      merged, f"payload {payloads[-1][:120] if payloads else None!r}")
check("...and the hold flag does not outlive the turn", not s._reply_held)

CFG.HOLD_UNCONFIRMED_MS, CFG.HOLD_FRESH_WORDS_MS, \
    CFG.HOLD_FOR_OPEN_UTTERANCE_MAX_MS = saved


# ---- §4.3 -----------------------------------------------------------------

print("\n  \033[1m§4.3 — a new reply does not queue behind the old one\033[0m\n")

s = voice_session()
s.mouth = FakeMouth(speaking=True)
s.bridge = fake_bridge()
send_turn(s, "what did the tests say?")
check("opening a turn cuts what the mouth is still holding", s.mouth.stops == 1)
check("...and says so in the transcript",
      any("queueing behind it" in line for line in s.logged),
      f"logged {s.logged}")

s = voice_session()
s.mouth = FakeMouth(speaking=False)
s.bridge = fake_bridge()
send_turn(s, "what did the tests say?")
check("a quiet mouth is left alone", s.mouth.stops == 0)

s = voice_session()
s.mouth = FakeMouth(speaking=True)
s.bridge = fake_bridge()
was, CFG.NEW_TURN_CUTS_OLD_REPLY = CFG.NEW_TURN_CUTS_OLD_REPLY, False
send_turn(s, "what did the tests say?")
CFG.NEW_TURN_CUTS_OLD_REPLY = was
check("NEW_TURN_CUTS_OLD_REPLY=0 restores the queue", s.mouth.stops == 0)


# ---- §4.4 -----------------------------------------------------------------

print("\n  \033[1m§4.4 — the second nod is a bid for the floor\033[0m\n")

check("one 'Okay.' is still a nod",
      barge.classify("Okay.") == "backchannel")
check("...and is speech once the user has already said one",
      barge.classify("Okay.", repeated=True) == "speech")
check("`repeated` cannot rescue our own echo",
      barge.classify("Okay.", is_echo=True, repeated=True) == "echo")
check("...nor make noise into speech",
      barge.classify("...", repeated=True) == "noise")

# A logged trio of bids with gaps of 3.42 s and 0.72 s. The gaps are why
# BACKCHANNEL_REPEAT_MS is 4000 and not CONTINUATION_GRACE_MS (3000): at 3 s
# the second
# bid is still binned and two thirds of the failure stands.
s = voice_session()
s.mouth = FakeMouth()
s._recent_spoken.clear()
verdicts = [s._classify_barge("Okay.")]
for gap, text in ((3.422, "Okay."), (0.724, "Yeah, yeah.")):
    # Age the stamp by the logged gap rather than sleeping through it.
    s._last_backchannel_at = clock.now() - gap
    verdicts.append(s._classify_barge(text))
check("the trio as logged: nod, then two bids for the floor",
      verdicts == ["backchannel", "speech", "speech"], f"got {verdicts}")

# An answer is not the first of anything. While a question of ours is
# standing, "yes" is the answer — so it must not arm the counter and turn the
# genuine nod a second later into a bid for the floor.
s = voice_session()
s.mouth = FakeMouth()
s._arm_await(True)
s._turn_active.clear()
check("a spoken answer is still speech", s._classify_barge("yes") == "speech")
check("...and did not arm the repeat counter", s._last_backchannel_at == 0.0)
s._arm_await(False)
check("...so the nod straight after it is still a nod",
      s._classify_barge("yes") == "backchannel")

# The wake word alone over a reply is the name, not a bid for the floor.
s = voice_session()
s.mouth = FakeMouth()
s._recent_spoken.clear()
check("a bare wake word over a reply is a backchannel, not speech",
      (s._classify_barge("ginu."), s._classify_barge("hey ginu"))
      == ("backchannel", "backchannel"))
check("...but the name plus a request is still speech",
      s._classify_barge("ginu stop that and run the tests") == "speech")

# Far enough apart and it is agreement again, twice.
s = voice_session()
s.mouth = FakeMouth()
s._classify_barge("Okay.")
s._last_backchannel_at = clock.now() - (CFG.BACKCHANNEL_REPEAT_MS / 1000) - 1
check("a nod a minute later is still a nod",
      s._classify_barge("Okay.") == "backchannel")

# A nod belongs to the reply it was said over.
s = voice_session()
s.mouth = FakeMouth()
s.bridge = fake_bridge()
s._classify_barge("Okay.")
send_turn(s, "carry on")                     # opens a turn, clears the stamp
check("a new reply starts the count again", s._last_backchannel_at == 0.0)

failed = len([r for r in _results if not r])
print(f"\n  \033[1m{len(_results) - failed}/{len(_results)} passed\033[0m\n")
sys.exit(1 if failed else 0)
