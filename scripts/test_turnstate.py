#!/usr/bin/env python3
"""Three floor states, and a floor that cannot run away.

Two endpoint failures are replayed here from logged numbers, because both were
arguments the code lost:
  - **the hold.** A question said over a live reply. Three Smart Turn vetoes
    at p=0.0064 / 0.4028 / 0.0157, and the user is heard continuously and never
    answered, ended only by the veto cap. A one-word interruption is
    prosodically a fragment, and
    the gate that reads fragments as "still talking" is right about the sound
    and catastrophically wrong about what to do — while WE hold the floor, a
    fragment is the strongest interrupt signal there is.
  - **the coin flip.** p=0.5098 against a 0.50 threshold, on a clock the
    semantic gate had already cut from 1836 ms to 1120 ms because the partial
    read as a finished sentence. Two gates each passing by the narrowest
    possible margin, in the same direction, on the same pause — and the user had to
    interrupt the reply it produced.

Plus the floor itself: a ceiling, a rate limit on the way up, and a
session-start sanity check, because an evening of long considered sentences
walked it from 1179 ms (stable for three days) to a pinned 2500 ms.

Opens no audio device — `Ears` is constructed without `start()` and the turn
model is stubbed, so this is safe to run while a live session owns the mic.

    .venv/bin/python scripts/test_turnstate.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from vori import clock, floor, rhythm  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears, _fast_path_ok  # noqa: E402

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
        self.rows: list[tuple[str, dict]] = []

    def predict(self, audio):
        self.asks += 1
        return self.prob, 0.001

    def log(self, outcome, **fields):
        self.rows.append((outcome, fields))


def fresh_ears(prob: float, *, busy=False, awaiting=False) -> tuple[Ears, FakeTurnModel]:
    e = Ears(
        on_utterance=lambda *a, **k: None,
        is_busy=lambda: busy,
        awaiting_answer=lambda: awaiting,
    )
    fake = FakeTurnModel(prob)
    e.turn_model = fake
    rng = np.random.default_rng(7)
    for _ in range(60):
        e._turn_tail.append(
            (rng.standard_normal(CFG.VAD_FRAME) * 0.1).astype(np.float32))
    return e, fake


def main() -> int:                                          # noqa: C901
    CFG.SMART_TURN = True
    CFG.TURN_FLOOR_STATES = True
    # A deterministic learned floor, so "did the state pick the right one" is
    # not answered by whatever is in ~/.vori/rhythm.json today.
    CFG.RHYTHM = False
    # Likewise the wall: its absolute half starts from ~/.vori/wall.json, which
    # on a lived-in machine is not SMART_TURN_WALL_MS. Point it at nothing so
    # the cold start (== SMART_TURN_WALL_MS) is what the gate reads.
    CFG.SMART_TURN_WALL_PRIOR_PATH = os.path.join(
        tempfile.gettempdir(), "turnstate-no-wall-prior.json")
    CFG.END_OF_TURN_SILENCE_MS = 1200
    learned = CFG.frames_for_ms(1200)
    mv = CFG.frames_for_ms(CFG.MIN_UTTERANCE_MS)

    # ---- 1. which state ------------------------------------------------------
    print("\n\033[1mwho holds the floor\033[0m\n")

    check(floor.state(busy=False, began_as_barge=False, awaiting=False)
          == floor.LEADING, "silent, nothing asked — the user is leading")
    check(floor.state(busy=True, began_as_barge=False, awaiting=False)
          == floor.INTERRUPT,
          "we are speaking — anything the user says is an interrupt")
    check(floor.state(busy=False, began_as_barge=True, awaiting=False)
          == floor.INTERRUPT,
          "the user barged and the audio already died — still an interrupt")
    check(floor.state(busy=False, began_as_barge=False, awaiting=True)
          == floor.ANSWERING, "we asked a closed question — the user is answering")
    check(floor.state(busy=True, began_as_barge=False, awaiting=True)
          == floor.INTERRUPT,
          "answering over the question itself — interrupt outranks answering")

    # The regression that produced the 22-second hold: the barge path is only
    # reachable at utterance OPEN, so an utterance that opened in a gap and
    # then had a reply start over the top of it has began_as_barge False.
    # Only the LIVE `busy` catches it.
    check(floor.state(busy=True, began_as_barge=False, awaiting=False)
          == floor.INTERRUPT,
          "opened in a gap, spoken over afterwards — caught by live busy")

    e, _ = fresh_ears(0.5, busy=True)
    check(e.turn_floor_state(False) == floor.INTERRUPT,
          "Ears reads the live busy callback")
    e, _ = fresh_ears(0.5, awaiting=True)
    check(e.turn_floor_state(False) == floor.ANSWERING,
          "Ears reads the awaiting-answer callback")

    # State 4 (from task/turntake's reasoning): the user is
    # finishing the sentence we started talking over. Outranks INTERRUPT and
    # nothing else — an answer to a question we just asked must stay fast,
    # and an utterance that is merely inside the window without our voice
    # over it was not cut into by anybody.
    check(floor.state(busy=True, began_as_barge=False, awaiting=False,
                      continuation=True) == floor.CONTINUING,
          "spoken over inside the continuation window — CONTINUING, not "
          "INTERRUPT")
    check(floor.state(busy=False, began_as_barge=True, awaiting=False,
                      continuation=True) == floor.CONTINUING,
          "...and after the barge path already killed our audio (busy gone "
          "false, as it does within a second of a confirmed barge)")
    check(floor.state(busy=True, began_as_barge=False, awaiting=True,
                      continuation=True) == floor.CONTINUING,
          "...and over the tail of a question of ours — continuing outranks "
          "the interrupt that outranks answering")
    check(floor.state(busy=False, began_as_barge=False, awaiting=True,
                      continuation=True) == floor.ANSWERING,
          "a short answer inside the window, with nothing of ours over it, "
          "is still ANSWERING — 'Yes.' must not wait a learned floor")
    check(floor.state(busy=False, began_as_barge=False, awaiting=False,
                      continuation=True) == floor.LEADING,
          "inside the window but nobody spoke over the user — plain LEADING")
    check(floor.state(busy=True, began_as_barge=False, awaiting=False,
                      continuation=False) == floor.INTERRUPT,
          "outside the window nothing changes — still an interrupt")
    e, _ = fresh_ears(0.5, busy=True)
    check(e.turn_floor_state(False, True) == floor.CONTINUING,
          "Ears passes the continuation flag through to the floor state")
    check(e.turn_floor_state(False, False) == floor.INTERRUPT,
          "...and without it reads INTERRUPT, exactly as it did on 08-26")
    e, _ = fresh_ears(0.5, busy=True)
    e._partial_snapshot = "Okay."
    check(e.turn_floor_state(True, True) == floor.CONTINUING
          and e._floor_accelerate is True,
          "a short complete partial does not pull CONTINUING onto the fast "
          "path — the withdrawal clause is INTERRUPT/ANSWERING's, not this "
          "state's")

    e = Ears(on_utterance=lambda *a, **k: None,
             awaiting_answer=lambda: 1 / 0)      # a callback that throws
    check(e.turn_floor_state(False) == floor.LEADING,
          "a broken awaiting callback falls back to leading, never raises")

    CFG.TURN_FLOOR_STATES = False
    e, _ = fresh_ears(0.5, busy=True)
    check(e.turn_floor_state(True) == floor.LEADING,
          "flag off — one state, exactly the program this was before")
    CFG.TURN_FLOOR_STATES = True

    # ---- 1b. the fast-path predicate itself, in isolation ---------------------
    #
    # `_fast_path_ok` is the two-condition test behind the INTERRUPT/ANSWERING
    # withdrawal clause: word count AND `endpoint_state`. Tested directly here,
    # with no Ears/session scaffolding, against the minimum set the fix was
    # specified against: the real logged failure ("Oh, okay, so"), the
    # duration-vs-dangling case it was chosen over ("okay so"), a genuine short
    # complete bid ("Stop."), and an empty partial (must not be penalised for
    # ASR not having caught up yet).
    print("\n\033[1mthe fast-path predicate: word count AND not-dangling\033[0m\n")

    for text, expect, why in (
        ("Stop.", True, "short and complete — the fast path stays armed"),
        ("okay so", False,
         "short but DANGLING — duration alone would have missed this "
         "(measured)"),
        ("Oh, okay, so", False,
         "3 words — the real logged failure; TURN_AWAIT_MAX_WORDS is 2 now"),
        ("", True, "nothing transcribed yet is not evidence of dangling"),
        ("Yes.", True, "a genuine one-word answer, punctuated — stays fast"),
        ("yes, but only the first part, because", False,
         "long AND dangling — both conditions fail"),
    ):
        got = _fast_path_ok(text)
        check(got == expect, f'_fast_path_ok({text!r}) == {expect} — {why}')

    # ---- 2. the floor each state asks for ------------------------------------
    print("\n\033[1mthe floor is not the same number in all three\033[0m\n")

    e, _ = fresh_ears(0.5)
    check(e.floor_frames(floor.LEADING) == learned,
          f"leading uses the learned/configured floor ({learned} frames)")
    check(e.floor_frames(floor.INTERRUPT)
          == CFG.frames_for_ms(CFG.TURN_FLOOR_INTERRUPT_MS),
          f"interrupting uses TURN_FLOOR_INTERRUPT_MS "
          f"({CFG.TURN_FLOOR_INTERRUPT_MS}ms), not the user's conversational rhythm")
    check(e.floor_frames(floor.ANSWERING)
          == CFG.frames_for_ms(CFG.TURN_FLOOR_ANSWER_MS),
          f"answering uses TURN_FLOOR_ANSWER_MS "
          f"({CFG.TURN_FLOOR_ANSWER_MS}ms)")
    check(e.floor_frames(floor.INTERRUPT) < e.floor_frames(floor.LEADING)
          and e.floor_frames(floor.ANSWERING) < e.floor_frames(floor.LEADING),
          "both short floors really are shorter than the conversational one")

    # The extended dangling hold belongs to state 2 alone, and it is bounded
    # now rather than infinite: a
    # multiple of the learned floor, capped well clear of RHYTHM_MAX_FLOOR_MS,
    # so the gate is guaranteed to be asked again rather than suppressed until
    # MAX_UTTERANCE_MS. Whisper renders a barged one-word "wait" without
    # punctuation, which reads dangling — and must stay on the SHORT
    # INTERRUPT/ANSWERING floor, not earn extra patience for it.
    dangling_bound = max(learned, min(
        CFG.frames_for_ms(CFG.END_OF_TURN_INCOMPLETE_MAX_MS),
        int(learned * CFG.END_OF_TURN_INCOMPLETE_FLOOR_MULT)))
    e, _ = fresh_ears(0.5)
    e._partial_snapshot = "wait"
    check(e._end_of_turn_frames(floor.LEADING) == dangling_bound,
          f"a dangling partial gets bounded extra patience while the user leads "
          f"({dangling_bound} frames), not the old unconditional inf")
    check(e._end_of_turn_frames(floor.INTERRUPT)
          == e.floor_frames(floor.INTERRUPT),
          "the same dangling partial is bounded to the SHORT floor when the user "
          "is interrupting — no extra patience there")
    check(e._end_of_turn_frames(floor.ANSWERING)
          == e.floor_frames(floor.ANSWERING),
          "...and when the user is answering a question we asked")

    # CONTINUING: the user's floor, and LEADING's patience for a dangling clause —
    # the same bounded hold, not a longer one. "It should go to the..." read
    # dangling on its own ellipsis and got a flat 900 ms because `busy` put it
    # in INTERRUPT.
    check(e.floor_frames(floor.CONTINUING) == learned,
          f"continuing uses the learned floor ({learned} frames), not the "
          f"flat interrupt one")
    e._partial_snapshot = "It should go to the..."
    check(e._end_of_turn_frames(floor.CONTINUING) == dangling_bound
          and e._end_of_turn_frames(floor.CONTINUING)
          == e._end_of_turn_frames(floor.LEADING),
          "a dangling continuation gets exactly LEADING's bounded hold "
          f"({dangling_bound} frames) — patience, but the same ceiling")
    check(e._end_of_turn_frames(floor.INTERRUPT)
          == e.floor_frames(floor.INTERRUPT),
          "...which the same words priced as an interrupt do not get")

    # `may_shorten`: a partial that reads finished may cut the clock to
    # END_OF_TURN_COMPLETE_FACTOR of the floor. LEADING keeps it re-measurement
    # (early 7.9% wrong vs floor-met 7.3%, see floor.Policy). CONTINUING was
    # the first to lose it (inside the continuation window an early commit is
    # wrong 46% of the time).
    #
    # INTERRUPT and ANSWERING are the interesting pair, and the axis is NOT
    # the state — it is `_floor_accelerate`. All of the 25.7% / 8.8% cut-in
    # evidence was taken on rows where `_fast_path_ok` had
    # already withdrawn the acceleration, and there the whole learned floor is
    # right. While the acceleration is still in force something IS re-reading
    # the words every frame, and cutting the clock there is the only thing
    # that makes a barge-in fast: leave it off and INTERRUPT waits 900 ms
    # against LEADING's 754, which inverts the state's whole purpose.
    #
    # So both cases are asserted, each with the partial shape that would
    # actually produce it live — the loop below used to set a six-word partial
    # and leave `_floor_accelerate` at its constructor default, which is a
    # combination production cannot reach.
    short_done = "Okay."          # ≤ TURN_AWAIT_MAX_WORDS, reads done
    done_text = "But this is fundamentally wrong, right?"   # 6 words: withdrawn
    for st in (floor.LEADING, floor.INTERRUPT, floor.ANSWERING, floor.CONTINUING):
        for accelerate in (True, False):
            e, _ = fresh_ears(0.5)
            e._floor_accelerate = accelerate
            e._partial_snapshot = short_done if accelerate else done_text
            need = e._end_of_turn_frames(st)
            base = e.floor_frames(st)
            pol = floor.policy(st, accelerate=accelerate)
            how = "accelerated" if accelerate else "withdrawn"
            if pol.may_shorten:
                check(need == max(1.0, base * CFG.END_OF_TURN_COMPLETE_FACTOR),
                      f"{st}/{how}: a finished-looking partial still fires "
                      f"early ({need:.0f} of {base} frames)")
            else:
                check(need == base,
                      f"{st}/{how}: a finished-looking partial waits the "
                      f"whole floor ({need:.0f} == {base} frames) — the words "
                      f"may hold the clock, never cut it")
    check(all(floor.policy(s, accelerate=True).may_shorten
              for s in (floor.INTERRUPT, floor.ANSWERING))
          and not any(floor.policy(s, accelerate=False).may_shorten
                      for s in (floor.INTERRUPT, floor.ANSWERING)),
          "may_shorten follows the acceleration in INTERRUPT and ANSWERING — "
          "the words may shorten the clock only where something is still "
          "re-reading the words")
    check(all(floor.policy(floor.LEADING, accelerate=a).may_shorten
              for a in (True, False))
          and not any(floor.policy(floor.CONTINUING, accelerate=a).may_shorten
                      for a in (True, False)),
          "…while LEADING keeps it and CONTINUING never has it, either way — "
          "neither state has an acceleration to withdraw")

    # ---- 3. the veto is off in states 1 and 3 --------------------------------
    print("\n\033[1mthe hold — a fragment means the opposite thing "
          "over our voice\033[0m\n")

    pause = CFG.frames_for_ms(600)

    # Replay: the three logged probabilities, in the state they were said in.
    for p in (0.0064, 0.4028, 0.0157):
        e, fake = fresh_ears(p, busy=True)
        committed = e._prosody_gate(pause, mv + 1, mv, floor.INTERRUPT)
        check(committed is True and fake.asks == 0,
              f'"hello?" at p={p} over our reply — commits, model not asked')

    e, fake = fresh_ears(0.0064, busy=True)
    for i in range(5):
        e._prosody_gate(pause, mv + 1, mv, floor.INTERRUPT)
    check(e._veto_streak == 0 and fake.asks == 0,
          "five pauses of an interruption never accumulate a veto streak")

    for p in (0.0064, 0.4028):
        e, fake = fresh_ears(p, awaiting=True)
        committed = e._prosody_gate(pause, mv + 1, mv, floor.ANSWERING)
        check(committed is True and fake.asks == 0,
              f'"yes" at p={p} answering our question — commits, not asked')

    # ...and it is still fully armed in state 2, which is the whole point.
    e, fake = fresh_ears(0.0064)
    check(e._prosody_gate(pause, mv + 1, mv, floor.LEADING) is False
          and fake.asks == 1,
          "the same p=0.0064 while the user LEADS still vetoes — the asymmetry")

    # ...and in state 4. A fragment can end with no gate row at all because
    # `busy` put it here with the veto off.
    e, fake = fresh_ears(0.0064, busy=True)
    check(e._prosody_gate(pause, mv + 1, mv, floor.CONTINUING) is False
          and fake.asks == 1
          and not any(r[0] == "skip" for r in fake.rows),
          "the same p=0.0064 while the user is CONTINUING over us — asked, vetoed, "
          "and no `skip` row: the model is back on for the rest of the user's "
          "sentence")

    # asked AND nothing was written down — the whole turn log carried exactly
    # one value of `state` across every
    # whole turn log and found `state` carrying exactly one value across every
    # row that names one, `"leading"`, because this was the only permissive
    # return in `_prosody_gate` with no log call: it accounts for 64% of
    # accepted utterances and 74-80% of every cut-off in the log, and none of
    # it could be measured. It now writes a `skip` row.
    print("\n\033[1mthe silent commit is no longer silent\033[0m\n")

    e, fake = fresh_ears(0.0064, busy=True)
    committed = e._prosody_gate(pause, mv + 1, mv, floor.INTERRUPT)
    check(committed is True and fake.asks == 0,
          "unchanged: a real interrupt still commits without asking")
    check(fake.rows and fake.rows[-1] == ("skip", {
              "reason": "policy", "state": floor.INTERRUPT,
              "floor_src": "fast",
              "silence_ms": pause * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE,
              "floor_ms": e.rhythm.floor_ms,
              "voiced_ms": (mv + 1) * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE,
              "words": 0}),
          f"...but now it writes exactly one `skip` row naming why "
          f"(got {fake.rows[-1] if fake.rows else None})")

    e, fake = fresh_ears(0.0064, awaiting=True)
    e._partial_snapshot = "Yes."
    committed = e._prosody_gate(pause, mv + 1, mv, floor.ANSWERING)
    check(committed is True
          and fake.rows[-1][0] == "skip"
          and fake.rows[-1][1]["state"] == floor.ANSWERING
          and fake.rows[-1][1]["words"] == 1,
          "ANSWERING logs the same way, with the live partial's word count")

    # LEADING never took this path and still doesn't: the veto is on, so
    # there is a real ask (and a commit/veto row from it), never a `skip`.
    e, fake = fresh_ears(0.95)
    e._prosody_gate(pause, mv + 1, mv, floor.LEADING)
    check(not any(r[0] == "skip" for r in fake.rows),
          "LEADING is asked, not skipped — no skip row here")

    # ---- 4. the coin flip ----------------------------------------------------
    print("\n\033[1mthe coin flip — two narrow margins must not "
          "multiply\033[0m\n")

    full = CFG.frames_for_ms(1200)
    short = int(full * CFG.END_OF_TURN_COMPLETE_FACTOR)

    check(floor.commit_threshold(floor_met=True, recent_veto=False)
          == CFG.SMART_TURN_EAGERNESS,
          f"floor met — the bar is SMART_TURN_EAGERNESS "
          f"({CFG.SMART_TURN_EAGERNESS})")
    check(floor.commit_threshold(floor_met=False, recent_veto=False)
          == CFG.SMART_TURN_EAGERNESS_EARLY,
          f"clock shortened by the words — the bar rises to "
          f"{CFG.SMART_TURN_EAGERNESS_EARLY}")
    check(floor.commit_threshold(floor_met=False, recent_veto=False)
          > floor.commit_threshold(floor_met=True, recent_veto=False),
          "overruling the clock costs more than confirming it")
    check(floor.commit_threshold(floor_met=True, recent_veto=True)
          >= CFG.SMART_TURN_EAGERNESS_EARLY,
          "a confident recent veto raises the bar even on a full floor")

    # The logged failure, replayed: p=0.5098 on a shortened clock.
    e, fake = fresh_ears(0.5098)
    check(e._prosody_gate(short, mv + 1, mv, floor.LEADING) is False,
          "p=0.5098 on the shortened clock now VETOES (it committed, 08-19)")
    check(fake.rows and fake.rows[-1][1].get("early") is True,
          "...and the row says `early`, so the next investigation can see it")

    # The same score with the full floor already satisfied is still refused —
    # 0.51 is below both bars — but a healthy score is not.
    e, _ = fresh_ears(0.95)
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is True,
          "p=0.95 with the floor met — commits, as it always did")
    e, _ = fresh_ears(0.95)
    check(e._prosody_gate(short, mv + 1, mv, floor.LEADING) is True,
          f"p=0.95 clears the raised early bar too")
    e, _ = fresh_ears(0.85)
    check(e._prosody_gate(short, mv + 1, mv, floor.LEADING) is False,
          "p=0.85 does NOT — a shortened clock wants the dense end of the "
          "distribution")
    e, _ = fresh_ears(0.85)
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is True,
          "...but the same 0.85 commits once the full floor is met")

    # ---- 4b. the early veto must not latch past the floor --------------------
    # The defect the log read found: an early veto used to hold for the whole
    # rest of the pause, so "no" at 0.6× the floor meant "wait for the wall at 3× it", a
    # measured median 2543 ms. It must mean "wait for the floor and ask again".
    print("\n\033[1mthe early veto costs the floor, not the wall\033[0m\n")

    # p=0.85: below the early bar (0.92), above the ordinary one (0.80). The
    # exact band the latch used to send to the wall.
    e, fake = fresh_ears(0.85)
    check(e._prosody_gate(short, mv + 1, mv, floor.LEADING) is False
          and fake.asks == 1,
          "0.85 on the shortened clock — vetoed early, as it must be")
    dragging = [e._prosody_gate(run, mv + 1, mv, floor.LEADING)
                for run in range(short + 1, full)]
    check(not any(dragging) and fake.asks == 1,
          f"every frame from {short + 1} to {full - 1} is still the same "
          f"shortened-clock question — held, and not re-asked ({fake.asks})")
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is True
          and fake.asks == 2,
          "the floor arrives — ONE more ask, at SMART_TURN_EAGERNESS, and it "
          "commits")
    check(fake.rows[-1][0] == "commit"
          and fake.rows[-1][1].get("reask") is True
          and fake.rows[-1][1].get("early") is False
          and fake.rows[-1][1].get("eagerness") == CFG.SMART_TURN_EAGERNESS,
          "...and the row says reask, not early, at the ordinary bar")

    # A wall, once, is still where a pause goes when BOTH asks refuse it.
    e, fake = fresh_ears(0.5)
    wall = max(CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS),
               int(e.floor_frames(floor.LEADING) * CFG.SMART_TURN_WALL_FLOORS))
    check(e._prosody_gate(short, mv + 1, mv, floor.LEADING) is False,
          "0.50 early — vetoed")
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is False
          and fake.asks == 2,
          "...re-asked at the floor, and 0.50 is below 0.80 too — still held")
    check(e._prosody_gate(full + 1, mv + 1, mv, floor.LEADING) is False
          and fake.asks == 2,
          "the second refusal DOES latch — there is no third question to ask")
    check(e._prosody_gate(wall, mv + 1, mv, floor.LEADING) is True
          and fake.asks == 2,
          "the wall is still the backstop, and still reaches it unasked")

    # An ask that had the floor under it from the start has nothing to re-ask.
    e, fake = fresh_ears(0.5)
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is False,
          "a pause first seen AT the floor is judged once, at 0.80")
    for run in (full + 1, full + 5, full + 20):
        e._prosody_gate(run, mv + 1, mv, floor.LEADING)
    check(fake.asks == 1,
          f"...and never re-asked — the clock was never shortened, so "
          f"there is no second question ({fake.asks} ask)")

    # Two asks about one pause is the ceiling, not a step toward polling.
    e, fake = fresh_ears(0.1)
    for run in range(short, wall):
        e._prosody_gate(run, mv + 1, mv, floor.LEADING)
    check(fake.asks == 2,
          f"{wall - short} frames of one held pause cost exactly 2 inferences "
          f"(got {fake.asks})")

    # ---- 5. hysteresis -------------------------------------------------------
    print("\n\033[1mhysteresis — 0.0164 then 0.5098, 2.4s apart\033[0m\n")

    e, fake = fresh_ears(0.0164)
    e._prosody_gate(full, mv + 1, mv, floor.LEADING)         # confident veto
    check(e._confident_veto_at > 0, "a confident veto is remembered")
    fake.prob = 0.5098
    e._rearm_pause_ask()                              # the user spoke again
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is False,
          "0.0164 → 0.5098 seconds later is noise, not news — still held")
    check(fake.rows[-1][1].get("hysteresis") is True,
          "...and the row says so")

    # ...and it must not be bypassed by the floor re-ask, which is the newest
    # way to get a second sample of the same pause seconds after the first.
    # The re-ask's ordinary bar is 0.80; a confident early veto puts it back at
    # SMART_TURN_EAGERNESS_EARLY, so 0.0164 → 0.5098 is still noise, not news.
    e, fake = fresh_ears(0.0164)
    check(e._prosody_gate(short, mv + 1, mv, floor.LEADING) is False,
          "a confident early veto (0.0164) on the shortened clock")
    fake.prob = 0.5098
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is False
          and fake.asks == 2,
          "the floor re-ask happens — 0.5098 does not clear the raised bar")
    check(fake.rows[-1][1].get("hysteresis") is True
          and fake.rows[-1][1].get("eagerness")
          == CFG.SMART_TURN_EAGERNESS_EARLY,
          "...the re-ask row carries the hysteresis and the bar it raised to")

    # The same re-ask WITHOUT a confident first veto does get the ordinary bar
    # — otherwise the hysteresis would be a permanent 0.92 and the fix inert.
    e, fake = fresh_ears(0.45)
    e._prosody_gate(short, mv + 1, mv, floor.LEADING)     # unconfident veto
    fake.prob = 0.85
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is True
          and fake.rows[-1][1].get("eagerness") == CFG.SMART_TURN_EAGERNESS,
          "an UNCONFIDENT early veto leaves the re-ask at 0.80; 0.85 lands")

    # A veto that was NOT confident does not arm it.
    e, fake = fresh_ears(0.45)
    e._prosody_gate(full, mv + 1, mv, floor.LEADING)
    check(e._confident_veto_at == 0.0,
          "an unconfident veto (0.45) is not treated as evidence")

    # The memory is per-utterance.
    e, fake = fresh_ears(0.0164)
    e._prosody_gate(full, mv + 1, mv, floor.LEADING)
    e._reset_turn_gate()
    check(e._confident_veto_at == 0.0 and e._first_veto_at == 0.0
          and e._veto_streak == 0 and e._asked_this_pause is False,
          "a new utterance starts the gate's memory empty")

    # ---- 6. no hold is unbounded --------------------------------------------
    print("\n\033[1mthree bounds, and the one the 22-second hold slipped "
          "between\033[0m\n")

    # The cap and the wall, unchanged, on the state that still has a veto.
    e, fake = fresh_ears(0.0)
    for _ in range(CFG.SMART_TURN_VETO_CAP):
        e._prosody_gate(full, mv + 1, mv, floor.LEADING)
        e._rearm_pause_ask()
    asks = fake.asks
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is True
          and fake.asks == asks,
          f"the veto cap ({CFG.SMART_TURN_VETO_CAP}) still stands the gate "
          f"down")

    # ...and it counts PAUSES held, not inferences spent. A pause vetoed early
    # and again at the floor is one turn the model held; letting the re-ask
    # increment would quietly turn a cap of 3 into a cap of 1.5 and stand the
    # gate down a whole pause sooner, which is the commit-over-the user direction.
    e, fake = fresh_ears(0.0)
    for _ in range(CFG.SMART_TURN_VETO_CAP - 1):
        e._prosody_gate(short, mv + 1, mv, floor.LEADING)      # early veto
        e._prosody_gate(full, mv + 1, mv, floor.LEADING)       # floor re-ask
        e._rearm_pause_ask()                                   # the user spoke again
    check(fake.asks == 2 * (CFG.SMART_TURN_VETO_CAP - 1)
          and e._veto_streak == CFG.SMART_TURN_VETO_CAP - 1,
          f"{CFG.SMART_TURN_VETO_CAP - 1} pauses asked twice each = "
          f"{fake.asks} inferences but a streak of {e._veto_streak}")
    check(e._prosody_gate(short, mv + 1, mv, floor.LEADING) is False,
          "...so the cap has not fired yet, and the next pause still gets a "
          "real ask")

    e, fake = fresh_ears(0.0)
    e._prosody_gate(full, mv + 1, mv, floor.LEADING)
    wall = max(CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS),
               int(e.floor_frames(floor.LEADING) * CFG.SMART_TURN_WALL_FLOORS))
    check(e._prosody_gate(wall, mv + 1, mv, floor.LEADING) is True,
          "the wall still commits over a standing veto")

    # The hold wall: vetoes spread across separate pauses satisfy neither of
    # the above (the wall measures ONE silence; the cap has no clock).
    e, fake = fresh_ears(0.0)
    e._prosody_gate(full, mv + 1, mv, floor.LEADING)
    e._first_veto_at = clock.now() - (CFG.SMART_TURN_HOLD_MS / 1000) - 0.1
    e._rearm_pause_ask()
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is True,
          f"{CFG.SMART_TURN_HOLD_MS}ms since the first veto — the gate stands "
          f"down however the vetoes were spread")
    check(any(r[0] == "hold-wall" for r in fake.rows),
          "...and writes a `hold-wall` row, so it is visible in the log")

    e, fake = fresh_ears(0.0)
    e._prosody_gate(full, mv + 1, mv, floor.LEADING)
    e._rearm_pause_ask()
    check(e._prosody_gate(full, mv + 1, mv, floor.LEADING) is False,
          "a hold well inside the budget is untouched by it")

    # Every row carries the state, which is what was missing.
    check(all("state" in r[1] for r in fake.rows),
          "every turn-log row names the floor state it was decided in")

    # ---- 7. "yes" stops being a nod -----------------------------------------
    #
    # The second bug of the evening, and a different one: barge.BACKCHANNEL
    # contains yes / ok / okay / right / sure / fine, so an approval said over
    # the tail of the question we had just asked was classified as a nod and
    # discarded. No word list can fix it — the word really is the same — so
    # the caller has to bring what it said.
    print("\n\033[1m\"yes\" is a nod, a hesitation, or an answer — and only "
          "we know which\033[0m\n")

    from vori import barge                                   # noqa: E402

    for word in ("yes", "ok", "okay", "right", "sure", "fine", "go on"):
        was = barge.classify(word, awaiting_answer=False)
        now = barge.classify(word, awaiting_answer=True)
        check(was == "backchannel" and now == "speech",
              f'"{word}" — a nod normally, the answer while we wait')

    check(barge.classify("yeah but hang on", awaiting_answer=False) == "speech",
          "a real objection was never a backchannel either way")
    check(barge.classify("", awaiting_answer=True) == "noise",
          "an empty window is still noise, flag or no flag")
    check(barge.classify("yes", is_echo=True, awaiting_answer=True) == "echo",
          "our own voice coming back is still echo — the flag does not "
          "outrank it")

    # ---- 8. the four rules that arm it --------------------------------------
    print("\n\033[1march on the text, live on the mouth, gone by the fourth "
          "word\033[0m\n")

    import threading                                         # noqa: E402
    from vori.session import VoiceSession                    # noqa: E402

    class FakeMouth:
        is_speaking = False

        def delivery_fault(self) -> str:
            return ""

    with tempfile.TemporaryDirectory() as tmp:
        s = VoiceSession.__new__(VoiceSession)               # no audio, no CLI
        s._pending_consent = None
        s._await_candidate = s._await_heard = False
        s.mouth = FakeMouth()
        s._turn_active = threading.Event()
        s._transcript_path = os.path.join(tmp, "transcript.md")
        s._recent_spoken = []
        s._barge_unsure = False
        s._last_backchannel_at = 0.0    # the §4.4 repeat counter; not this test's

        # Rule 1 — the text. A question mark, not a marker the model has to
        # remember to emit.
        check(s._awaiting_answer() is False, "nothing said — not awaiting")
        s._arm_await("I've rebased and force-pushed the branch.".rstrip()
                     .endswith("?"))
        check(s._awaiting_answer() is False, "a statement does not arm it")
        s._arm_await("Shall I go ahead?".rstrip().endswith("?"))
        check(s._awaiting_answer() is True, "a question mark arms it")
        s._arm_await("So what's your thinking?".rstrip().endswith("?"))
        check(s._awaiting_answer() is True,
              "an OPEN question arms it too — we are waiting either way")

        # Rule 2 — the mouth, not the model. The reply is generated ten or
        # fifteen seconds before it finishes being spoken.
        s._arm_await(True)
        s.mouth.is_speaking = True
        check(s._awaiting_answer() is False,
              "still speaking it — not live, the user has not heard the question")
        s._turn_active.set()
        s.mouth.is_speaking = False
        check(s._awaiting_answer() is False,
              "still generating — the turn may yet say more")
        s._turn_active.clear()
        check(s._awaiting_answer() is True, "mouth quiet, turn done — live")

        # ...and once heard, it stays heard. The barge path is only reachable
        # while we ARE making noise, so a flag that died the moment we spoke
        # again would never be live where it is needed most.
        s.mouth.is_speaking = True
        check(s._awaiting_answer() is True,
              "a banked line spoken into the gap does not un-ask the question")
        s.mouth.is_speaking = False

        # ...and it really does reach the barge classifier.
        check(s._classify_barge("yes") == "speech",
              "the session hands the flag to the barge classifier")
        s._arm_await(False)
        check(s._classify_barge("yes") == "backchannel",
              "...and with nothing standing, 'yes' is a nod again")

        # Rule 4 — the user's turn ends the waiting, answer or not.
        s._arm_await(True)
        s._turn_active.clear()
        s._awaiting_answer()                                 # latch it live
        s._arm_await(False)
        check(s._awaiting_answer() is False, "the user's turn clears it")

        # ...as does the next thing we say.
        s._arm_await(True)
        s._awaiting_answer()
        s._arm_await("Right, doing that now.".rstrip().endswith("?"))
        check(s._awaiting_answer() is False,
              "speaking again clears it — the LAST thing said is what stands")

        # A parked permission ask arms it whatever the wording, and has no
        # clock: the tool call waits all night.
        s._arm_await(False)
        s._pending_consent = ("", "push to main")
        s._await_heard = False
        check(s._awaiting_answer() is True,
              "an armed permission ask counts however the question is worded")
        s._pending_consent = None
        check(s._awaiting_answer() is False, "...and stops when it resolves")

        # A rendered `choice` / `permission` component is a question by
        # construction, whatever the spoken line ended with.
        s._arm_await(False)
        s.ui = None
        try:
            s._render_component({"type": "choice", "question": "which?"})
        except Exception:
            pass                    # rendering needs a UI; the arming does not
        check(s._await_candidate is True,
              "a `choice` component arms it even before it draws")

    # Rule 3 — re-asked against the growing partial, and now TWO conditions
    # instead of one: word count AND `endpoint_state`. This is the clause
    # that stops the whole thing being a hair trigger, and both states run
    # the identical test now: "Oh, okay, so" is
    # three words, said over a live reply, and the old INTERRUPT had no
    # withdrawal clause at all, so it rode the flat 900ms floor to a cut-off
    # while ANSWERING's word-only clause (>3) would miss it too, by
    # one word. TURN_AWAIT_MAX_WORDS is 2 now, and a bare word count is not
    # enough on its own either — a DURATION term failed on the data, so
    # `endpoint_state` is used instead.
    # What the clause withdraws is the ACCELERATION, not the state. It used to
    # return LEADING, which re-arms the prosody veto, and the veto fired on a
    # long sentence said over a live reply and made the user hold for seconds
    # of
    # silence before the turn was allowed to end. The state stays what it is;
    # only the flat floor goes.
    for label, mk in (
        ("ANSWERING", lambda: fresh_ears(0.5, awaiting=True)[0]),
        ("INTERRUPT", lambda: fresh_ears(0.5, busy=True)[0]),
    ):
        accel = floor.ANSWERING if label == "ANSWERING" else floor.INTERRUPT
        e = mk()
        for partial, fast in (
            ("", False),                       # nothing transcribed yet — not evidence
            ("Stop.", True),                   # short AND complete — the fast path
            ("okay so", False),                # short but DANGLING — the duration case
            ("Oh, okay, so", False),           # 3 words — the real logged failure
            ("Yes, do it.", False),            # 3 words, complete — count alone still bites
            ("yes but only the first", False),  # long AND dangling
        ):
            e._partial_snapshot = partial
            got = e.turn_floor_state(False)
            check(got == accel and e._floor_accelerate is fast,
                  f'{label}: "{partial or "(nothing yet)"}" → {got}, '
                  f'{"flat" if fast else "learned"} floor '
                  f'({len(partial.split())} words)')
            check(floor.policy(got, accelerate=e._floor_accelerate).veto is False,
                  f'{label}: ...and the veto stays off either way — nothing '
                  f'can hold this turn open, it can only start later')

    e, _ = fresh_ears(0.5, awaiting=True)
    e._partial_snapshot = "yes, but only the first part, because"
    dangling_bound = max(learned, min(
        CFG.frames_for_ms(CFG.END_OF_TURN_INCOMPLETE_MAX_MS),
        int(learned * CFG.END_OF_TURN_INCOMPLETE_FLOOR_MULT)))
    check(e._end_of_turn_frames(floor.LEADING) == dangling_bound,
          "while the user LEADS, an answer that trails off still gets the bounded "
          "extra patience — nothing there can cut the user off mid-thought, and "
          "nothing hangs forever either")
    check(e._end_of_turn_frames(e.turn_floor_state(False)) == learned,
          "...but the same words said in answer to a question we asked get "
          "the user's learned floor and no dangling hold: that is the trade "
          "the gate makes, and `_await_continuation` is what "
          "catches it if the words really were unfinished")

    # ---- 8c. the empty partial: learned floor, not LEADING -------------------
    #
    # The accelerated 500/900ms floor was expiring
    # before the rolling ASR tail ever published a first word, so the
    # withdrawal clause above (8b) was being asked a question it had no
    # evidence to answer on almost every accelerated pause — 89 of 93 logged
    # `skip` rows carried zero words. The fix is `floor.policy(...,
    # accelerate=False)`: stay in INTERRUPT/ANSWERING (never LEADING — that
    # re-arms the prosody veto and is what produced the 22-second hold) but
    # fall back to the learned floor until a word actually arrives.
    print("\n\033[1man empty partial: the model stays out, the clock does not "
          "shorten\033[0m\n")

    for label, mk, accel, fast_ms in (
        ("ANSWERING", lambda: fresh_ears(0.5, awaiting=True), floor.ANSWERING,
         CFG.TURN_FLOOR_ANSWER_MS),
        ("INTERRUPT", lambda: fresh_ears(0.5, busy=True), floor.INTERRUPT,
         CFG.TURN_FLOOR_INTERRUPT_MS),
    ):
        # Empty partial: state stays accelerated in NAME, but the floor
        # withdraws to the learned one, and the model stays off either way.
        e, fake = mk()
        e._partial_snapshot = ""
        state = e.turn_floor_state(False)
        check(state == accel,
              f"{label}: empty partial keeps the state {accel}, not LEADING "
              f"(got {state})")
        check(e._floor_accelerate is False,
              f"{label}: empty partial withdraws the acceleration flag")
        check(e.floor_frames(state) == learned,
              f"{label}: empty partial uses the learned floor "
              f"({learned} frames), not the flat {fast_ms}ms one "
              f"(got {e.floor_frames(state)})")
        pol = floor.policy(state, accelerate=e._floor_accelerate)
        check(pol.veto is False and pol.bounded_hold is True,
              f"{label}: veto stays off and the hold stays bounded — a hang "
              f"is structurally impossible, it only starts later")
        committed = e._prosody_gate(learned, mv + 1, mv, state)
        check(committed is True and fake.asks == 0,
              f"{label}: still skips the model, exactly as the accelerated "
              f"floor always did")
        check(fake.rows[-1][0] == "skip"
              and fake.rows[-1][1]["floor_src"] == "learned",
              f"{label}: the skip row says `floor_src: learned`, "
              f"distinguishing it from the ordinary accelerated skip "
              f"(got {fake.rows[-1] if fake.rows else None})")

        # A short, complete, non-empty partial: unaffected, still the fast
        # floor — `_fast_path_ok` runs exactly as it did before this change.
        e2, fake2 = mk()
        e2._partial_snapshot = "Stop."
        state2 = e2.turn_floor_state(False)
        check(state2 == accel, f"{label}: a real short bid still accelerates")
        check(e2._floor_accelerate is True,
              f"{label}: a non-empty partial leaves acceleration armed")
        check(e2.floor_frames(state2) == CFG.frames_for_ms(fast_ms),
              f"{label}: the fast floor ({fast_ms}ms) still applies once "
              f"there are words")
        committed2 = e2._prosody_gate(
            CFG.frames_for_ms(fast_ms), mv + 1, mv, state2)
        check(committed2 is True
              and fake2.rows[-1][1]["floor_src"] == "fast",
              f"{label}: ...and its skip row says `floor_src: fast`")

        # Over TURN_AWAIT_MAX_WORDS: the same withdrawal, from the other
        # branch. The two agree — both keep the state and
        # drop to the learned floor — which is the whole of.
        e3, fake3 = mk()
        e3._partial_snapshot = "Oh, okay, so"
        state3 = e3.turn_floor_state(False)
        check(state3 == accel and e3._floor_accelerate is False,
              f"{label}: a long partial withdraws the acceleration and keeps "
              f"the state (got {state3})")
        check(e3.floor_frames(state3) == learned,
              f"{label}: ...and lands on the learned floor, not the flat one")
        check(e3._prosody_gate(learned, mv + 1, mv, state3) is True
              and fake3.asks == 0
              and fake3.rows[-1][1]["floor_src"] == "learned",
              f"{label}: ...with the model still out of it — this is the "
              f"row that never existed in 11 023 log rows")

    # ---- 9. the phrase nobody said ----------------------------------------
    # Whisper is trained on YouTube captions and completes the genre into
    # silence. Almost every utterance arrived with "Thank you."
    # appended, though nobody said it. The whole-utterance filter
    # cannot see it once it is stuck to real speech, and the partial it
    # corrupts is read by `_end_of_turn_frames` on every frame of every pause.
    print("\n\033[1mthe phrase the user never said, off the tail of the ones the user "
          "did\033[0m\n")

    from vori import asr_artifacts, endpoint                 # noqa: E402

    for raw, want in (
        ("So I think that is the max we can push. Thank you.",
         "So I think that is the max we can push."),
        ("and I think that is the max we can push. Thank you",
         "and I think that is the max we can push."),
        ("Right, do the rebase. Thank you. Thank you.", "Right, do the rebase."),
        ("Fix the auth router. Thanks for watching!", "Fix the auth router."),
        ("run the tests. Bye.", "run the tests."),
        ("do the thing. You’re welcome.", "do the thing."),
        ("hold off on that. Please subscribe.", "hold off on that."),
    ):
        got = asr_artifacts.strip_hallucinated_tail(raw)
        check(got == want, f"{raw!r} → {got!r}")

    # The terminating full stop SURVIVES. Without this the fix would trade one
    # distortion of the endpoint gate for its mirror image.
    check(asr_artifacts.strip_hallucinated_tail(
        "we should ship it. Thank you.").endswith("."),
        "the sentence's own full stop is kept — it is the completeness signal")

    # The ambiguous entries are whole-utterance only. Stripping "so" off a tail
    # would destroy the single token that buys the user the unbounded hold.
    for keep in ("okay so the second coat goes on, so",
                 "let me think about that, so",
                 "run it and tell me, okay",
                 "the thing I mentioned to you",
                 "yeah okay"):
        check(asr_artifacts.strip_hallucinated_tail(keep) == keep,
              f"{keep!r} — untouched, these are words the user says")

    check(endpoint.endpoint_state("okay so the second coat goes on, so")
          == "dangling",
          "...and a trailing 'so' still reads as mid-thought afterwards")

    # A word in the middle of a sentence is a word the user said.
    for keep in ("Subscribe to the newsletter feature",
                 "thank you notes are the last thing on the list"):
        check(asr_artifacts.strip_hallucinated_tail(keep) == keep,
              f"{keep!r} — mid-sentence, not a tail")

    # The whole-utterance path is untouched and still rejects wholesale.
    for dead in ("Thank you.", "so", "okay.", "you", "Thanks for watching!",
                 "Bye. Thank you.", "."):
        check(asr_artifacts.clean(dead) is None,
              f"{dead!r} alone — still rejected wholesale")

    check(asr_artifacts.clean("So I think that's it. Thank you.")
          == "So I think that's it.",
          "clean() = reject the whole, then strip the tail")

    # THE POINT OF THE CHANGE: what the artifact was doing to the gate.
    unfinished = "so the thing I actually want to do here is"
    check(endpoint.endpoint_state(unfinished) == "dangling",
          "a genuinely unfinished partial reads dangling")
    check(endpoint.endpoint_state(unfinished + " Thank you.") == "done",
          "...and reads DONE once Whisper appends the artifact — the bug")

    e, _ = fresh_ears(0.5)
    e._partial_snapshot = asr_artifacts.strip_hallucinated_tail(
        unfinished + " Thank you.")
    check(e._end_of_turn_frames(floor.LEADING) == dangling_bound,
          "stripped first, the gate still grants the bounded extra patience "
          "(not the old unconditional inf, and not the ordinary floor either)")
    e._partial_snapshot = unfinished + " Thank you."
    check(e._end_of_turn_frames(floor.LEADING) < CFG.frames_for_ms(1200),
          "...unstripped, it fires EARLY — the compounding this feeds")

    # ---- 10. the floor cannot run away --------------------------------------
    print("\n\033[1mthe floor: a ceiling, a speed limit, and a sane "
          "start\033[0m\n")

    CFG.RHYTHM = True
    with tempfile.TemporaryDirectory() as tmp:
        prior = os.path.join(tmp, "rhythm.json")

        def long_sample(ms: float) -> rhythm.Sample:
            return rhythm.Sample(gaps_ms=[ms] * 6, voiced_ms=3000, total_ms=6000)

        r = rhythm.Rhythm(prior_path=prior)
        start = r.floor_ms
        r.accept(r.offer(long_sample(4000)))
        rise = r.floor_ms - start
        check(rise <= CFG.RHYTHM_MAX_RISE_MS + 1e-6,
              f"one utterance of 4s pauses raises the floor by at most "
              f"{CFG.RHYTHM_MAX_RISE_MS}ms (got {rise:.1f})")

        # ...and an entire evening of them cannot get past the ceiling.
        for _ in range(200):
            r.accept(r.offer(long_sample(4000)))
        check(r.floor_ms <= CFG.RHYTHM_MAX_FLOOR_MS,
              f"200 slow utterances stop at the ceiling "
              f"({CFG.RHYTHM_MAX_FLOOR_MS}ms, got {r.floor_ms:.0f})")
        check(r.floor_ms >= CFG.RHYTHM_MAX_FLOOR_MS - 1,
              "...and do reach it, so the cap is a limit and not a wall")

        # Falling is deliberately NOT rate-limited: too short announces
        # itself (the user gets cut off, penalise fires), too long is paid silently
        # on every turn. Measured as the biggest SINGLE step down once the user
        # starts talking quickly again — the rolling window has to turn over
        # before the target moves at all, which is the estimate working, not
        # a limit.
        fast = rhythm.Sample(gaps_ms=[120] * 6, voiced_ms=3000, total_ms=6000)
        ceiling, biggest_drop = r.floor_ms, 0.0
        for _ in range(CFG.RHYTHM_WINDOW + 2):
            before = r.floor_ms
            r.accept(r.offer(fast))
            biggest_drop = max(biggest_drop, before - r.floor_ms)
        check(biggest_drop > CFG.RHYTHM_MAX_RISE_MS,
              f"the floor may FALL faster than it rises — one step dropped "
              f"{biggest_drop:.0f}ms against a {CFG.RHYTHM_MAX_RISE_MS}ms "
              f"rise limit")
        check(ceiling - r.floor_ms > 500,
              f"...so a pinned floor recovers within one window "
              f"({ceiling:.0f} → {r.floor_ms:.0f} over "
              f"{CFG.RHYTHM_WINDOW + 2} utterances)")

        # A cut-off is evidence, not drift, so it is exempt from the limit.
        r2 = rhythm.Rhythm(prior_path=prior)
        before = r2.floor_ms
        r2.penalise()
        check(r2.floor_ms - before > CFG.RHYTHM_MAX_RISE_MS,
              "penalise() is exempt — being cut off must move fast")
        check(r2.floor_ms <= CFG.RHYTHM_MAX_FLOOR_MS,
              "...but not past the ceiling")

        # The session-start sanity check: the last session's drift is not this one's
        # opening position. 1763.8 stands for a value that has drifted well
        # above the baseline.
        with open(prior, "w") as fh:
            fh.write('{"floor_ms": 1763.8}')
        r3 = rhythm.Rhythm(prior_path=prior)
        check(r3.floor_ms <= CFG.RHYTHM_MAX_START_MS,
              f"a drifted prior (1763.8ms) starts the session at "
              f"{CFG.RHYTHM_MAX_START_MS}ms, not where it drifted to "
              f"(got {r3.floor_ms:.0f})")

        with open(prior, "w") as fh:
            fh.write('{"floor_ms": 1100.0}')
        r4 = rhythm.Rhythm(prior_path=prior)
        check(abs(r4.floor_ms - 1100.0) < 1e-6,
              "a sane prior is carried forward untouched")

        with open(prior, "w") as fh:
            fh.write("not json at all")
        r5 = rhythm.Rhythm(prior_path=prior)
        check(r5.floor_ms == float(CFG.END_OF_TURN_SILENCE_MS),
              "an unreadable prior is a first session, not an error")

    # ---- 11. the cutoff row learns which path wrote it -----------------------
    # A `cutoff` row used to be
    # `{"ts":…, "outcome":"cutoff"}` and nothing else, so attributing one to
    # the gate that ended the preceding turn was adjacency, not a join. Two
    # independent call sites write it — `_note_for_interruption` (reached via
    # `_on_barge_in` or `_preempt_turn`) and `_await_continuation`'s "the user
    # carried on" branch — and both now say which, plus how long since the
    # last turn.
    print("\n\033[1mthe cutoff row: which path, and how long since the last "
          "turn\033[0m\n")

    from types import SimpleNamespace                        # noqa: E402
    from vori.session import VoiceSession                     # noqa: E402

    class FakeRhythm:
        def __init__(self):
            self.penalties = []
            self.rejects = []

        def penalise(self, token=0):
            self.penalties.append(token)

        def reject(self, token=0):
            self.rejects.append(token)

    class FakeCutoffLog:
        def __init__(self):
            self.rows = []

        def log(self, outcome, **fields):
            self.rows.append((outcome, fields))

    def fake_session(last_turn_age_s: float) -> VoiceSession:
        s = VoiceSession.__new__(VoiceSession)
        s.ears = SimpleNamespace(rhythm=FakeRhythm(), turn_model=FakeCutoffLog(), submit_owner_embed=lambda voice: None)
        s._last_cutoff_at = 0.0
        s._last_turn_at = clock.now() - last_turn_age_s
        return s

    s = fake_session(2.5)
    s._cutoff_rhythm(path="interruption")
    row = s.ears.turn_model.rows[-1]
    check(row[0] == "cutoff" and row[1].get("path") == "interruption",
          f"`_note_for_interruption`'s call names its own path (got {row})")
    check(row[1].get("since_last_turn_ms", 0) >= 2400,
          f"...and carries roughly how long since the last turn "
          f"(got {row[1].get('since_last_turn_ms')})")

    s2 = fake_session(0.0)
    s2._cutoff_rhythm(0, path="continuation")
    check(s2.ears.turn_model.rows[-1][1].get("path") == "continuation",
          "`_await_continuation`'s call names its own path too")

    # Backward compatible: outcome and the two old-shape readers (which look
    # only at `ts`/`outcome`) still see exactly what they always did — the
    # new fields are additions, not replacements.
    check(set(row[1]) >= {"path", "since_last_turn_ms"},
          "the new fields are additions to the row, not a replacement of it")

    # The debounce is unchanged: two events inside CONTINUATION_GRACE_MS still
    # collapse into one penalty and one logged row.
    s3 = fake_session(0.0)
    s3._cutoff_rhythm(1, path="interruption")
    s3._cutoff_rhythm(2, path="interruption")
    check(len(s3.ears.turn_model.rows) == 1,
          "a second cutoff inside the debounce window writes no second row")
    check(s3.ears.rhythm.penalties == [1],
          "...and the rhythm penalty is charged once, to the first token")

    print(f"\n  {'\033[31m' + str(len(FAILS)) + ' failed\033[0m' if FAILS else ''}"
          f"{chr(10).join('    ' + f for f in FAILS) if FAILS else ''}")
    print(f"  {RUN - len(FAILS)}/{RUN} passed\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
