#!/usr/bin/env python3
"""A line the user typed starts a turn, whatever the background is doing.
The defect: `_send_turn` takes the
session's turn lock, and so does the in-place context compaction — which holds
it for up to `CTX_COMPACT_TIMEOUT` and polls exactly one predicate to decide
whether to let go, `swap_yield()`. That predicate read `_utterance_in_flight`,
which is CAPTURED MICROPHONE AUDIO and nothing else. A typed line was invisible
to it. So typing at the Mac blocked until the user gave up and spoke, and the words
then arrived as context on the spoken turn rather than as a turn of their own.
The result was a long silence.
The same lock is the second half of the panel-close fault: the
last-resort `mouth.stop()` that cuts a reply the user is talking over lived INSIDE
`with self._busy:`, so any holder of the lock suppressed it too.

Five things, in the order they can hurt:
  1. THE SEAM. `swap_yield()` and `swap_gap()` must read the keyboard as well
     as the microphone. Asserted on the real `VoiceSession` methods.
  2. THE STALL. A real `CompactController` holding the real lock, a real typed
     line underneath it — measured in seconds.
  3. NO TWO TURNS AT ONCE. Giving the floor back must not mean sharing it: the
     typed turn's payload may not reach the bridge until the compaction has
     released the lock, and the compaction must abandon rather than double up.
  4. THE CUT IS NOT THE LOCK'S BUSINESS. Silencing a reply the user is talking over
     needs the mouth and nothing else, so it must land while somebody else
     holds the turn lock.
  5. THE THIRD HOLDER. The keep-warm ping holds the same lock for a one-word
     reply and used to have no yield at all. Same defect, smaller ceiling.

Opens no audio device and spawns no `claude`: `VoiceSession(no_ears=True)` with
the mouth and the bridge replaced by objects that record what was asked of
them, the same shape `scripts/test_speak_hold.py` uses.

    python scripts/test_typed_turn.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()` —
# scratch it before any vori import can resolve a path off it.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-typedturn-"), "home")
# And keep the real context log out of the way, as test_compaction.py does.
os.environ.setdefault("VORI_CTX_LOG", "0")

from types import SimpleNamespace  # noqa: E402

from vori import clock, compaction, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.prompts import KEEPWARM_PING  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

# The two things this session sends that are not a turn of the user's. Both hold the
# turn lock while they wait for an answer, and both are made to hang here so
# the only way out of them is giving the floor up.
MACHINE = (compaction.COMPACT, KEEPWARM_PING)

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
BOLD, OFF = "\033[1m", "\033[0m"
_results: list[bool] = []

CFG.ADDRESSING = False
# The red run must not take four minutes to be red. Every assertion below is
# about the SHAPE of the wait, not its configured ceiling.
CFG.CTX_COMPACT_TIMEOUT = 3.0
# How long a typed line may take to reach the bridge. Generous: the green path
# costs one 0.15 s poll plus the interrupt drain. The broken path costs the
# whole compaction timeout above.
PROMPT_S = 1.0


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def took_s(s, typed_at: float, arrived: bool) -> str:
    """How long the user waited, or that they were still waiting when we gave up."""
    if not arrived:
        return "never — still waiting when the test gave up"
    return f"{s.bridge.turn_sent_at - typed_at:.2f}s"


def waitfor(pred, timeout: float = 5.0) -> bool:
    end = clock.now() + timeout
    while clock.now() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class FakeMouth:
    """Records what was said and whether it was cut, nothing else."""

    def __init__(self, speaking: bool = False) -> None:
        self.said: list[str] = []
        self.is_speaking = speaking
        self.stops = 0
        self.muted = False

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


class Stop(Exception):
    """Raised by the fake bridge to end `_send_turn` at the send.

    Everything asserted here happens at or before the payload leaving, so
    stopping there keeps the test off the model and the whole post-turn path.
    `_typed_worker` catches it as an ordinary turn failure, which is what we
    want: the worker must survive it and release its count either way.
    """


class ForkedBridge:
    """One process, two kinds of traffic.

    The machine's own sends — `/compact`, the keep-warm ping — hang until
    interrupted; that is how the yield path is reached at all. Anything else is
    a real turn's payload: its arrival time is recorded and `_send_turn` is
    stopped there.
    """

    def __init__(self) -> None:
        self.alive = True
        self.sent: list[str] = []
        self.turn_sent_at: float | None = None
        self.interrupts = 0
        self.stopped = False
        self._ready = threading.Event()

    def send(self, text: str):
        self.sent.append(text)
        if text in MACHINE:
            return SimpleNamespace(seq=len(self.sent))
        self.turn_sent_at = clock.now()
        raise Stop()

    def wait_for_turn(self, timeout: float = 600.0, turn=None):
        # The timeout is honoured in full rather than capped, because the
        # length of this wait IS the defect: a holder that asks for sixty
        # seconds in one blocking call and a holder that asks for it in four
        # hundred short ones are the same to a capped stub and nothing alike
        # to the person waiting underneath.
        if not self._ready.wait(timeout=timeout):
            return None
        return SimpleNamespace(compacted=True, compact_error="",
                               was_interrupted=False, superseded=False,
                               is_error=False, context_tokens=0)

    def interrupt(self) -> None:
        self.interrupts += 1
        self._ready.set()           # the CLI answers an interrupt immediately

    def stderr_tail(self):
        return []

    def stop(self) -> None:
        self.stopped = True
        self.alive = False


def session() -> VoiceSession:
    """A real session with no microphone, no speaker and no subprocess."""
    s = VoiceSession(no_ears=True)
    s.ui.set_mode(ui.VOICE, announce=False)
    s.logged: list[str] = []
    s._log = s.logged.append
    s.mouth = FakeMouth()
    s.bridge = ForkedBridge()
    return s


# ---- 1. the seam -----------------------------------------------------------

print(f"\n  {BOLD}1. the floor questions read the keyboard, not only the "
      f"microphone{OFF}\n")

s = session()
check("a quiet session yields to nobody", s.swap_yield() is False)
ok, why = s.swap_gap()
check("...and a quiet session is a gap", ok, f"refused: {why!r}")

# The line is on the queue and its turn has not started. This is the entire
# window the compaction could not see. Asked through the two contract methods
# and not through the counter behind them: the counter is an implementation
# choice, "does anybody need the floor" is the contract, and the contract is
# what the compaction and the swap both read.
s._on_typed_line("did you get it ?")
check("a compaction holding the lock must give it up",
      s.swap_yield() is True,
      "swap_yield() said nobody needs the floor while a typed line waited")
ok, why = s.swap_gap()
check("...and a new one must not start on top of it",
      ok is False and "typed" in why,
      f"swap_gap() said {(ok, why)!r}")

# Drained by the worker, turn and all, and the floor comes back with it — a
# claim that is never released would stop the compaction ever running again.
threading.Thread(target=s._typed_worker, daemon=True).start()
check("...and the line really was sent as a turn of its own",
      waitfor(lambda: s.bridge.turn_sent_at is not None, 5.0),
      f"bridge saw {s.bridge.sent!r}")
check("the floor is given back when the turn is over",
      waitfor(lambda: s.swap_yield() is False, 5.0),
      "swap_yield() stayed true after the typed turn finished")
check("...and a compaction may start again",
      waitfor(lambda: s.swap_gap()[0] is True, 5.0),
      f"swap_gap() still refusing: {s.swap_gap()[1]!r}")
s._shutdown.set()


# ---- 2. the stall ----------------------------------------------------------

print(f"\n  {BOLD}2. the user types under a live compaction, and the turn starts"
      f"{OFF}\n")

s = session()
comp = compaction.CompactController(s)
started = threading.Event()
threading.Thread(target=lambda: (started.set(), comp._run("by hand")),
                 daemon=True).start()

check("the compaction took the turn lock",
      waitfor(lambda: s._busy.locked() and s.bridge.sent == [compaction.COMPACT],
              5.0),
      f"lock={s._busy.locked()} sent={s.bridge.sent!r}")

typed_at = clock.now()
s._on_typed_line("lets check, if it work")
threading.Thread(target=s._typed_worker, daemon=True).start()

arrived = waitfor(lambda: s.bridge.turn_sent_at is not None,
                  CFG.CTX_COMPACT_TIMEOUT + 3.0)
took = took_s(s, typed_at, arrived)
check(f"the typed line reached the model in {took}",
      arrived and s.bridge.turn_sent_at - typed_at < PROMPT_S,
      f"took {took} — the user waits this long with nothing on screen "
      f"but the words the user typed")


# ---- 3. one turn at a time -------------------------------------------------

print(f"\n  {BOLD}3. the floor is handed over, never shared{OFF}\n")

check("the compaction abandoned rather than finishing",
      comp._abandoned == 1 and comp.state == compaction.IDLE,
      f"abandoned={comp._abandoned} state={comp.state!r}")
check("...having interrupted the CLI exactly once",
      s.bridge.interrupts == 1, f"interrupts={s.bridge.interrupts}")
check("...and left nothing recorded as reset",
      s.meter.swaps == 0, f"meter.swaps={s.meter.swaps}")
# The proof that the two never overlapped: `_send_turn` reaches `bridge.send`
# only inside the lock, and the compaction releases it in its `finally`. If
# both had run, `sent` would hold the payload before the interrupt.
check("the compaction's word went first, the turn's second",
      len(s.bridge.sent) == 2 and s.bridge.sent[0] == compaction.COMPACT
      and "lets check, if it work" in s.bridge.sent[1],
      f"sent={s.bridge.sent!r}")
check("...and the lock is free again",
      waitfor(lambda: not s._busy.locked(), 5.0),
      "the turn lock was still held after the dust settled")
s._shutdown.set()


# ---- 4. the cut is not the lock's business ---------------------------------

print(f"\n  {BOLD}4. a reply the user is talking over stops now, not when the lock "
      f"frees{OFF}\n")
print(f"        \033[2mthe same lock, "
      f"the other symptom\033[0m\n")

s = session()
s.mouth = FakeMouth(speaking=True)
# Somebody else has the lock: a compaction, a handover, a keep-warm ping. From
# `_send_turn`'s point of view they are the same event.
s._busy.acquire()
done = threading.Event()


def _turn() -> None:
    try:
        s._send_turn("stop, I'm talking")
    except Stop:
        pass
    finally:
        done.set()


threading.Thread(target=_turn, daemon=True).start()
cut = waitfor(lambda: s.mouth.stops == 1, 1.0)
check("the reply was cut while the turn lock was held by somebody else",
      cut and s._busy.locked(),
      f"stops={s.mouth.stops} lock_held={s._busy.locked()}")
check("...and the transcript says so at the moment it happened",
      any("queueing behind it" in line for line in s.logged),
      f"logged={s.logged!r}")
check("the turn itself is still waiting its proper turn",
      s.bridge.turn_sent_at is None,
      "the payload went to the model while another holder had the lock")
s._busy.release()
check("...and it lands once the lock is free", done.wait(5.0))
s._shutdown.set()


# ---- 5. the third holder ---------------------------------------------------

print(f"\n  {BOLD}5. the keep-warm ping lets go too{OFF}\n")
print(f"        \033[2mthe same lock, held for a one-word reply, and until "
      f"now with no way to give it up\033[0m\n")

# Shortened for the same reason as the compaction's timeout: this asserts the
# shape of the wait, not its ceiling. On a session that never learned to yield,
# the ping holds the lock for all of it.
CFG.KEEPWARM_WAIT_S = 3.0
CFG.KEEPWARM = True
CFG.KEEPWARM_S = 0

s = session()
s._last_turn_at = clock.now()
threading.Thread(target=s._keepwarm_loop, daemon=True).start()
check("the ping went out and took the turn lock",
      waitfor(lambda: s.bridge.sent == [KEEPWARM_PING] and s._busy.locked(),
              12.0),
      f"sent={len(s.bridge.sent)} lock={s._busy.locked()}")

typed_at = clock.now()
s._on_typed_line("are you there")
threading.Thread(target=s._typed_worker, daemon=True).start()
arrived = waitfor(lambda: s.bridge.turn_sent_at is not None,
                  CFG.KEEPWARM_WAIT_S + 3.0)
took = took_s(s, typed_at, arrived)
check(f"a typed line under a live ping reached the model in {took}",
      arrived and s.bridge.turn_sent_at - typed_at < PROMPT_S,
      f"took {took} — the ping held the floor for its whole ceiling")
check("...and the ping was interrupted rather than waited out",
      s.bridge.interrupts == 1, f"interrupts={s.bridge.interrupts}")
s._shutdown.set()


bad = _results.count(False)
print(f"\n  {len(_results) - bad}/{len(_results)} passed\n")
sys.exit(1 if bad else 0)
