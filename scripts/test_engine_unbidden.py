#!/usr/bin/env python3
"""Defect 3: the engine speaking with
no turn of ours open went straight to the mouth.
The production instance. The model launched pytest as a
*background* Bash inside turn 16; turn 16 ended; 29 seconds later the Claude
CLI re-invoked itself on its own background-task notification, read the task
output file and streamed a text block down the same stdout the bridge has been
reading all session. `CLIBridge._handle` forwards every `content_block_delta`
to `on_text` with no check that a turn is open, and `_on_model_text` -> `_emit`
-> `mouth.say` had no floor check either — so "Both green, thirteen out of
thirteen" landed on top of a sentence the user was 33 seconds into.

`_floor_held()` is the one predicate that knows who has the floor, and it has
exactly two callers — `_outbound_loop` and `_speak_unprompted`. Neither is on
this road. The gate did not fail; it was never asked.

The fix: text arriving while `_turn_active` is clear is buffered rather than
emitted, and released at the end of its block onto the outbound queue as a
REPORT with no expiry — the same road `_speak_unprompted` already takes when
it finds the floor held. Held, never dropped: losing the news that a task
finished would be a different bug.

Three properties, tested separately:

  1. An unbidden block never reaches the mouth directly, whether the floor is
     held or clear. One road, not a second copy of "is there a gap".
  2. An ordinary turn is completely untouched — same tokens, same sentence
     splitting, straight to the mouth.
  3. The news survives: the queued item comes back out through
     `_deliver_outbound` -> `_speak_unprompted` and is spoken once the floor
     is free, and it neither expires nor collapses away in the meantime.

Same shape as scripts/test_floor_gate.py: a real `VoiceSession(no_ears=True)`,
a fake mouth/ears recording what was asked of them, no audio device, no model.

    .venv/bin/python scripts/test_engine_unbidden.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-unbidden-"), "home")

from vori import outbound, pause, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

CFG.ADDRESSING = False
# `_hold_for_open_utterance` is a sleep, not a gate: against the unfixed code
# it waits this long over the user's open sentence and then speaks anyway. Shortened
# so the red run costs a fifth of a second per case instead of 25 seconds.
CFG.HOLD_FOR_OPEN_UTTERANCE_MAX_MS = 200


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
        self.beds_stopped = 0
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
        self.beds_stopped += 1

    def start_bed(self) -> None:
        pass

    def drop_salvage(self) -> None:
        pass

    def has_salvage(self) -> bool:
        return False

    @property
    def bed_running(self) -> bool:
        return False


def voice_session(*, capturing: bool = True, quiet_for: float = 0.0,
                  speaking: bool = False) -> VoiceSession:
    """A session with the user mid-sentence by default — the incident's own state.
    `capturing` True and `quiet_for` 0.0 is an open microphone capture, which
    is `_floor_held()`'s strongest reading: the floor is the user's.
    """
    pause.clear()          # the pause sentinel persists to disk (§_set_paused)
    s = VoiceSession(no_ears=True)
    s.ui.set_mode(ui.VOICE, announce=False)
    s._set_mic_mute(False)
    s.mouth = FakeMouth(speaking=speaking)
    s.ears = SimpleNamespace(quiet_for=quiet_for, rhythm=None,
                             capturing=capturing, submit_owner_embed=lambda voice: None)
    s.logged: list[str] = []
    s._log = s.logged.append
    return s


# The block the CLI actually streamed, shortened.
NEWS = ("Both green — thirteen out of thirteen on the new VAD backend. "
        "The old one is still passing too.")
SENTENCES = ["Both green — thirteen out of thirteen on the new VAD backend.",
             "The old one is still passing too."]


def stream(s: VoiceSession, text: str) -> None:
    """Drive the bridge's own callbacks, token by token, block end included."""
    for i in range(0, len(text), 7):
        s._on_model_text(text[i:i + 7])
    s._on_block_end()


settle = CFG.OUTBOUND_SETTLE_MS / 1000


# ---- 1. no turn of ours open: the mouth is not the road --------------------

print("\n  \033[1mA self-woken turn never reaches the mouth directly\033[0m\n")

# The production case exactly: no turn active, the user's capture open, and (escape 1
# of `_hold_for_open_utterance`) our previous reply still draining, which is
# what let the block splice into the middle of it.
s = voice_session(speaking=True)
stream(s, NEWS)
check("nothing is spliced into the reply the user is already hearing",
      s.mouth.said == [], f"said {s.mouth.said}")
queued = s._outbound.snapshot()
check("...the news is on the outbound queue instead of dropped",
      len(queued) == 1 and "thirteen out of thirteen" in queued[0].text,
      f"queue: {[i.text for i in queued]}")
check("...whole, as one item — not one per sentence",
      len(queued) == 1 and queued[0].text == NEWS.strip(),
      f"queued: {queued[0].text if queued else None!r}")
