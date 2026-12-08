#!/usr/bin/env python3
"""Can the prosody model hold a turn open — and can it never hold one hostage?

Smart Turn v3 gets one look at each pause, at the exact moment the ordinary
gate has already decided to commit, and its only power is the veto
(`vori/ears.py Ears._prosody_gate`, `vori/turn_model.py`). This is the proof
of the guarantees that make that power safe to grant:

  - it is never asked about non-speech (fed a cough it answers "finished"
    with total confidence, so a cough must never reach it);
  - at most two asks per pause, however many frames the pause lasts — and the
    second only exists when the first was early, judged on a clock the words
    shortened. See `Ears._prosody_gate` and scripts/test_turnstate.py §4b for
    why an early veto must not latch all the way to the wall;
  - a veto is bounded twice — the hard wall in continued silence, and the
    per-utterance veto cap — and both are plain clock-and-counter checks no
    model output can influence;
  - with the model missing or the flag off, the gate is a no-op and the
    pipeline is exactly what it was before Smart Turn existed.

Also here: the outbound queue's open-loop rules from the same spec — a
blocked worker's question never expires, and the only thing that retires it
is the loop actually closing (drop_ref), not a clock.

    .venv/bin/python scripts/test_prosody_gate.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori import outbound  # noqa: E402

FAILS: list[str] = []
RUN = 0


def check(ok: bool, label: str) -> None:
    global RUN
    RUN += 1
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


class FakeTurnModel:
    """Answers what it is told to; counts how often it is asked."""

    def __init__(self, prob: float) -> None:
        self.prob = prob
        self.asks = 0
        self.available = True

    def predict(self, audio):
        self.asks += 1
        return self.prob, 0.001

    def log(self, outcome, **fields):
        pass


def fresh_ears(prob: float) -> tuple[Ears, FakeTurnModel]:
    e = Ears(on_utterance=lambda *a, **k: None)
    fake = FakeTurnModel(prob)
    e.turn_model = fake
    # A couple of seconds of speech-shaped audio in the utterance tail, so
    # the gate has something to hand the model.
    rng = np.random.default_rng(7)
    for _ in range(60):
        e._turn_tail.append(
            (rng.standard_normal(CFG.VAD_FRAME) * 0.1).astype(np.float32))
    return e, fake


def main() -> int:
    CFG.SMART_TURN = True
    # A fixed floor, so `pause` below is unambiguously ABOVE it. The gate now
    # asks two different questions — confirm a satisfied clock, or overrule
    # one the words shortened — and which one it is asking depends on the
    # floor, so a floor read out of ~/.vori/rhythm.json would make these
    # assertions depend on how the user happened to be talking lately. The two
    # bars, and the states that switch the gate off entirely, are covered in
    # scripts/test_turnstate.py.
    CFG.RHYTHM = False
    # The wall's absolute half starts from ~/.vori/wall.json, which on a
    # lived-in machine is not SMART_TURN_WALL_MS; point it at nothing so the
    # cold start is what the gate reads (as test_turnstate does).
    import os as _os, tempfile as _tf
    CFG.SMART_TURN_WALL_PRIOR_PATH = _os.path.join(
        _tf.gettempdir(), "no-wall-prior.json")
    CFG.END_OF_TURN_SILENCE_MS = 500
    mv = CFG.frames_for_ms(CFG.MIN_UTTERANCE_MS)
    pause = CFG.frames_for_ms(600)

    print("\n\033[1mthe gate only vetoes, and every veto is bounded\033[0m\n")

    # -- passthrough when there is nothing to ask ------------------------------
    e, fake = fresh_ears(0.9)
    fake.available = False
    check(e._prosody_gate(pause, mv + 1, mv) is True,
          "model unavailable — the gate is a no-op, the commit stands")
    e, fake = fresh_ears(0.0)
    CFG.SMART_TURN = False
    ok = e._prosody_gate(pause, mv + 1, mv) is True and fake.asks == 0
    CFG.SMART_TURN = True
    check(ok, "flag off — never consulted at all")

    # -- the non-speech floor --------------------------------------------------
    e, fake = fresh_ears(0.0)
    ok = e._prosody_gate(pause, 2, mv) is True and fake.asks == 0
    check(ok, "a cough (under the voiced minimum) commits without an ask")

    # -- agreement commits -----------------------------------------------------
    e, fake = fresh_ears(0.9)
    ok = e._prosody_gate(pause, mv + 1, mv) is True and fake.asks == 1
    check(ok, f"p=0.9 ≥ eagerness {CFG.SMART_TURN_EAGERNESS} — commit")

    # -- a veto holds; the pause is not re-judged frame by frame ---------------
    # `pause` is already past the floor, so this is the confirm question and
    # there is no second one to ask. The early path's one re-ask is in
    # scripts/test_turnstate.py §4b, where the floor is deterministic enough to
    # put a shortened clock and a full one on either side of it.
    e, fake = fresh_ears(0.1)
    held = not e._prosody_gate(pause, mv + 1, mv)
    for _ in range(20):     # the pause drags on; the loop keeps asking the GATE
        held = held and not e._prosody_gate(pause + 1, mv + 1, mv)
    check(held and fake.asks == 1,
          f"p=0.1 vetoes at the floor, and 21 frames of the same pause cost 1 "
          f"inference (got {fake.asks})")

    # the user's voice closes the pause; the NEXT pause earns a fresh ask
    e._rearm_pause_ask()       # what the voiced branch does
    e._prosody_gate(pause, mv + 1, mv)
    check(fake.asks == 2, "speech resuming re-arms the ask for the next pause")

    # -- the wall --------------------------------------------------------------
    e, fake = fresh_ears(0.0)
    e._prosody_gate(pause, mv + 1, mv)            # veto
    wall = max(CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS),
               int(e.floor_frames() * CFG.SMART_TURN_WALL_FLOORS))
    check(not e._prosody_gate(wall - 1, mv + 1, mv),
          "one frame short of the wall — still held")
    check(e._prosody_gate(wall, mv + 1, mv) is True,
          f"the wall ({wall} frames) commits over a standing veto")

    # -- the cap ---------------------------------------------------------------
    e, fake = fresh_ears(0.0)
    for _ in range(CFG.SMART_TURN_VETO_CAP):
        e._prosody_gate(pause, mv + 1, mv)
        e._rearm_pause_ask()               # pause closed by speech
    asks_before = fake.asks
    ok = e._prosody_gate(pause, mv + 1, mv) is True and fake.asks == asks_before
    check(ok, f"veto {CFG.SMART_TURN_VETO_CAP} stands the gate down — "
              "the next pause commits without asking")

    # -- open loops in the outbound queue --------------------------------------
    print("\n\033[1ma blocked worker's question is an open loop, not a "
          "timer\033[0m\n")
    q = outbound.OutboundQueue()
    q.push("the auth task is waiting on an answer", source=outbound.TASK,
           priority=30, tag="auth", ttl=0.0, ref="blocked")
    q.push("narration line", source=outbound.NARRATION, priority=5,
           tag="auth", ttl=0.001)
    time.sleep(0.01)
    check(q.peek_alive() and len(q) == 1,
          "the narration expired; the blocked question did not")
    q.push("the auth task finished", source=outbound.TASK, priority=10,
           tag="auth")
    q.drop_ref("auth", "blocked")
    item = q.take()
    ok = item is not None and "finished" in item.text and q.take() is None
    check(ok, "drop_ref retires the question and leaves the tag's other news")

    q2 = outbound.OutboundQueue()
    q2.push("waiting on an answer", source=outbound.TASK, priority=30,
            tag="auth", ttl=0.0, ref="blocked")
    q2.user_turn()
    check(q2.peek_alive(), "a user turn does not void an open question")

    print(f"\n  {'\033[31m' + str(len(FAILS)) + ' failed' if FAILS else ''}"
          f"{chr(10).join(FAILS) if FAILS else ''}")
    print(f"  {RUN - len(FAILS)}/{RUN} passed\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
