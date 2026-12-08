#!/usr/bin/env python3
"""The main voice turn waits on ITS turn, and a replaced turn is not a finish.

Two halves, and the second is the one that matters.

**The handle.** `CLIBridge.send` returns the `Turn` it opened so a waiter can
name it; `wait_for_turn(turn=...)` is what makes that waiter immune to the
false-finish race (the false-finish race). `_turn_done` is one
event for the whole bridge, so ANY other `send` on this process wakes this
wait too — and a handle-less waiter then reads `self._current` and is handed
the replacement: empty text, no error, not interrupted, i.e. a clean finish
that never happened. Six of those went out as worker notifications over three
days. `Session._send_turn` — the main voice path — waited handle-less until
this change, while `_keepwarm_loop` two hundred lines below it and
`compaction._run` in the next file both passed one.

**The refusal.** With a handle, a superseded turn comes back FLAGGED instead
of vanishing, which means `_send_turn` can see a state it could never see
before. "Your turn was replaced" is not "your turn finished": the reply lost
the seat mid-sentence, its `result` belongs to whatever took the seat, and
`is_error`, the usage block and `full_text` are all either empty or somebody
else's. So the assertions with teeth here are all NEGATIVE — a superseded turn
must not be spoken, must not be recorded as a completed turn, must not be
shown, and must not be journalled as this payload's answer. Each is paired
with an identical non-superseded turn that DOES all four, so a fix that
silences everything unconditionally fails too.

Run:  python scripts/test_superseded_turn.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-superseded-")
os.environ["VORI_HOME"] = os.path.join(_TMP, "home")

from vori import cli_bridge                                        # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.session import VoiceSession                              # noqa: E402
from vori.storage import logs, sessions                            # noqa: E402

# INCOGNITO stays OFF on purpose: the transcript row and the session-log row
# ARE the "was this recorded as a finished turn" assertion, and incognito
# suppresses both (`_log`, `_log_turn`).
CFG.INCOGNITO = False
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = False
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SPOKEN_ACKS = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.DIAGNOSTICS = False
CFG.SHOW_TIMING = False
CFG.SHOW_COST = False
CFG.KEEPWARM = False
CFG.TRANSCRIPT_DIR = _TMP

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def rows() -> list[dict]:
    return [json.loads(ln) for ln in logs.tail(sessions.path_for(), 10_000)]


class Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: None
        self.stop_bed = lambda: None
        self.start_bed = lambda: None
        self.play_audio = lambda a: None
        self.mark_turn_start = lambda: None
        self.drop_salvage = lambda: None


class Journal(list):
    """`ctxswap.SwapController.note_turn` reduced to what it records — the
    payload and the reply the session says answered it."""

    def note_turn(self, payload: str, reply: str) -> None:
        self.append((payload, reply))


# A reply that is cut off mid-stream, which is the only shape a superseded
# turn ever has. The trailing `<hol` is not decoration: the stripper holds
# back any suffix that could be the start of a tag, so that fragment is what
# `_send_turn`'s end-of-turn `flush()` hands back as the tail — the one piece
# of the reply that has NOT already gone to the mouth by the time the turn
# ends, and therefore the only piece a decision made here can still refuse.
STREAM = ("Three things are wrong with the deploy. "
          "<visual>deploy log tail</visual>The second one <hol")
FIRST_SENTENCE = "Three things are wrong with the deploy."
VISUAL = "deploy log tail"
TAIL = "<hol"


class Bridge:
    """The CLI process, reduced to the two calls `_send_turn` makes of it.

    Two things it does deliberately. It hands back a REAL `Turn` from `send`,
    so the handle the session is supposed to carry exists and has an identity.
    And `wait_for_turn` REFUSES to be waited on without one — a fake whose
    signature is narrower than the real bridge's is exactly how the missing
    handle stayed invisible, so this one cannot be satisfied by the old call.
    """

    alive = True

    def __init__(self, sess: VoiceSession, **flags) -> None:
        self._sess = sess
        self._flags = flags
        self.handle: cli_bridge.Turn | None = None
        self.waited_with: list[object] = []
        self.sent: list[str] = []

    def send(self, payload: str) -> cli_bridge.Turn:
        self.sent.append(payload)
        self.handle = cli_bridge.Turn(text_blocks=[], tool_calls=[], seq=42)
        return self.handle

    def wait_for_turn(self, timeout: float = 600.0, turn=None):
        if turn is None:
            raise AssertionError(
                "waited with no handle — see the false-finish race")
        self.waited_with.append(turn)
        # The reply streams while the wait is blocked, which is where it
        # really arrives. No `_on_block_end`: a turn that lost the seat was
        # cut off, so the block never ends and `_speech_buf`/the stripper are
        # left holding the remainder.
        self._sess._on_model_text(STREAM)
        assert self.handle is not None
        self.handle.text_blocks.append(STREAM)
        for name, value in self._flags.items():
            setattr(self.handle, name, value)
        return self.handle

    def interrupt(self) -> None:
        pass

    def stderr_tail(self, n: int = 10) -> list[str]:
        return []


def session() -> VoiceSession:
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    sess.mouth.muted = False
    sess._ctxswap = Journal()
    sess._visuals_shown = []
    sess._show_visuals = lambda: sess._visuals_shown.append(list(sess._visuals))
    return sess


def drive(**flags):
    """One whole turn through the real `_send_turn`. Returns the session and
    the rows the session log gained, so every assertion below reads a record
    rather than a flag."""
    sess = session()
    bridge = Bridge(sess, **flags)
    sess.bridge = bridge
    mark = len(rows())
    sess._send_turn("what went wrong with the deploy")
    return sess, bridge, rows()[mark:]


# ── 1. the handle is carried ────────────────────────────────────────────────
print("\n\033[1m1. the voice path waits on the turn it opened\033[0m")

sess, bridge, wrote = drive()

check("`_send_turn` passed a handle at all — the bridge refuses otherwise",
      len(bridge.waited_with), 1)
check("...and it is the very object `send` returned, not a copy",
      bridge.waited_with[0] is bridge.handle)

# ── 2. the control: an ordinary turn finishes ───────────────────────────────
print("\n\033[1m2. control — an ordinary turn is spoken, counted, shown\033[0m")

check("the first sentence was spoken as it streamed",
      FIRST_SENTENCE in sess.mouth.said)
check("...and so was the tail the stripper was still holding",
      TAIL in sess.mouth.said)
check("the turn is recorded, and recorded as WHOLE",
      [(r["who"], r.get("cut", False)) for r in wrote],
      [("user", False), ("vori", False)])
check("the reply entered the barge-in classifier's window",
      any(ln.startswith("vori: ") for ln in sess._window.lines()))
check("the swap journal was told what answered this payload",
      [reply for _, reply in sess._ctxswap], [STREAM])
check("the visual the reply put up was shown", sess._visuals_shown, [[VISUAL]])
check("the transcript carries no abort notice",
      "turn replaced" in open(sess._transcript_path).read(), False)

# ── 3. the refusal: the same turn, superseded ───────────────────────────────
print("\n\033[1m3. superseded — not spoken, not counted, not shown\033[0m")

sup, bridge2, wrote2 = drive(superseded=True)

check("what already streamed was still spoken — it cannot be unspoken",
      FIRST_SENTENCE in sup.mouth.said)
check("but the tail — the only part not yet delivered — is NOT spoken",
      TAIL in sup.mouth.said, False)
check("the turn is recorded as CUT, never as a completed reply",
      [(r["who"], r.get("cut", False)) for r in wrote2],
      [("user", False), ("vori", True)])
check("nothing entered the barge-in window for vori",
      any(ln.startswith("vori: ") for ln in sup._window.lines()), False)
check("the swap journal was NOT told this payload was answered",
      [reply for _, reply in sup._ctxswap], [""])
check("...but the payload itself is still journalled, so the swap cannot "
      "lose the turn",
      [payload.startswith("what went wrong with the deploy")
       for payload, _ in sup._ctxswap], [True])
check("the visual it had ALREADY produced is not put up — the panel "
      "would describe work that was cut off",
      (sup._visuals, sup._visuals_shown), ([VISUAL], []))
check("the transcript says replaced, in its own words — not the generic abort",
      "*turn replaced before it finished*" in open(sup._transcript_path).read())

# ── 4. the refusal, again, on the loudest road ──────────────────────────────
print("\n\033[1m4. superseded — the spoken failure notice is not given\033[0m")

# `is_error` on a superseded turn is a fact about whatever took the seat, not
# about this reply. Announcing it says "something went wrong on my end" out
# loud about a turn that did not go wrong; it was replaced.
err, _, _ = drive(is_error=True)
check("control: a genuinely failed turn does say so out loud",
      "Something went wrong on my end." in err.mouth.said)

both, _, _ = drive(is_error=True, superseded=True)
check("a SUPERSEDED turn carrying that same flag says nothing",
      "Something went wrong on my end." in both.mouth.said, False)

# ── 5. and an interrupted turn is unchanged by any of this ──────────────────
print("\n\033[1m5. an interrupted turn behaves exactly as it did\033[0m")

cut, _, wrote5 = drive(was_interrupted=True)
check("still recorded cut", [r.get("cut", False) for r in wrote5], [False, True])
check("still the generic abort notice, not the replaced one",
      "*turn aborted before completion*" in open(cut._transcript_path).read())

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