check("...as a REPORT, the standing `_speak_unprompted` already defers with",
      bool(queued) and queued[0].source == outbound.REPORT)
check("...that cannot expire — a finish told late beats never told",
      bool(queued) and queued[0].expires_at == float("inf"),
      f"expires_at {queued[0].expires_at if queued else None}")
check("...and it leaves a durable trace, which today it does not",
      any("unbidden" in line or "no turn" in line for line in s.logged),
      f"logged: {s.logged}")

# The quiet mouth, the user's sentence open. Unfixed, `_hold_for_open_utterance`
# waits HOLD_FOR_OPEN_UTTERANCE_MAX_MS and then talks over the user regardless.
s = voice_session(speaking=False)
stream(s, NEWS)
check("nor over an open utterance once the hold times out",
      s.mouth.said == [], f"said {s.mouth.said}")
check("...still queued", len(s._outbound.snapshot()) == 1)

# Floor genuinely clear. It STILL goes by the queue: the floor can change
# between the check and the sentence, and `_outbound_loop` re-asks at the
# moment of delivery. One definition of the gap, used everywhere.
s = voice_session(capturing=False, quiet_for=settle + 1)
stream(s, NEWS)
check("a clear floor takes the same road, not a private shortcut",
      s.mouth.said == [] and len(s._outbound.snapshot()) == 1,
      f"said {s.mouth.said}")

# A block with no terminating full stop still gets out at content_block_stop —
# the same guarantee `_speech_buf` has inside a turn.
s = voice_session()
stream(s, "no full stop on this one")
check("an unterminated block is released at block end, not stranded",
      [i.text for i in s._outbound.snapshot()] == ["no full stop on this one"],
      f"queue: {[i.text for i in s._outbound.snapshot()]}")

# Two separate self-wakes are two separate facts. `OutboundQueue.user_turn`
# collapses TASK/REPORT items *per tag*, so sharing one tag between them would
# quietly lose the first — which is why these carry none.
s = voice_session()
stream(s, "First task finished.")
stream(s, "Second task finished.")
check("two self-wakes queue as two items", len(s._outbound.snapshot()) == 2,
      f"queue: {[i.text for i in s._outbound.snapshot()]}")
s._outbound.user_turn()
check("...and both survive the user's next turn's collapse",
      len(s._outbound.snapshot()) == 2,
      f"queue: {[i.text for i in s._outbound.snapshot()]}")

# The keep-warm ping's "ok" is not news. It was never spoken and must not now
# become a queued announcement.
s = voice_session()
s._warming = True
stream(s, "ok")
check("a keep-warm ping is still neither spoken nor queued",
      s.mouth.said == [] and s._outbound.snapshot() == [])


# ---- 2. an ordinary turn is untouched --------------------------------------

print("\n  \033[1mInside a turn, the reply path is exactly as it was\033[0m\n")

s = voice_session(capturing=False, quiet_for=settle + 1)
s._turn_active.set()
stream(s, NEWS)
# The reply's first sentence leads with its opening clause on its own
# (`speech_filter.opening_clause`) — the rest of the path is unchanged.
check("a turn's reply reaches the mouth, sentence by sentence, opening "
      "clause first",
      s.mouth.said == ["Both green —",
                       "thirteen out of thirteen on the new VAD backend.",
                       *SENTENCES[1:]], f"said {s.mouth.said}")
check("...and nothing of it was diverted to the queue",
      s._outbound.snapshot() == [],
      f"queue: {[i.text for i in s._outbound.snapshot()]}")

# The bed is the thinking tick, and it belongs to the turn. Killing it on the
# first token is `_on_model_text`'s job whether or not the text is ours to
# speak — the diversion happens below that line, not above it.
s = voice_session()
stream(s, NEWS)
check("the thinking bed is still stopped by an unbidden block",
      s.mouth.beds_stopped >= 1, f"stopped {s.mouth.beds_stopped}")

# ttft belongs to a turn. An unbidden block between turns must not backdate
# the next turn's first-token clock.
s = voice_session()
stream(s, NEWS)
check("an unbidden block does not set the turn's first-token clock",
      s._first_text_at is None, f"_first_text_at {s._first_text_at}")


# ---- 3. the news is delivered, not lost ------------------------------------

print("\n  \033[1mThe queued block is spoken once the floor is free\033[0m\n")

s = voice_session()
stream(s, NEWS)
item = s._outbound.take()
# The floor has cleared — the user stopped talking, we stopped talking.
s.ears.capturing = False
s.ears.quiet_for = settle + 1
if item is not None:
    s._deliver_outbound(item)
check("_deliver_outbound -> _speak_unprompted says it, in the model's words",
      s.mouth.said == [NEWS.strip()], f"said {s.mouth.said}")
