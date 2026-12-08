#!/usr/bin/env python3
"""Does the turn end when the user's finished, and does a syllable duck without
stopping?

Two faults that turned out to be one bug, and this drives the REAL
`Ears._listen_loop` to prove both directions of the fix at once:

  - A slow talker, with pauses mid-thought, is decided to have finished, and
    the reply starts over them.
  - Interrupting a reply needs a raised voice, and even then is slow.
One acoustic threshold — loudness plus silence duration — was answering both
"has the user finished their turn" and "is the user interrupting me". Tuning it
for either necessarily broke the other, which is why the config history moves the same
number back and forth. So:

  END OF TURN reads the WORDS. The live partial is judged for completeness and
  silence is only the floor under the question. An unfinished sentence holds the
  turn open with no ceiling; a finished one fires sooner than the old flat gate;
  an ABSENT partial changes nothing, which is the case that quietly matters most
  (short turns often reach the gate with nothing transcribed yet, and
  `endpoint_state("")` is "dangling").

  BARGE-IN splits duck from stop. The acoustic trigger is now low enough for a
  quiet syllable, because all it buys is a reversible dip that is abandoned
  within ~200ms when no speech follows. Killing the reply waits for the words.

Same two seams as `test_barge_gate.py` and no others: the frame source and the
models. Every threshold, counter and branch under test is the real one. The
partial is supplied the way a real one arrives — written by the frame supply as
the script advances, so the gate sees it move mid-silence exactly as it would in
a session.

    .venv/bin/python scripts/test_turntaking.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-turntaking-"), "home")

from vori import barge  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402

FRAME_MS = CFG.VAD_FRAME / CFG.SAMPLE_RATE * 1000  # 32 ms

QUIET = 0.002     # an empty room
SYLLABLE = 0.035  # a half-word said at conversational volume, not projected
VOICE = 0.120     # you, a foot from the laptop, meaning it


@dataclass
class Seg:
    """A stretch of frames. `partial` is what the ASR has published by now —
    None leaves whatever the last segment set, so a silence can be scripted as
    "still showing the same unfinished sentence"."""
    prob: float
    rms: float
    n: int
    partial: str | None = None
    output: bool = False
    busy: bool = False


@dataclass
class Result:
    label: str = ""
    utterances: int = 0
    # Which frame index each utterance fired on, so "promptly" and "held" are
    # measured rather than asserted.
    fired_at: list[int] = field(default_factory=list)
    barge_candidate: int = 0
    barge_in: int = 0
    barge_cancel: int = 0
    decisions: list[str] = field(default_factory=list)
    frames_used: int = 0


def audio_at(rms: float) -> np.ndarray:
    rng = np.random.default_rng(0)
    x = rng.standard_normal(CFG.VAD_FRAME).astype(np.float32)
    return (x / float(np.sqrt(np.mean(x**2))) * rms).astype(np.float32)


class FakeTurnModel:
    """A stand-in for the real (unavailable, in this environment) Smart Turn
    model. Answers a fixed probability and counts how often it is asked —
    the real model's `available` is False wherever this suite runs, and with
    it False the gate is a pure no-op (commits the instant `_end_of_turn_frames`
    says to), which would silently make every dangling-hold scenario below
    indistinguishable from "no model at all". These tests are specifically
    about what happens once the gate CAN be asked again, so they need one
    that answers."""

    def __init__(self, prob: float) -> None:
        self.prob = prob
        self.asks = 0
        self.available = True

    def predict(self, audio):
        self.asks += 1
        return self.prob, 0.001

    def log(self, outcome, **fields):
        pass


def run(label: str, segs: list[Seg], transcript: str = "hold on stop that",
        coupled: bool = False, turn_model: object | None = None,
        continuing: bool = False) -> Result:
    """`continuing` stands in for `session._in_continuation`: True means every
    frame of this run falls inside CONTINUATION_GRACE_MS of a turn of ours
    going out — the user was talking a moment ago and the reply started over them."""
    r = Result(label=label)
    state = {"output": False, "busy": False}
    counter = {"n": 0}

    def heard(*_a, **_k) -> None:
        # Both the count and WHEN — "promptly" and "held" are the whole point
        # here, so the frame index the gate fired on is recorded rather than
        # inferred from wall-clock time the harness doesn't control.
        r.utterances += 1
        r.fired_at.append(counter["n"])

    ears = Ears(
        on_utterance=heard,
        is_output_active=lambda: state["output"],
        is_busy=lambda: state["busy"],
        on_barge_in=lambda: setattr(r, "barge_in", r.barge_in + 1),
        on_barge_candidate=lambda: setattr(r, "barge_candidate", r.barge_candidate + 1),
        on_barge_cancel=lambda: setattr(r, "barge_cancel", r.barge_cancel + 1),
        classify_barge=lambda text: _classify(r, text),
        coupled=coupled,
        in_continuation=lambda: continuing,
    )
    if turn_model is not None:
        ears.turn_model = turn_model  # type: ignore[assignment]

    by_rms = {round(s.rms, 6): s.prob for s in segs}
    ears._speech_prob = lambda frame: by_rms.get(  # type: ignore[assignment]
        round(float(np.sqrt(np.mean(frame.astype(np.float32) ** 2))), 6), 0.0
    )
    ears.transcribe = lambda audio: (transcript, 0.0)  # type: ignore[assignment]

    def supply():
        for s in segs:
            frame = audio_at(s.rms)
            for _ in range(s.n):
                state["output"], state["busy"] = s.output, s.busy
                if s.partial is not None:
                    # Written from the supply thread, which IS the listen
                    # thread — the same place a published partial is read.
                    ears._partial_snapshot = s.partial
                counter["n"] += 1
                yield frame

    stream = supply()
    ears._next_frame = lambda: next(stream, None)  # type: ignore[assignment]

    ears._running.set()
    t = threading.Thread(target=ears._listen_loop, daemon=True)
    t.start()
    t.join(timeout=30)
    ears._running.clear()
    r.frames_used = counter["n"]
    return r


def _classify(r: Result, text: str) -> str:
    d = barge.classify(text)
    r.decisions.append(d)
    return d


def _check_echo_bar() -> list[str]:
    """`_classify_barge` against the real session method, not a copy of it.

    `_confirm_barge_in` buys BARGE_CONFIRM_MS — half a second, one to three
    words — so on this path SHORT IS THE NORMAL CASE. And `echo_similarity` is
    a longest-contiguous-run score divided by the length of what was HEARD, so
    a three-word clip scores 1.0 against any reply containing that run. Say
    "wait" over a reply that said "wait" and it scored a perfect match and was
    binned as our own echo: no interruption, nothing logged as a refusal, and
    the only recourse is to say it again, louder. That is the reported symptom,
    arrived at arithmetically.

    The utterance path has had a much higher bar for short clips for a while.
    This path's docstring claims to reuse that check "rather than a second
    implementation that could drift away from it" — and it had drifted.
    """
    import os

    from vori.session import VoiceSession

    out: list[str] = []
    # A session with no ears boots with the MIC closed, not the speaker
    # (modeone), and nothing about that leaks into a global any more — the
    # named-only gate is asked of this session's own mic gate, so no other
    # barge scenario in this file can be affected by constructing one here.
    s = VoiceSession(no_ears=True)
    s._transcript_path = os.devnull      # the verdict log is not the subject here
    s._remember_spoken(
        "Right, so wait for the tests to finish and then we can look at it.")

    # A real, short interruption whose words happen to appear in what we just
    # said. This is the case that was being eaten.
    got = s._classify_barge("Wait")
    print(f"   'Wait' over a reply containing 'wait' → {got!r}")
    if got == "echo":
        out.append("a one-word interruption was classified as our own echo "
                   "because the word appeared in the last reply — this is the "
                   "shout-to-interrupt symptom, and it gets worse as the "
                   "acoustic bar comes down")
    else:
        print("  \033[32m✓\033[0m not echo — the user gets the floor")

    # ...and the check has not simply been switched off. A whole clause of ours
    # coming back IS a feedback loop and must still be caught.
    loop = s._classify_barge("wait for the tests to finish and then we can look")
    print(f"   a whole clause of ours, returned verbatim → {loop!r}")
    if loop != "echo":
        out.append("a verbatim clause of our own reply was NOT caught as echo "
                   "— the short-clip rule has been applied too broadly and the "
                   "feedback-loop guard is gone")
    else:
        print("  \033[32m✓\033[0m still echo — the feedback guard is intact")
    return out


def warm(n: int = 120) -> list[Seg]:
    """A quiet idle stretch, so the noise floor is learned as it would be in a
    real session rather than left at its cold default."""
    return [Seg(0.02, QUIET, n, partial="")]


def main() -> int:
    # Deterministic: no chunk pools, no rolling tail, no second thread racing
    # the one under test. The partial is supplied directly instead — which is
    # what those two would have produced anyway, minus the timing jitter.
    CFG.INCREMENTAL_ASR = False
    CFG.ASR_TAIL = False
    CFG.BARGE_LOG = False
    # The floor is normally learned from the user (rhythm.py, and its own test).
    # Pinned here so this file measures the GATE and not the estimate feeding
    # it — otherwise every assertion below would move as the floor moved.
    CFG.RHYTHM = False
    floor = CFG.frames_for_ms(CFG.END_OF_TURN_SILENCE_MS)
    complete = max(1, int(floor * CFG.END_OF_TURN_COMPLETE_FACTOR))
    # The dangling hold and the wall, computed the same way `_end_of_turn_frames`
    # and `_prosody_gate` compute them, so a config change moves the assertions
    # below with it instead of silently drifting out of sync.
    dangling_bound = max(floor, min(
        CFG.frames_for_ms(CFG.END_OF_TURN_INCOMPLETE_MAX_MS),
        int(floor * CFG.END_OF_TURN_INCOMPLETE_FLOOR_MULT)))
    wall = max(CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS),
               int(floor * CFG.SMART_TURN_WALL_FLOORS))

    print(f"\nframe {FRAME_MS:.0f}ms · floor {floor}f "
          f"({CFG.END_OF_TURN_SILENCE_MS}ms) · complete-window {complete}f "
          f"(x{CFG.END_OF_TURN_COMPLETE_FACTOR}) · dangling hold {dangling_bound}f "
          f"(x{CFG.END_OF_TURN_INCOMPLETE_FLOOR_MULT}, capped "
          f"{CFG.END_OF_TURN_INCOMPLETE_MAX_MS}ms) · wall {wall}f")
    print(f"vad {CFG.VAD_THRESHOLD}/{CFG.BARGE_IN_VAD_THRESHOLD_UNCOUPLED} · "
          f"sustain {CFG.frames_for_ms(CFG.BARGE_IN_SUSTAIN_MS_UNCOUPLED)}f · "
          f"abandon {CFG.frames_for_ms(CFG.BARGE_ABANDON_SILENCE_MS)}f after "
          f"<{CFG.frames_for_ms(CFG.BARGE_MIN_VOICED_MS)}f voiced")

    fails: list[str] = []

    # -- 1. cut off mid-thought -------------------------------
    print("\n\033[1m1. an unfinished sentence, and a very long pause\033[0m")
    print("   ('so what I think is' — no silence measurement can call that finished)")
    print(f"   (the hold is bounded now, not literal forever — see "
          f"A model unavailable in this "
          f"environment is a no-op gate, so a model that actually VETOES is "
          f"stubbed in, to prove the gate is reachable again rather than "
          f"reproducing the old bug by omission)")
    # Six seconds of silence: well past the dangling hold AND the wall, so
    # this proves both halves — held past the ordinary floor, and not held
    # forever once the model is actually asked.
    long_pause = CFG.frames_for_ms(6000)
    vetoes = FakeTurnModel(0.02)         # confidently "not finished", always
    held = run("dangling partial, 6s pause", (
        warm()
        + [Seg(0.95, VOICE, 40, partial="so what I think is")]
        + [Seg(0.02, QUIET, long_pause)]
    ), turn_model=vetoes)
    print(f"   utterances={held.utterances} fired_at={held.fired_at} "
          f"asks={vetoes.asks} (floor {floor}f, dangling hold {dangling_bound}f, "
          f"wall {wall}f)")
    speech_end_1 = 120 + 40
    if not held.utterances:
        fails.append(
            "a standing veto never released the turn at all — the wall "
            "backstop is not reachable, which is a hang, not patience")
    elif held.fired_at[0] - speech_end_1 < dangling_bound:
        fails.append(
            f"fired at {held.fired_at[0] - speech_end_1}f, before the "
            f"dangling hold ({dangling_bound}f) even elapsed — a dangling "
            "partial is not getting its extra patience")
    elif not vetoes.asks:
        fails.append(
            "the model was never asked — the gate is still being suppressed "
            "by the unbounded hold this was meant to fix")
    elif held.fired_at[0] - speech_end_1 < wall:
        fails.append(
            f"fired at {held.fired_at[0] - speech_end_1}f, before the wall "
            f"({wall}f), despite a standing veto — something is committing "
            "over the model's own answer")
    else:
        print(f"  \033[32m✓\033[0m held past the dangling hold ({dangling_bound}f), "
              f"the model was asked ({vetoes.asks}×) and kept vetoing, and the "
              f"wall ({wall}f) — not the old unbounded hold — is what finally "
              f"released it at {held.fired_at[0] - speech_end_1}f")

    # ...and it is a HOLD, not a hang in the other direction either: patience
    # that is merely LONGER than the old floor must not turn into an early
    # commit. Pause just short of the dangling bound — long enough to prove
    # this is real extra patience, not the ordinary floor in disguise, but
    # short of the point where the gate is even asked — then let the sentence
    # finish and it must fire promptly, as one utterance, exactly as the
    # early-fire path always has (no model needed: that path is unaffected by
    # any of this and reaching it at all is the thing being protected).
    print("\n   …and it releases the moment the sentence completes, "
          "without ever committing early")
    mid_pause = dangling_bound - 5
    resumed = run("dangling → completed", (
        warm()
        + [Seg(0.95, VOICE, 40, partial="so what I think is")]
        + [Seg(0.02, QUIET, mid_pause)]
        + [Seg(0.95, VOICE, 40, partial="so what I think is we should ship it.")]
        + [Seg(0.02, QUIET, floor + 10)]
    ))
    speech_end_2 = 120 + 40
    if not resumed.utterances:
        fails.append("a dangling turn that later completed never fired at all "
                     "— that is a hang, not patience")
    elif len(resumed.fired_at) > 1 or resumed.fired_at[0] < speech_end_2 + mid_pause:
        fails.append(
            f"fired during the mid-sentence pause (fired_at={resumed.fired_at}) "
            "— the bounded hold committed early instead of only re-asking")
    else:
        print(f"  \033[32m✓\033[0m one utterance, fired once the user finished "
              f"(fired_at={resumed.fired_at})")

    # -- 2. the other direction: finished means faster -----------------------
    print("\n\033[1m2. a finished sentence fires sooner than the floor\033[0m")
    done = run("complete partial", (
        warm()
        + [Seg(0.95, VOICE, 40, partial="That's fine, go ahead.")]
        + [Seg(0.02, QUIET, floor + 20)]
    ))
    # Where the last voiced frame was, so the silence run is measured and not
    # assumed: warm + the voiced stretch.
    speech_end = 120 + 40
    if not done.utterances:
        fails.append("a finished sentence never ended the turn")
    else:
        waited = done.fired_at[0] - speech_end
        print(f"   fired after {waited}f of silence "
              f"({waited * FRAME_MS:.0f}ms) — floor is {floor}f")
        if waited >= floor:
            fails.append(
                f"a finished sentence waited {waited}f, no better than the "
                f"{floor}f floor — the complete-window is not being applied")
        else:
            print(f"  \033[32m✓\033[0m {floor - waited}f "
                  f"({(floor - waited) * FRAME_MS:.0f}ms) faster than the flat gate")

    # -- 3. the case that must NOT change ------------------------------------
    print("\n\033[1m3. no partial yet — the floor, exactly as before\033[0m")
    print("   (below ASR_CHUNK_MIN_MS nothing is cut and the tail needs two")
    print("    passes, so a short turn reaches the gate with nothing published.")
    print("    endpoint_state('') is 'dangling' — treating that as evidence")
    print("    would add the full hold to every short answer in the session.)")
    blind = run("empty partial", (
        warm()
        + [Seg(0.95, VOICE, 40, partial="")]
        + [Seg(0.02, QUIET, floor + 20)]
    ))
    if not blind.utterances:
        fails.append("an empty partial held the turn open — absence of words is "
                     "not evidence of an unfinished sentence")
    else:
        waited = blind.fired_at[0] - speech_end
        print(f"   fired after {waited}f of silence (floor {floor}f)")
        if abs(waited - floor) > 2:
            fails.append(f"an empty partial fired at {waited}f, not the "
                         f"{floor}f floor")
        else:
            print("  \033[32m✓\033[0m unchanged from the old behaviour")

    # -- 4. duck, don't stop --------------------------------------------------
    print("\n\033[1m4. a quiet syllable ducks but does not stop the reply\033[0m")
    print(f"   (prob 0.6, level {SYLLABLE} — under the old 0.78 bar, and "
          f"{CFG.frames_for_ms(CFG.BARGE_IN_SUSTAIN_MS_UNCOUPLED)} frames, "
          "under the old 200ms sustain)")
    syllable = run("quiet syllable over a reply", (
        warm()
        + [Seg(0.02, QUIET, 40, output=True, busy=True)]      # it talks, mic quiet
        + [Seg(0.6, SYLLABLE, 4, output=True, busy=True)]     # …you make one sound
        + [Seg(0.02, QUIET, 60, output=True, busy=True)]      # …and stop
    ))
    print(f"   candidate={syllable.barge_candidate} stopped={syllable.barge_in} "
          f"cancelled={syllable.barge_cancel} {syllable.decisions}")
    if not syllable.barge_candidate:
        fails.append("a quiet syllable did not even duck — the cheap half of "
                     "barge-in is still gated like the expensive half")
    elif syllable.barge_in:
        fails.append("a quiet syllable STOPPED the reply — duck and stop are "
                     "still one decision")
    elif not syllable.barge_cancel:
        fails.append("ducked for a syllable and never unducked")
    else:
        print("  \033[32m✓\033[0m ducked, then restored — cost a dip, not the answer")

    # The control. Same low bar, but the user keeps talking: this MUST stop the reply,
    # or the split has just become a more elaborate way of being deaf.
    print("\n   …and a real interruption at the same level still stops it")
    real = run("sustained speech over a reply", (
        warm()
        + [Seg(0.02, QUIET, 40, output=True, busy=True)]
        + [Seg(0.95, VOICE, 60, output=True, busy=True)]
        + [Seg(0.02, QUIET, floor + 10, output=True, busy=True)]
    ))
    print(f"   candidate={real.barge_candidate} stopped={real.barge_in} "
          f"{real.decisions}")
    if not real.barge_in:
        fails.append("sustained speech over a reply did NOT stop it — lowering "
                     "the trigger has bought a duck and lost the interruption")
    else:
        print("  \033[32m✓\033[0m stopped, on the words rather than the level")

    # -- 5. the blocker in front of all of it --------------------------------
    print("\n\033[1m5. a short interruption is not our own echo\033[0m")
    print("   (this had to be fixed BEFORE the bars came down. Lowering them")
    print("    sends more real interruptions to the classifier, so a classifier")
    print("    that eats short ones would turn a more sensitive trigger into a")
    print("    more reliably deaf system.)")
    fails += _check_echo_bar()

    # -- 6. the sentence we cut into ------------------------------------------
    # One wrong endpoint call became four cut-off fragments inside
    # one thought, because once we were talking the rest of the user's sentence
    # arrived while `busy`, INTERRUPT priced it at a flat 900 ms with the
    # prosody veto off, and it committed almost at once — again, and again.
    # The listen loop already knew this was a continuation (the same flag
    # lowers the barge-in bars so the user is HEARD); it just never told the floor
    # state. Now it does, and the whole loop is driven here: the user talks over a
    # live reply inside the continuation window, the barge path confirms them,
    # the user pauses on a partial that reads finished — and the turn waits their own
    # floor with the model consulted, not the interrupt clock with it off.
    print("\n\033[1m6. the user carries on over a reply that started over them\033[0m")
    fast = max(1, int(CFG.frames_for_ms(CFG.TURN_FLOOR_INTERRUPT_MS)
                      * CFG.END_OF_TURN_COMPLETE_FACTOR))
    print(f"   (interrupt clock would be {fast}f; the user's floor is {floor}f; "
          f"wall {wall}f)")
    speech_end_6 = 120 + 40 + 60
    vetoes6 = FakeTurnModel(0.02)          # "not finished" — and it is right
    cont = run("continuation over a reply", (
        warm()
        + [Seg(0.02, QUIET, 40, output=True, busy=True)]        # it talks
        + [Seg(0.95, VOICE, 60, output=True, busy=True, partial="")]
        + [Seg(0.02, QUIET, wall + 20, output=True, busy=True, partial="Okay.")]
    ), turn_model=vetoes6, continuing=True)
    print(f"   stopped={cont.barge_in} utterances={cont.utterances} "
          f"fired_at={cont.fired_at} asks={vetoes6.asks}")
    if not cont.barge_in:
        fails.append("the user's continuation over the reply was not even heard — "
                     "the barge-in entry bars are the older half of this "
                     "feature and they have regressed")
    elif not cont.utterances:
        fails.append("the continuation never ended the turn at all — a hang")
    else:
        waited = cont.fired_at[0] - speech_end_6
        if waited < floor:
            fails.append(
                f"a continuation with a finished-looking partial ended after "
                f"{waited}f, under the user's {floor}f floor — the rest of the user's "
                f"sentence is still being priced as an interruption")
        elif not vetoes6.asks:
            fails.append("the turn waited the floor but the model was never "
                         "asked — the veto is still off for a continuation")
        elif waited < wall:
            fails.append(
                f"the model kept vetoing and the turn still ended at {waited}f, "
                f"before the wall ({wall}f) — something is committing over "
                "the model's own answer")
        else:
            print(f"  \033[32m✓\033[0m held the user's floor ({floor}f), the model was "
                  f"asked ({vetoes6.asks}×) and held it to the wall ({waited}f) "
                  "— a continuation is not an interruption")

    # The control: the identical audio OUTSIDE the continuation window is a
    # real interruption, and must stay on the fast clock with the model off —
    # that is the long hold not coming back.
    print("\n   …and the same speech outside the window is still an interrupt")
    vetoes6b = FakeTurnModel(0.02)
    intr = run("real interruption", (
        warm()
        + [Seg(0.02, QUIET, 40, output=True, busy=True)]
        + [Seg(0.95, VOICE, 60, output=True, busy=True, partial="")]
        + [Seg(0.02, QUIET, wall + 20, output=True, busy=True, partial="Okay.")]
    ), turn_model=vetoes6b, continuing=False)
    print(f"   stopped={intr.barge_in} utterances={intr.utterances} "
          f"fired_at={intr.fired_at} asks={vetoes6b.asks}")
    if not intr.barge_in or not intr.utterances:
        fails.append("a real interruption over a reply was not heard, or "
                     "never ended the turn")
    else:
        waited = intr.fired_at[0] - speech_end_6
        if waited > fast + 2 or vetoes6b.asks:
            fails.append(
                f"a real interruption waited {waited}f (asks={vetoes6b.asks}) "
                f"— it should commit on the interrupt clock ({fast}f) with the "
                "model not consulted; the continuation fix has leaked into "
                "the interrupt path")
        else:
            print(f"  \033[32m✓\033[0m committed at {waited}f on the interrupt "
                  "clock, model not asked — unchanged")

    print("\n\033[1msummary\033[0m")
    if fails:
        print()
        for f in fails:
            print(f"  \033[31m✗\033[0m {f}")
        return 1
    print("  \033[1mthe words end the turn; the level only ducks\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
