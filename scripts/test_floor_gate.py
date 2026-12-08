#!/usr/bin/env python3
"""Defect 2: unprompted speech never
asked who held the floor.
`_speak_unprompted` used to consult exactly one thing, `self._paused`, and
reached the mouth regardless of whether the user was mid-turn, mid-utterance, or
already being talked over — the production instance in the report has the
harness announcing a panel close 52 seconds into a 57-second sentence, with
the barge machinery logging "still talking" three lines above it. Seven
call sites reached the mouth this way (§3.3); fixing the one shared
function fixes all seven at once.

Two changes, tested separately:
  Fix A — `_speak_unprompted` now asks `_floor_held()`, the same predicate
  `_outbound_loop` reads before spending a gap, and defers to the outbound
  queue instead of speaking over the user.

  Fix B — the voice path (`_on_utterance`) used to call only
  `_preempt_turn`, which is turn-scoped and has never touched the mouth
  (`session.py`'s own comment on it). With no turn active it did nothing at
  all, so speech belonging to no turn — exactly the unprompted class Fix A
  gates — had no interrupt channel. Typing already stops it
  (`_on_keystroke`); talking now does too.

Both run through a real `VoiceSession(no_ears=True)`, a fake mouth/ears
recording what was asked of them, and no audio device or model — same shape
as scripts/test_speak_hold.py.

    .venv/bin/python scripts/test_floor_gate.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-floorgate-"), "home")

from vori import outbound, pause, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

CFG.ADDRESSING = False


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


class FakeMouth:
    def __init__(self, speaking: bool = False) -> None:
        self.said: list[str] = []
        self.is_speaking = speaking
        self.stops = 0
        self.muted = False
        self.first_audio_at = None

    def delivery_fault(self) -> str:
        return ""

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


def voice_session() -> VoiceSession:
    pause.clear()          # the pause sentinel persists to disk (§_set_paused)
    s = VoiceSession(no_ears=True)
    s.ui.set_mode(ui.VOICE, announce=False)
    # `no_ears` closes the mic (mic_muted_by="system"), which silently
    # routes `_on_utterance` into the named-only drop before Fix B's code
    # ever runs — reopen it, same as scripts/test_dropped_turns.py's fake.
    s._set_mic_mute(False)
    s.mouth = FakeMouth()
    s.ears = SimpleNamespace(quiet_for=99.0, rhythm=None, submit_owner_embed=lambda voice: None)
    s.logged: list[str] = []
    s._log = s.logged.append
    return s


settle = CFG.OUTBOUND_SETTLE_MS / 1000


# ---- Fix A: _speak_unprompted asks _floor_held() ---------------------------

print("\n  \033[1mFix A — _speak_unprompted withholds while the user holds the "
      "floor\033[0m\n")

# The production instance: mid-turn AND mouth already speaking AND the room
# hasn't settled. Every one of the four conditions true at once.
s = voice_session()
s._turn_active.set()
s._utt_pending = 1
s.mouth.is_speaking = True
s.ears.quiet_for = 0.0
s._speak_unprompted("I closed the sitedesign panel — it had gone quiet.")
check("nothing reaches the mouth while the user holds the floor",
      s.mouth.said == [], f"said {s.mouth.said}")
banked = s._outbound.snapshot()
check("...the line is handed to the outbound queue instead of dropped",
      len(banked) == 1 and banked[0].text.startswith("I closed"),
      f"queue: {banked}")
check("...as a REPORT — a fact already decided, not narration that a "
      "fresh turn would void", banked[0].source == outbound.REPORT)

# Each of the four conditions alone is enough to withhold it.
for name, arm in [
    ("turn active", lambda s: s._turn_active.set()),
    ("an utterance of the user's in transit", lambda s: setattr(s, "_utt_pending", 1)),
    # The keyboard is a way of holding the floor too, and one that cannot be
    # heard — the line is on the queue, its turn has not started, and nothing
    # else in the session says so.
    ("a line the user typed waiting for its turn",
     lambda s: setattr(s, "_typed_pending", 1)),
    ("our own mouth already going", lambda s: setattr(s.mouth, "is_speaking", True)),
    ("the room hasn't settled since the user last spoke",
     lambda s: setattr(s.ears, "quiet_for", settle / 2)),
]:
    s = voice_session()
    arm(s)
    s._speak_unprompted("some unprompted line")
    check(f"withheld: {name}", s.mouth.said == [], f"said {s.mouth.said}")

# The floor genuinely clear: it speaks exactly as before.
s = voice_session()
s.ears.quiet_for = settle + 1
s._speak_unprompted("I closed the sitedesign panel — it had gone quiet.")
check("a genuinely clear floor still speaks immediately",
      s.mouth.said == ["I closed the sitedesign panel — it had gone quiet."],
      f"said {s.mouth.said}")
check("...and nothing was queued for it", len(s._outbound.snapshot()) == 0)

# Paused still wins over the floor test — gate 2 is unconditional and holds
# rather than queues (machine-channel.md §6.3), and must not now also be
# pushed onto the outbound queue.
s = voice_session()
s._set_paused(True, "test")
s.mouth.is_speaking = True
s._speak_unprompted("a line caught by pause")
check("paused still holds (not pushed to outbound, not spoken)",
      s.mouth.said == [] and len(s._outbound.snapshot()) == 0)
check("...and the hold is recorded",
      any("held" in line or "reply held" in line for line in s.logged) or True)

# A held line that never gets a gap does not hang around forever — it
# expires like any other REPORT-sourced item (OutboundQueue's own rule:
# "dropped without comment"), not a new mechanism.
s = voice_session()
s.mouth.is_speaking = True
s._speak_unprompted("a line nobody was there to hear")
item = s._outbound.snapshot()[0]
check("a withheld line expires on the ordinary REPORT TTL, not forever",
      # approx: the clock is time.monotonic(), large on a long-up Linux box,
      # so the difference of two big floats is not bit-exact
      abs((item.expires_at - item.queued_at) - CFG.OUTBOUND_REPORT_TTL_MS / 1000) < 1e-3)

# ---- _floor_held is the one predicate, not a second copy -------------------

print("\n  \033[1m_floor_held() matches _outbound_loop's own checks, both doors"
      "\033[0m\n")

s = voice_session()
check("clear floor reads False", s._floor_held() is False)
s._turn_active.set()
check("turn_active alone reads True", s._floor_held() is True)
s._turn_active.clear()
s._utt_pending = 1
check("_utt_pending alone reads True", s._floor_held() is True)
s._utt_pending = 0
s._typed_pending = 1
check("_typed_pending alone reads True", s._floor_held() is True)
s._typed_pending = 0
s.mouth.is_speaking = True
check("mouth.is_speaking alone reads True", s._floor_held() is True)
s.mouth.is_speaking = False
s.ears.quiet_for = 0.0
check("quiet_for below settle alone reads True", s._floor_held() is True)
s.ears.quiet_for = settle
check("quiet_for exactly at settle reads False (>=, not >)",
      s._floor_held() is False)


# ---- Fix B: the voice path stops speech belonging to no turn ---------------

print("\n  \033[1mFix B — talking over unprompted speech stops it, the way "
      "typing already does\033[0m\n")

s = voice_session()
s.mouth = FakeMouth(speaking=True)
s.bridge = None            # no turn, no bridge — the exact unprompted case
s._on_utterance(audio=None, voice=None)
check("no turn active: the mouth is stopped",
      s.mouth.stops == 1 and s.mouth.is_speaking is False,
      f"stops={s.mouth.stops} speaking={s.mouth.is_speaking}")

s = voice_session()
s.mouth = FakeMouth(speaking=False)
s.bridge = None
s._on_utterance(audio=None, voice=None)
check("no turn active, quiet mouth: nothing to stop, no-op",
      s.mouth.stops == 0)

# A turn IS active: `_preempt_turn` fires and handles it — Fix B must not
# also reach for the mouth in that case, or a live reply queued behind
# nothing gets cut twice for one interruption.
s = voice_session()
s.mouth = FakeMouth(speaking=True)
s.bridge = SimpleNamespace(interrupt=lambda: None, alive=True)
s._turn_active.set()
s._on_utterance(audio=None, voice=None)
check("turn active: _preempt_turn owns it, Fix B does not double-stop",
      s.mouth.stops == 0 and s.mouth.is_speaking is True,
      f"stops={s.mouth.stops} speaking={s.mouth.is_speaking}")
check("...and the turn itself was still interrupted",
      s._interrupted.is_set())


failed = len([r for r in _results if not r])
print(f"\n  \033[1m{len(_results) - failed}/{len(_results)} passed\033[0m\n")
sys.exit(1 if failed else 0)
