#!/usr/bin/env python3
"""Session-continuity step 11a.
A via_model TASK/REPORT item pushed while the user was away used to just sit on
the outbound queue until a conversational gap opened for it — which, in a
live back-and-forth, may never happen. `_fold_pending_outbound` (session.py)
drains those items the moment the user speaks and folds them into the very turn
the user just gave us, ordered by R2's bands (requirements.md): what needs the user,
then what's running, then what already finished.

Run:  .venv/bin/python scripts/test_fold_pending_outbound.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-fold-outbound-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import cli_bridge, outbound, pause                       # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.session import VoiceSession                              # noqa: E402

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.DIAGNOSTICS = False
CFG.SHOW_TIMING = False
CFG.SHOW_COST = False
CFG.SPOKEN_ACKS = False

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
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[], stops=[], ducks=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: self.stops.append(salvage)
        self.duck = lambda: self.ducks.append("duck")
        self.unduck = lambda: self.ducks.append("unduck")
        self.stop_bed = lambda: None
        self.play_audio = lambda a: None
        self.resume = lambda: None
        self.drop_salvage = lambda: None
        self.mark_turn_start = lambda: None


def session() -> VoiceSession:
    pause.clear()
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    sess.mouth.muted = False
    return sess


class Bridge:
    """Records the payload it was actually sent, and ends the turn at once."""
    alive = True

    def __init__(self) -> None:
        self.payloads: list[str] = []

    def send(self, payload: str) -> None:
        self.payloads.append(payload)

    def wait_for_turn(self, timeout=600.0, turn=None):
        return cli_bridge.Turn(text_blocks=["ok"], tool_calls=[])


try:
    print("\n\033[1m1. _fold_pending_outbound: bands (waiting-on-the user, "
          "running, finished), oldest first within a band\033[0m")
    sess = session()
    sess._outbound.push(
        "the 'a' task finished: done", source=outbound.TASK, priority=10,
        tag="a", via_model=True, ttl=0.0, ref="finished")
    sess._outbound.push(
        "[resume: working on nightwatch]", source=outbound.REPORT,
        priority=5, via_model=True)
    sess._outbound.push(
        "the 'b' task is waiting on an answer: which branch?",
        source=outbound.TASK, priority=50, tag="b", via_model=True,
        ttl=0.0, ref="blocked")
    folded = sess._fold_pending_outbound()
    check("'b' (blocked, needs the user) leads",
          folded.index("'b'") < folded.index("nightwatch"))
    check("the resume note (running) comes before the finish",
          folded.index("nightwatch") < folded.index("'a'"))
    check("the queue is empty — every item was consumed",
          len(sess._outbound), 0)
    check("calling it again on an empty queue is a no-op",
          sess._fold_pending_outbound(), "")

    # -------------------------------------------------------------------
    print("\n\033[1m2. a permission ask is left behind — it needs its own "
          "arming, not a passing mention\033[0m")
    sess = session()
    sess._outbound.push(
        "the 'y' task needs permission to force-push", source=outbound.TASK,
        priority=50, tag="y", via_model=True, ttl=0.0, ref="permission")
    folded = sess._fold_pending_outbound()
    check("nothing was folded", folded, "")
    check("the permission ask is still on the queue", len(sess._outbound), 1)

    # -------------------------------------------------------------------
    print("\n\033[1m3. a non-via_model TASK/REPORT item (a direct "
          "announcement) is untouched\033[0m")
    sess = session()
    sess._outbound.push("we were asleep for a while", source=outbound.REPORT,
                        tag="__wake__")
    folded = sess._fold_pending_outbound()
    check("nothing was folded", folded, "")
    check("the direct announcement is still queued", len(sess._outbound), 1)

    # -------------------------------------------------------------------
    print("\n\033[1m4. end to end: a real user turn carries the folded "
          "item to the bridge, and the queue is empty afterward\033[0m")
    sess = session()
    bridge = Bridge()
    sess.bridge = bridge
    sess._outbound.push(
        "the 'merge-lane' task finished — ready to merge",
        source=outbound.TASK, priority=10, tag="merge-lane", via_model=True,
        ttl=0.0, ref="finished")
    sess._send_turn("what's up", from_user=True)
    check("exactly one payload reached the bridge", len(bridge.payloads), 1)
    check("the finished-task news is in the composed prompt",
          "merge-lane" in bridge.payloads[0])
    check("the user's own words are still in the composed prompt",
          "what's up" in bridge.payloads[0])
    check("the news appears exactly once, not duplicated",
          bridge.payloads[0].count("merge-lane"), 1)
    check("the queue is empty — consumed, not copied", len(sess._outbound), 0)

finally:
    pause.clear()

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