check("...and it is written to the transcript as unprompted speech",
      any("unprompted" in line for line in s.logged), f"logged: {s.logged}")

# And if the floor is STILL the user's at delivery time, `_speak_unprompted`'s own
# gate pushes it back rather than speaking — the reuse this fix is built on.
s = voice_session()
stream(s, NEWS)
item = s._outbound.take()
s.mouth.is_speaking = True
if item is not None:
    s._deliver_outbound(item)
check("a floor still held at delivery re-queues rather than speaks",
      item is not None and s.mouth.said == []
      and len(s._outbound.snapshot()) == 1,
      f"said {s.mouth.said}, took {item}")


# ---- 4. owed replies --------------------

print("\n  \033[1mA reply the user is waiting for is not unbidden news\033[0m\n")

import threading  # noqa: E402
import time  # noqa: E402

from vori import clock, policy, tasklog  # noqa: E402


def run_loop(s: VoiceSession, seconds: float = 1.3) -> None:
    """Let the real `_outbound_loop` tick a few times, then stop it."""
    s._last_audio_at = clock.now() - 60
    th = threading.Thread(target=s._outbound_loop, daemon=True)
    th.start()
    time.sleep(seconds)
    s._shutdown.set()
    th.join(timeout=3)


def quiet_session(quiet_for: float = 30.0) -> VoiceSession:
    s = voice_session(capturing=False, quiet_for=quiet_for)
    s._turn_active.clear()
    return s


def user_request(s: VoiceSession, text: str = "check the Ginu metrics") -> None:
    """The bookkeeping `_send_turn` does for a from_user turn, without a model."""
    s._note_user_turn(text)
    s._pacing.user_spoke()


def notified(s: VoiceSession) -> None:
    s._on_main_task_event({"subtype": "task_notification",
                           "status": "completed"})


# 1. a stand-down does not swallow the answer to a request made after it
s = quiet_session()
s._pacing.stand_down()
user_request(s)
notified(s)
check("[pre] stand-down was ended by the request, not by owed-ness",
      not s._pacing.muted, f"muted={s._pacing.muted}")
s._pacing.stand_down()      # ...and force it back on: the owed door alone
stream(s, "The relay logs show two drops.")
check("[1] the answer is queued as an owed URGENT reply",
      [(i.owed, i.priority) for i in s._outbound.snapshot()]
      == [(True, policy.URGENT)],
      f"{[(i.owed, i.priority) for i in s._outbound.snapshot()]}")
run_loop(s)
check("[1] a muted stand-down still lets the owed reply play",
      s.mouth.said == ["The relay logs show two drops."],
      f"said {s.mouth.said}, muted={s._pacing.muted}")

# 1b. the same self-wake with no owed reply open stays muted (no regression
# into "everything speaks through a stand-down")
s = quiet_session()
s._pacing.stand_down()
stream(s, "A job nobody asked about finished.")
run_loop(s)
check("[1b] an unrelated self-wake still waits out a stand-down",
      s.mouth.said == [] and len(s._outbound.snapshot()) == 1,
      f"said {s.mouth.said}")

# 2. first idle moment: quiet above settle but below the pacing gap
s = quiet_session(quiet_for=settle + 1)
user_request(s)
notified(s)
stream(s, "Done: the matrix is green.")
s._last_audio_at = clock.now() - 3
th = threading.Thread(target=s._outbound_loop, daemon=True)
th.start()
time.sleep(1.3)
s._shutdown.set()
th.join(timeout=3)
check("[2] an owed reply plays at 3 s of quiet, not the full gap",
      s.mouth.said == ["Done: the matrix is green."]
      and 3 < s._pacing.gap,
      f"said {s.mouth.said}, gap {s._pacing.gap}")

s = quiet_session(quiet_for=settle + 1)
stream(s, "Something unrelated finished.")
s._last_audio_at = clock.now() - 3
th = threading.Thread(target=s._outbound_loop, daemon=True)
th.start()
time.sleep(1.3)
s._shutdown.set()
th.join(timeout=3)
check("[2b] ...whereas an unrelated REPORT still waits the gap",
      s.mouth.said == [], f"said {s.mouth.said}")

# 2c. never over the user
s = voice_session(capturing=True, quiet_for=0.0)
s._turn_active.clear()
user_request(s)
notified(s)
stream(s, "Done.")
run_loop(s)
check("[2c] an owed reply never talks over the user's open utterance",
      s.mouth.said == [], f"said {s.mouth.said}")

# 3. self-wakes are never evicted, tasklog row or not
rows: list[dict] = []
_orig_write = tasklog.write
tasklog.write = rows.append
try:
    s = quiet_session()
    for n in range(CFG.OUTBOUND_MAX_ITEMS + 1):
        stream(s, f"Unrelated finish number {n}.")
finally:
    tasklog.write = _orig_write
