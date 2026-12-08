#!/usr/bin/env python3
"""Unfinished sentences, driven through the real gate.

Two mechanisms can cut a speaker off mid-sentence, and one clause can fail in
the opposite direction and hold them silent for seconds:

  - **The first pause of a continuation.** Once we are talking, the rest of
    the user's sentence arrives while `busy`, and `floor.state` says INTERRUPT:
    flat floor, veto off, no patience for a dangling clause. `_fast_path_ok`
    hands a 3+-word or dangling partial its learned floor back, but the first
    pause usually carries no words yet. CONTINUING covers that pause — learned
    floor, veto ON, no early fire — and the flag is latched at the barge open
    because `busy` drops within a second of a confirmed barge. Sections 1 to 3.
  - **The wall.** On an explicitly trailing-off partial in LEADING, with the
    model uncertain, the floor, the bounded dangling hold and the model all
    hold — and the wall (`max(SMART_TURN_WALL_MS, floor ×
    SMART_TURN_WALL_FLOORS)`) ends the turn. Nothing here moves the wall; the
    cases are pinned so the mechanism stays named. Section 4.
  - **The withdrawal clause.** It used to return LEADING, which re-arms the
    prosody veto over our own voice and makes the user wait for the wall.
    Section 5.

`Policy.may_shorten` stays on for LEADING: under the two-ask gate early
commits are wrong 7.9% of the time against 7.3% when the floor was met
(906 / 586), so fragment 1 still fires early while the user LEADS, on purpose
— pinned in section 3 with the numbers, so a change to it is deliberate.

The sentences are invented; the timings and probabilities are realistic.

    python scripts/test_interruptions.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from vori import endpoint, floor  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402

RUN = 0
FAILS: list[str] = []

# A learned floor, pinned so the arithmetic below is fixed.
FLOOR_A_MS = 1303.2

# Six fragments, none of which should be cut off on the flat interrupt floor.
FRAGMENTS = [
    ("But the green kettle is cheaper, right?",
     "a finished question: commits early at 1024ms against a 1310.8ms "
     "floor, p=0.9634"),
    ("Like maybe if the garden hose is being connected",
     "no gate row — committed in INTERRUPT on the flat 900ms floor"),
    ("If the garden hose is being connected",
     "no gate row — same"),
    ("It should go to the...",
     "trails off explicitly; should never have been a candidate at all"),
    ("Let it cool, but I will do like a...",
     "same"),
    ("Don't stir the paint any more. It's basically...",
     "same; note the full stop mid-utterance does not make the END finished"),
]

# (text, learned floor_ms, what ended it).
WALLED = [
    ("Can you draw a plan for shelving?", 1036.4495,
     "commit early p=0.9697 at 800ms — a question the speaker carries "
     "straight on from"),
    ("Shelf brackets inside cupboards. So basically right now, There is only "
     "a single way to hang a shelf bracket, and that is...", 960.4122,
     "veto p=0.5972 at 1440ms (the bounded hold), then WALL at 2496ms"),
    ("No, no, the shelf bracket. So currently there is just one way. "
     "We can all...", 910.9879,
     "veto p=0.616 early at 544ms, veto again at the 896ms floor re-ask, "
     "then WALL at 2496ms"),
    ("Which drawer holds the spare keys?", 910.9879,
     "skip / interrupt / learned at 896ms, words=0 — committed with the "
     "model never asked"),
]

# The learned floor for section 5; twice it is the 2688 ms wall.
FLOOR_B_MS = 1340.8275

# The partial the gate reads at each pause in section 5. The two properties
# the gate acts on are the ones being pinned: past TURN_AWAIT_MAX_WORDS, and
# trailing off — which prosody cannot tell from a sentence given up on.
PARTIAL_B = (
    "so the plan for the greenhouse is that once the first frame is glued "
    "then the second one should just slide in from there. And basically... "
    "Basically, like,"
)


def check(ok: bool, label: str) -> None:
    global RUN
    RUN += 1
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


def ms(frames: float) -> float:
    return frames * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE


class FakeTurnModel:
    """Answers what it is told to; counts how often it is asked."""

    def __init__(self, prob: float) -> None:
        self.prob = prob
        self.asks = 0
        self.available = True
        self.rows: list[tuple[str, dict]] = []

    def predict(self, audio):
        self.asks += 1
        return self.prob, 0.001

    def log(self, outcome, **fields):
        self.rows.append((outcome, fields))


def fresh_ears(prob: float, *, busy=False, awaiting=False,
               continuing=False) -> tuple[Ears, FakeTurnModel]:
    e = Ears(
        on_utterance=lambda *a, **k: None,
        is_busy=lambda: busy,
        awaiting_answer=lambda: awaiting,
        in_continuation=lambda: continuing,
    )
    fake = FakeTurnModel(prob)
    e.turn_model = fake
    rng = np.random.default_rng(7)
    for _ in range(60):
        e._turn_tail.append(
            (rng.standard_normal(CFG.VAD_FRAME) * 0.1).astype(np.float32))
    return e, fake


def pin_floor(floor_ms: float) -> int:
    """Pin the learned floor to a fixed value, so a test
    does not quietly change meaning as the user talks. Returns it in frames."""
    CFG.RHYTHM = False
    # The wall's absolute half starts from ~/.vori/wall.json, which on a
    # lived-in machine is not SMART_TURN_WALL_MS; point it at nothing so the
    # cold start is what the gate reads (as test_turnstate does).
    import os as _os, tempfile as _tf
    CFG.SMART_TURN_WALL_PRIOR_PATH = _os.path.join(
        _tf.gettempdir(), "no-wall-prior.json")
    CFG.END_OF_TURN_SILENCE_MS = int(floor_ms)
    return CFG.frames_for_ms(int(floor_ms))


def main() -> int:                                          # noqa: C901
    CFG.SMART_TURN = True
    CFG.TURN_FLOOR_STATES = True
    CFG.SEMANTIC_ENDPOINT = True
    CFG.SEMANTIC_ENDPOINT_LIVE = True
    mv = CFG.frames_for_ms(CFG.MIN_UTTERANCE_MS)
    floor_frames = pin_floor(FLOOR_A_MS)

    # ---- 1. with words in the partial, the withdrawal clause already holds --
    #
    # Every one of these is 5+ words — past TURN_AWAIT_MAX_WORDS (2) — so
    # `_fast_path_ok` withdraws the flat 900 ms floor regardless of `busy`.
    # That is main's own answer to the same five fragments and it
    # stands; if it ever regresses, these are exactly the utterances that
    # would go silent again.
    # What changed is where the
    # withdrawal lands. It used to return LEADING, which does not merely
    # withdraw the flat floor — it re-arms the prosody veto on an utterance
    # said over our own voice, and that cost the user a 2688 ms wall. It now keeps
    # the state and takes the learned floor, so the protection these six
    # fragments need (never the 900 ms hair trigger) is intact and the veto
    # stays where floor.py says it belongs. Their real patience comes from
    # CONTINUING — sections 2 and 3 — which is what the live listen loop
    # computes for this shape and which this change does not touch.
    print("\n\033[1m1. the six fragments, with their words in the partial\033[0m\n")

    for text, note in FRAGMENTS:
        e, _ = fresh_ears(0.99, busy=True)
        e._partial_snapshot = text
        got = e.turn_floor_state(False)
        check(got == floor.INTERRUPT and e._floor_accelerate is False
              and e.floor_frames(got) == floor_frames,
              f"{text[:44]!r:48} → {got} on the learned "
              f"{ms(floor_frames):.0f}ms floor, not a short INTERRUPT bid "
              f"({note})")

    # ---- 2. the FIRST pause: no words yet, and the user is continuing -------------
    # This is the pause the withdrawal clause cannot see. ASR_CHUNK_MIN_MS is
    # 2000 and the rolling tail needs two agreeing passes, so a continuation's
    # first pause reaches the gate with an empty partial almost every time
    # (89 of 93 skip rows, words: 0). Under INTERRUPT that pause commits at
    # the learned floor with the model never asked. Under CONTINUING it is
    # asked, like any pause of the user's while the user leads.
    print("\n\033[1m2. the first pause, before the words arrive\033[0m\n")

    check(floor.state(busy=True, began_as_barge=False, awaiting=False,
                      continuation=True) == floor.CONTINUING,
          "spoken over inside the grace window — CONTINUING, not INTERRUPT")
    check(floor.state(busy=False, began_as_barge=True, awaiting=False,
                      continuation=True) == floor.CONTINUING,
          "...and after the barge path already killed our audio, which is "
          "the usual shape by the first pause")
    check(floor.state(busy=True, began_as_barge=False, awaiting=False,
                      continuation=False) == floor.INTERRUPT,
          "outside the window nothing changes — still an interrupt")
    e, _ = fresh_ears(0.5, busy=True)
    check(e.turn_floor_state(True, True) == floor.CONTINUING,
          "Ears passes the continuation flag into the floor state")
    check(e.turn_floor_state(True, False) == floor.INTERRUPT,
          "...and without it reads INTERRUPT, exactly as it did on 08-26")

    print()
    for text, _ in FRAGMENTS[1:]:
        # As it was: INTERRUPT, empty partial — learned floor, veto off,
        # commits at the floor with a `skip` row and no inference.
        e, fake = fresh_ears(0.01, busy=True)
        e._partial_snapshot = ""
        state = e.turn_floor_state(True, False)
        was = e._prosody_gate(floor_frames, mv + 1, mv, state)
        was_skip = bool(fake.rows) and fake.rows[-1][0] == "skip"
        # As it is: CONTINUING — the same floor, and the model is asked. A
        # confident "unfinished" holds the rest of the user's sentence open.
        e, fake = fresh_ears(0.01, busy=True, continuing=True)
        e._partial_snapshot = ""
        state = e.turn_floor_state(True, True)
        now = e._prosody_gate(floor_frames, mv + 1, mv, state)
        check(was is True and was_skip and now is False and fake.asks == 1
              and fake.rows[-1][0] == "veto"
              and fake.rows[-1][1]["state"] == floor.CONTINUING,
              f"{text[:40]!r:44} first pause: was skip+commit unasked; now "
              f"asked, vetoed, row says `continuing`")

    # ---- 3. with the words: the clock may be held, never cut ----------------
    print("\n\033[1m3. the words may extend the clock; while the user is CONTINUING, "
          "never cut it\033[0m\n")

    text, note = FRAGMENTS[0]
    check(endpoint.endpoint_state(text) == "done",
          f"{text!r} still reads done — a trailing clause with a question "
          "mark genuinely cannot be told apart by the words, and that is the "
          "point")
    e, _ = fresh_ears(0.99, busy=True, continuing=True)
    e._partial_snapshot = text
    need = e._end_of_turn_frames(floor.CONTINUING)
    check(need == floor_frames,
          f"...CONTINUING: needs the full {ms(floor_frames):.0f}ms floor, not "
          f"{CFG.END_OF_TURN_COMPLETE_FACTOR} of it")
    check(CFG.frames_for_ms(1024) < need,
          f"...so at the 1024ms it actually fired at ({note}), the turn stays "
          "open")
    for text, _ in FRAGMENTS[1:3]:
        e, _ = fresh_ears(0.99, busy=True, continuing=True)
        e._partial_snapshot = text
        check(e._end_of_turn_frames(floor.CONTINUING) == floor_frames,
              f"{text[:44]!r:48} CONTINUING: exactly the floor")
    interrupt_frames = CFG.frames_for_ms(CFG.TURN_FLOOR_INTERRUPT_MS)
    for text, _ in FRAGMENTS[3:]:
        e, _ = fresh_ears(0.99, busy=True, continuing=True)
        e._partial_snapshot = text
        check(endpoint.endpoint_state(text) == "dangling",
              f"{text[:44]!r:48} reads DANGLING on its own trailing mark")
        held = e._end_of_turn_frames(floor.CONTINUING)
        check(held > floor_frames
              and held == e._end_of_turn_frames(floor.LEADING)
              and e._end_of_turn_frames(floor.INTERRUPT) <= interrupt_frames,
              f"    ...CONTINUING holds {ms(held):.0f}ms — LEADING's bounded "
              f"patience, against the {CFG.TURN_FLOOR_INTERRUPT_MS}ms it got")

    # The deliberate non-change, pinned with its numbers. While the user LEADS the
    # early fire stays: under the two-ask gate (onward) early
    # commits are wrong 7.9% of the time against 7.3% when the floor was met
    # (906 / 586 commits), at a median 438ms saved on 39% of all endings.
    # An earlier 14.0% vs 3.8% belonged to the old
    # regime.
    # END_OF_TURN_COMPLETE_FACTOR=1.0 is the switch if this is ever reversed.
    print()
    e, _ = fresh_ears(0.99)
    e._partial_snapshot = FRAGMENTS[0][0]
    check(e._end_of_turn_frames(floor.LEADING)
          == max(1.0, floor_frames * CFG.END_OF_TURN_COMPLETE_FACTOR),
          "while the user LEADS, fragment 1 still fires early — on purpose, on the "
          "re-measurement (7.9% vs 7.3%)")

    # ---- 4. Pinned, not claimed -----------------------
    print("\n\033[1m4. 'why are you too eager when I am... talking really slow' "
          "\033[0m\n")

    # The trigger: a complete question, committed early while the user LEADS. Same
    # shape as fragment 1, same deliberate non-change.
    text, floor_ms, note = WALLED[0]
    ff = pin_floor(floor_ms)
    e, _ = fresh_ears(0.9697)
    e._partial_snapshot = text
    need = e._end_of_turn_frames(floor.LEADING)
    check(endpoint.endpoint_state(text) == "done"
          and need == max(1.0, ff * CFG.END_OF_TURN_COMPLETE_FACTOR)
          and CFG.frames_for_ms(800) >= need,
          f"{text!r}: LEADING, fires early at 800ms against {floor_ms:.0f} "
          f"— {note}")

    # Both trail off explicitly, and neither the floor nor the model ends them:
    # the wall does. Driven through the real gate.
    # The bounded dangling hold, then the veto, then the wall are available
    # only under CONTINUING, i.e. only while the user is inside
    # CONTINUATION_GRACE_MS of our turn boundary, which is exactly the case
    # where WE talked over THEM. Said over a reply from outside that window,
    # the same words commit at the learned floor.
    # That cost is deliberate: the alternative makes the user hold silence
    # while being spoken over. A commit that turns out to be early is still
    # stitched by `session._await_continuation` (CONTINUATION_SILENCE_MS), so
    # the price is a beat, not the turn.
    for text, floor_ms, note in WALLED[1:3]:
        ff = pin_floor(floor_ms)
        wall = max(CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS),
                   int(ff * CFG.SMART_TURN_WALL_FLOORS))
        check(endpoint.endpoint_state(text) == "dangling",
              f"{text[-40:]!r:44} reads DANGLING")

        # Inside the window — what the live loop computes for this shape once
        # `in_continuation` is true. Unchanged, wall and all.
        e, fake = fresh_ears(0.5972, busy=True, continuing=True)
        e._partial_snapshot = text
        state = e.turn_floor_state(True, True)
        hold = e._end_of_turn_frames(state)
        check(state == floor.CONTINUING and hold > ff,
              f"    CONTINUING: held past the {floor_ms:.0f}ms floor to the "
              f"bounded hold ({ms(hold):.0f}ms) — the floor did not cut the user off")
        vetoed = e._prosody_gate(int(hold), mv + 1, mv, state)
        check(vetoed is False and fake.asks == 1,
              "    ...the model was asked there and p=0.5972 < 0.8 vetoed — "
              "the model did not cut the user off")
        check(e._prosody_gate(wall - 1, mv + 1, mv, state) is False,
              "    ...and the veto holds, unasked again, up to the wall")
        ended = e._prosody_gate(wall, mv + 1, mv, state)
        check(ended is True and fake.rows[-1][0] == "wall"
              and abs(ms(wall) - 2496) < 40,
              f"    ...the WALL ended it at {ms(wall):.0f}ms — {note}. "
              "This change does not move the wall; that is the open issue.")

        # Outside it — the named cost. The user's floor, no dangling hold, no veto.
        e2, fake2 = fresh_ears(0.5972, busy=True)
        e2._partial_snapshot = text
        state2 = e2.turn_floor_state(True, False)
        check(state2 == floor.INTERRUPT and e2._floor_accelerate is False
              and e2._end_of_turn_frames(state2) == ff,
              f"    INTERRUPT (outside the window): the learned "
              f"{floor_ms:.0f}ms floor, no dangling hold — 1.5s less patience "
              f"than the wall gave, and the deliberate cost of §4.1")
        check(e2._prosody_gate(ff, mv + 1, mv, state2) is True
              and fake2.asks == 0 and fake2.rows[-1][0] == "skip",
              "    ...committed there with the model never asked")

    # The utterance CONTINUING does reach: a short question said over a reply,
    # inside the window, on
    # an empty partial. It committed at the learned floor unasked. Now it is
    # asked — and, being a finished sentence, still lands at the same floor.
    text, floor_ms, note = WALLED[3]
    ff = pin_floor(floor_ms)
    e, fake = fresh_ears(0.99, busy=True, continuing=True)
    e._partial_snapshot = ""
    state = e.turn_floor_state(True, True)
    committed = e._prosody_gate(ff, mv + 1, mv, state)
    check(state == floor.CONTINUING and e.floor_frames(state) == ff
          and committed is True and fake.asks == 1
          and fake.rows[-1][0] == "commit",
          f"{text!r}: CONTINUING — asked at the same {floor_ms:.0f}ms floor "
          f"and, finished, commits there ({note})")

    # ---- 5. The wall the withdrawal clause used to cause ---------------
    # The utterance opens in a gap and a reply to the PREVIOUS turn starts over
    # the top of it, far outside CONTINUATION_GRACE_MS (3000). Not a
    # continuation, not a barge (the barge path is only reachable while `not
    # in_speech`): plain INTERRUPT, downgraded to LEADING by the withdrawal
    # clause, veto re-armed.
    print("\n\033[1m5. an interruption is not held to the wall\033[0m\n")

    ff = pin_floor(FLOOR_B_MS)
    wall = max(CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS),
               int(ff * CFG.SMART_TURN_WALL_FLOORS))
    check(abs(ms(wall) - 2688) < 40,
          f"the wall the old policy sent the user to: {ms(wall):.0f}ms "
          f"(max(2500, 2 × {FLOOR_B_MS:.0f})) — the logged row said 2688")

    # The old policy, driven explicitly, so the thing that was removed is
    # written down rather than described: LEADING, veto ON, both logged vetoes
    # land, and nothing before the wall ends the turn.
    e, fake = fresh_ears(0.5685, busy=True)
    e._partial_snapshot = PARTIAL_B
    check(len(PARTIAL_B.split()) > CFG.TURN_AWAIT_MAX_WORDS
          and endpoint.endpoint_state(PARTIAL_B) == "dangling",
          "the partial is long AND trails off — both halves of `_fast_path_ok` "
          "say 'not a short bid', which is what used to send it to LEADING")
    check(e._prosody_gate(CFG.frames_for_ms(832), mv + 1, mv, floor.LEADING)
          is False and fake.asks == 1,
          "under LEADING the model is asked at the first 832ms pause and "
          "p=0.5685 vetoes — the logged veto")
    check(e._prosody_gate(wall - 1, mv + 1, mv, floor.LEADING) is False,
          "...and holds, through the second veto at 2016ms (p=0.0411), all "
          "the way to the wall")

    # What happens now.
    e2, fake2 = fresh_ears(0.5685, busy=True)
    e2._partial_snapshot = PARTIAL_B
    state = e2.turn_floor_state(False, False)
    check(state == floor.INTERRUPT and e2._floor_accelerate is False,
          f"the user is INTERRUPTING, and stays so with the acceleration withdrawn "
          f"(got {state})")
    need = e2._end_of_turn_frames(state)
    check(need == ff and e2.floor_frames(state) == ff,
          f"...the measured {FLOOR_B_MS:.0f}ms floor — not the flat "
          f"{CFG.TURN_FLOOR_INTERRUPT_MS}ms hair trigger, and not the "
          f"dangling hold")
    check(e2._prosody_gate(int(need), mv + 1, mv, state) is True
          and fake2.asks == 0
          and fake2.rows[-1][0] == "skip"
          and fake2.rows[-1][1]["state"] == floor.INTERRUPT
          and fake2.rows[-1][1]["floor_src"] == "learned",
          "...the turn ends there, model never asked, on the `skip / interrupt "
          "/ learned` row that did not exist once in 11 023 log rows")
    check(ms(need) < ms(wall) - 1300,
          f"...{ms(need):.0f}ms instead of {ms(wall):.0f}ms: "
          f"{(ms(wall) - ms(need)) / 1000:.1f}s of enforced silence removed "
          "from the turn the user gave up on")

    print(f"\n  {len(FAILS)} failed" if FAILS else "\n  \033[32mall passed\033[0m")
    print(f"  {RUN - len(FAILS)}/{RUN} passed\n")
    for f in FAILS:
        print(f"    \033[31m✗\033[0m {f}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
