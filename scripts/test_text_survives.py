#!/usr/bin/env python3
"""The text channel outlives the speaker.
Vori's output leg was parked by a `close_output()`
whose matching reopen never ran. Playback stopped, and because a reply only
reaches the transcript when the play loop announces it, the screen stopped
too: twenty-five replies queued invisibly behind the dead speaker, then went
into "cancelled 25 queued sentences" when the user reached for pause. vori could not
report its own broken speaker, because the report was itself a spoken
sentence.

What is guarded here:

  A. `Mouth.delivery_fault` — the four symptoms of a speaker that will not be
     heard, including the general one (the play queue has stopped moving),
     and, just as important, the cases that must NOT read as broken: a healthy
     idle mouth, a sentence queued a moment ago, a mouth that was just stopped.
  B. a wedged mouth commits its replies to the transcript instead of the
     forecast, and says once — not once per sentence — why;
  C. a sentence committed that way is not printed a second time if playback
     recovers and says it after all, and the turn does not flip back to the
     forecast half-way through;
  D. pause HOLDS what the forecast was carrying (`held` rows) rather than
     binning it into a count;
  E. a barge-in still discards it, because that one is a real interruption.

Run:  python scripts/test_text_survives.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-textsurvives-")
# Nothing here may reach ~/.vori: the sentinel, the transcript and the task
# store all resolve through VORI_HOME.
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

import numpy as np                                              # noqa: E402

from vori import pause, ui                                      # noqa: E402
from vori.config import CFG                                     # noqa: E402
from vori.mouth import Mouth                                    # noqa: E402
from vori.session import VoiceSession                           # noqa: E402
from vori.watchdog import AudioWatchdog                          # noqa: E402

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.ADDRESSING = False
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.DIAGNOSTICS = False
CFG.SHOW_TIMING = False
CFG.SHOW_COST = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def a_second() -> np.ndarray:
    """One second of audio at the TTS rate — a plausible short sentence."""
    return np.zeros(CFG.TTS_SAMPLE_RATE, dtype=np.float32)


def claude_lines(sess: VoiceSession) -> list[str]:
    return [t for kind, t in sess.ui.lines if kind == ui.KIND_CLAUDE]


def marks(sess: VoiceSession) -> list[str]:
    return [t for kind, t in sess.ui.lines if kind == ui.KIND_MARK]


def held_rows(sess: VoiceSession) -> list[str]:
    return [e["text"] for e in sess.ui.machine.lines
            if e["kind"] == ui.KIND_HELD]


def notices(sess: VoiceSession) -> list[str]:
    return [e["text"] for e in sess.ui.machine.lines
            if e["kind"] == ui.KIND_NOTICE]


def session() -> VoiceSession:
    """A real VoiceSession with a real Mouth that was never started.

    A real Mouth deliberately: the whole point of this file is the predicate
    on the real object. Nothing calls `start()`, so no thread, no stream and
    no Kokoro — which is itself one of the states the predicate must call
    undeliverable, so every test below sets up the mouth it wants.
    """
    pause.clear()
    sess = VoiceSession(no_ears=True)
    sess._log = lambda line: None
    return sess


def delivering(mouth: Mouth) -> None:
    """Put a mouth into the state a healthy speaker-mode session is in."""
    mouth.sink = object()          # an injected sink owns playback
    mouth._hold.clear()
    mouth._closed = False


# --------------------------------------------------------------------------
print("\n\033[1mA. the predicate\033[0m\n")

m = Mouth()
delivering(m)
check("an idle mouth with a sink is delivering", m.is_delivering())
check("...and has no fault to report", m.delivery_fault(), "")

m._hold.set()
check("a held output leg is not delivering",
      m.is_delivering(), False)
check("...and says which symptom it was",
      "held down" in m.delivery_fault())
m._hold.clear()

plain = Mouth()                    # no sink: the plain PortAudio leg
check("a plain leg with no stream open is not delivering",
      plain.is_delivering(), False)
plain._stream_open.set()
check("...and is, once the stream is up", plain.is_delivering())

m.audio_dead = lambda: True
check("a watchdog that gave up means not delivering", m.is_delivering(), False)
m.audio_dead = lambda: (_ for _ in ()).throw(RuntimeError("no watchdog"))
check("...and a hook that raises is not the thing that loses a reply",
      m.is_delivering())
m.audio_dead = lambda: False

# The general symptom: the queue has stopped moving. Nothing here says WHY,
# which is the point — it catches the failure without knowing the mechanism.
m._enqueue_audio(a_second())
check("a sentence queued a moment ago is not a stall", m.is_delivering())
check("...even after a second, which is its own playing time",
      (time.sleep(0.05), m._head_since is not None,
       m.is_delivering())[-1])
m._playing_secs = 1.0
m._head_since = m._head_since - (1.0 + Mouth._STALL_MARGIN_S + 0.5)
check("a head that has outwaited the item in front of it is a stall",
      m.is_delivering(), False)
check("...and says so in seconds", "not moved" in m.delivery_fault())

# A long item in front of it earns a long wait: the budget is the playing
# item's own duration, not a flat number.
m._playing_secs = 30.0
check("...but not while something genuinely long is still playing",
      m.is_delivering())
m._playing_secs = 1.0

m.stop()
check("stop() empties the queue, so there is nothing waiting",
      m.is_delivering())
check("...and clears the waiting clock, so the NEXT sentence is judged fresh",
      m._head_since, None)
m._enqueue_audio(a_second())
check("...which it is", m.is_delivering())
m.stop()

# The watchdog's give-up is now a real part of its surface rather than a
# private field for the mouth to reach into.
w = AudioWatchdog(frames_at=lambda: 0.0, signal_at=lambda: 0.0,
                  restart=lambda: False, report=lambda k, t: None)
check("a fresh watchdog is not dead", w.dead, False)
w._tick(1000.0)                       # stall, restart 1
w._cooldown_until = 0.0
w._tick(2000.0)                       # stall, restart 2
w._cooldown_until = 0.0
w._tick(3000.0)                       # out of restarts
check("...and says so once it gives up", w.dead)

# --------------------------------------------------------------------------
print("\n\033[1mB. a wedged mouth writes to the transcript\033[0m\n")

s = session()
delivering(s.mouth)
s._emit("The build is green.")
check("a delivering mouth still forecasts, exactly as before",
      s.ui.pending, ["The build is green."])
check("...and nothing is in the transcript yet", claude_lines(s), [])

# Now park the output leg, the way `close_output()` did.
s.mouth._hold.set()
s._text_fallback = False              # a fresh turn
s._emit("Checking now. If you can't hear this, I'll put it on screen.")
check("a wedged mouth commits its sentences to the transcript",
      [t.strip() for t in claude_lines(s)],
      ["The build is green.",
       "Checking now.",
       "If you can't hear this, I'll put it on screen."])
check("...including what was already stuck in the forecast, in order",
      s.ui.pending, [])
check("...and it still hands every reply to the mouth, in case it comes back",
      s.mouth._text_q.qsize(), 3)

fallback_marks = [t for t in marks(s) if "speaker not responding" in t]
check("it says why, once", len(fallback_marks), 1)
check("...in words about what to do, not about the mechanism",
      "showing replies instead of speaking them" in fallback_marks[0])
check("...with the real reason on the machine channel",
      any("speech is not being delivered" in e["text"]
          and "held down" in e["text"]
          for e in s.ui.machine.lines if e["kind"] == ui.KIND_DEVICE))

s._emit("And another.")
check("a second reply in the same turn does not repeat the line",
      len([t for t in marks(s) if "speaker not responding" in t]), 1)

# --------------------------------------------------------------------------
print("\n\033[1mC. degrade, never duplicate\033[0m\n")

s = session()
s.mouth._hold.set()
s._emit("One. Two.")
check("both sentences committed", len(claude_lines(s)), 2)

# Playback recovers mid-turn and the mouth announces what it finally said.
delivering(s.mouth)
s.mouth.on_item_start("One.", None)
s.mouth.on_item_start("Two.", [(0.0, 4)])
check("a sentence spoken after it was shown is not printed twice",
      len(claude_lines(s)), 2)
check("...and does not leave a half-lit line in the live region",
      s.ui._speaking_line, None)

# The ledger expires rather than reaching across a session: an identical
# sentence said long afterwards is printed, not swallowed.
s.ui.show_unspoken("An old line.")
s.ui._shown_unspoken[-1] = ("An old line.",
                            s.ui._shown_unspoken[-1][1]
                            - ui.Interface._SHOWN_UNSPOKEN_TTL - 1)
before = len(claude_lines(s))
s.ui.mark_spoken("An old line.")
check("a stale ledger entry does not swallow a later identical sentence",
      len(claude_lines(s)), before + 1)

s._emit("Three.")
check("the turn stays committed-on-generate once it has fallen back",
      [t.strip() for t in claude_lines(s)][-1], "Three.")
check("...so nothing of this turn is left in the forecast", s.ui.pending, [])

# The latch is per turn: `_send_turn` clears it at the top of the next one.
s._text_fallback = False
s._emit("Four.")
check("the next turn asks again, and forecasts when the mouth is back",
      s.ui.pending, ["Four."])

# A sentence never shown unspoken is unaffected — the ordinary path still
# moves it out of the forecast and into the transcript.
s.mouth.on_item_start("Four.", None)
check("...and that one renders when it is actually said",
      [t.strip() for t in claude_lines(s)][-1], "Four.")
check("...leaving the forecast empty", s.ui.pending, [])

# --------------------------------------------------------------------------
print("\n\033[1mD. pause holds the forecast\033[0m\n")

s = session()
delivering(s.mouth)
s._emit("First half of the answer. Second half of the answer.")
check("two sentences are waiting to be said", len(s.ui.pending), 2)

s._set_paused(True, door="test")
check("pause keeps them as held rows",
      held_rows(s),
      ["First half of the answer.", "Second half of the answer."])
check("...and does not bin them into a count",
      any("cancelled" in t for t in notices(s)), False)
check("...leaving the forecast empty", s.ui.pending, [])
check("...and the transcript untouched — held is neither said nor shown",
      claude_lines(s), [])

# --------------------------------------------------------------------------
print("\n\033[1mE. a barge-in still discards\033[0m\n")

s = session()
delivering(s.mouth)
s._emit("You can stop me here. And here.")
check("two sentences are waiting to be said", len(s.ui.pending), 2)

s._on_barge_in()
check("talking over it voids the forecast", s.ui.pending, [])
check("...and says how many were dropped",
      any("cancelled 2 queued sentence" in t for t in notices(s)))
check("...holding nothing: you chose to lose them", held_rows(s), [])
check("...and writing nothing to the transcript", claude_lines(s), [])

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