texts = [i.text for i in s._outbound.snapshot()]
check("[3] seven unrelated self-wakes all stay queued",
      len(texts) == CFG.OUTBOUND_MAX_ITEMS + 1
      and "Unrelated finish number 0." in texts, f"queue {texts}")
check("[3] ...and no outbound_evicted row was written for them",
      not [r for r in rows if r.get("kind") == "outbound_evicted"], f"{rows}")

# 4. a chain keeps only its newest
s = quiet_session()
user_request(s)
notified(s)
stream(s, "I'm checking now whose accounts are involved.")
stream(s, "It is two accounts, both ours.")
snap = s._outbound.snapshot()
check("[4] two self-wakes answering one request leave one item, the newest",
      [i.text for i in snap] == ["It is two accounts, both ours."],
      f"queue {[i.text for i in snap]}")
user_request(s, "and the CloudWatch side?")
notified(s)
stream(s, "CloudWatch is flat.")
check("[4] a later request starts its own chain; the earlier answer stays",
      len(s._outbound.snapshot()) == 2,
      f"queue {[i.text for i in s._outbound.snapshot()]}")

# 5. delivering owed replies does not trip `ignored`
s = quiet_session()
for n in range(2):
    user_request(s) if n == 0 else None
    notified(s)
    stream(s, f"Owed answer {n}.")
    s._last_audio_at = clock.now() - 60
    if s._outbound.peek_owed() is not None:
        s._deliver_owed_reply()
check("[5] two owed replies with no speech between are both spoken",
      len(s.mouth.said) == 2, f"said {s.mouth.said}")
check("[5] ...and the pacing is not muted by them",
      not s._pacing.muted and s._pacing._unanswered == 0,
      f"muted={s._pacing.muted} unanswered={s._pacing._unanswered}")

# 5b. the ordinary (unmuted) road does not charge an owed reply either
s = quiet_session()
user_request(s)
notified(s)
stream(s, "Owed on the open road.")
run_loop(s)
check("[5b] an owed reply on the open road is spoken and not charged",
      s.mouth.said == ["Owed on the open road."]
      and s._pacing._unanswered == 0,
      f"said {s.mouth.said} unanswered={s._pacing._unanswered}")

# 6. a fresh request ends a stand-down; the brush-off itself does not
s = quiet_session()
user_request(s, "leave me alone for a while")
s._pacing.stand_down()       # the end of the brush-off turn
check("[6] the brush-off turn does not undo its own stand-down",
      s._pacing.muted)
user_request(s, "no thanks")
check("[6] ...nor does a bare dismissal after it", s._pacing.muted)
user_request(s, "what's the status of the metrics job?")
check("[6] a fresh request ends the stand-down",
      not s._pacing.muted)

# 6b. the real `_send_turn` does the bookkeeping, not just the helper
s = quiet_session()
s._brain_error = None
s.bridge = SimpleNamespace(
    alive=True, platform="", send=lambda payload: 1,
    wait_for_turn=lambda turn=None: SimpleNamespace(
        ok=True, text="", error=None, aborted=False, cost=0, usage={}),
    stderr_tail=lambda: [])
s._pacing.stand_down()
try:
    s._send_turn("what's the status of the metrics job?", from_user=True)
except Exception as e:      # noqa: BLE001 — only the bookkeeping is under test
    print(f"        (turn tail raised {type(e).__name__}: {e})")
check("[6b] _send_turn counts the user's turn and ends the stand-down for a request",
      s._user_turn_n == 1 and s._request_open and not s._pacing.muted,
      f"n={s._user_turn_n} open={s._request_open} muted={s._pacing.muted}")
s = quiet_session()
s.bridge = SimpleNamespace(
    alive=True, platform="", send=lambda payload: 1,
    wait_for_turn=lambda turn=None: SimpleNamespace(
        ok=True, text="", error=None, aborted=False, cost=0, usage={}),
    stderr_tail=lambda: [])
try:
    s._send_turn("a nudge from the harness", from_user=False)
except Exception:      # noqa: BLE001
    pass
check("[6b] a system turn is not one of the user's",
      s._user_turn_n == 0, f"n={s._user_turn_n}")

# 7. a request the user has moved on from is no longer owed
s = quiet_session()
user_request(s)
notified(s)
s._user_turn_n += 1     # the user moved on, whatever it was
stream(s, "Late news.")
snap = s._outbound.snapshot()
check("[7] once the user moves on, a self-wake is ordinary news again",
      len(snap) == 1 and not snap[0].owed and snap[0].priority < policy.URGENT,
      f"{[(i.owed, i.priority) for i in snap]}")


failed = len([r for r in _results if not r])
print(f"\n  \033[1m{len(_results) - failed}/{len(_results)} passed\033[0m\n")
sys.exit(1 if failed else 0)
