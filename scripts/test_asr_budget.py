#!/usr/bin/env python3
"""T1.6 — `vori/inference/budget.py`: warm-up timing and the ASR cadence
adaptation (design §2.9, FR-9, FR-10, NFR-2).

The done condition this file exists to prove:

    VORI_BACKENDS=stt=fixture VORI_FIXTURE_STT_DELAY=2.5

produces a session whose `Cadence` has `ASR_TAIL` off and `ASR_TAIL_MS` >=
3125, and a turn-log row carrying `"asr_budget": {"pass_s": …, "tail_ms":
…}`. §1 runs exactly that, end to end, against the real `Ears.load()` — no
stubbed selector, no stubbed backend, only the environment override
`select.py` already promises to honour.

§2 is the red-proof: a check that has only ever been seen to pass is not
evidence that it is
checking the right thing. Both halves of §2.9's adaptation arithmetic —
the 1.25x tail multiplier and the 2.0s tail-off ceiling — are broken on
purpose, in-process, shown to fail the assertion with a real traceback, and
restored.
§3 guards the OTHER half of what this module owes its callers: a timing pass
must leave the model the way it found it. Silero is recurrent, and the
transport-seam regression was exactly this — the warm-up's fixture frame stayed
in the hidden state and every session listened through a primed VAD. That was
fixed in two redundant places, so neither could see its own removal; §3 gives
the `_measure` half a test of its own, and checks the refusal side too (a
stateless role is not reset).

Run:  python scripts/test_asr_budget.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def red_proof(name: str, holds, break_it, fix_it) -> None:
    """Assert that `holds()` is true, goes false when broken on purpose, and
    is true again once restored — see scripts/test_inference_select.py for
    the same pattern and why the middle step is the one that matters."""
    before = holds()
    broke = False
    try:
        break_it()
        broke = not holds()
    finally:
        fix_it()
    after = holds()
    check(f"red-proof — {name}", before and broke and after,
          f"held before={before}, went red when broken={broke}, "
          f"held after={after}")


def main() -> int:
    # A private VORI_HOME so this test's turn-log never touches (or reads)
    # a real session's, and a fresh one per section so §2's broken passes
    # cannot leave a row behind for §1 to accidentally pass against.
    home = tempfile.mkdtemp(prefix="vori-test-asr-budget-")
    os.environ["VORI_HOME"] = home
    os.environ["VORI_BACKENDS"] = "stt=fixture"
    os.environ["VORI_FIXTURE_STT_DELAY"] = "2.5"

    from vori.config import CFG
    from vori.inference import budget, select
    from vori.inference import roles as roles_mod
    from vori.ears import Ears

    print("\n\033[1m1. the done condition, end to end\033[0m")

    select.reset()
    ears = Ears(on_utterance=lambda *a, **k: None)
    ears.load()

    cadence = ears._cadence
    check("Ears.load() set a Cadence",
          cadence is not None, repr(cadence))
    check("ASR_TAIL is off (pass 2.5s > NFR-2's 2.0s ceiling)",
          cadence is not None and cadence.tail_on is False, repr(cadence))
    check("ASR_TAIL_MS >= 3125 (1.25 x the ~2.5s measured pass, in ms)",
          cadence is not None and cadence.tail_ms >= 3125, repr(cadence))
    check("the measured pass is on the record, for the log row",
          cadence is not None and cadence.pass_s is not None
          and cadence.pass_s >= 2.5, repr(cadence))
    check("CFG's own constants were never written to",
          CFG.ASR_TAIL is True and CFG.ASR_TAIL_MS == 700
          and CFG.ASR_CHUNK_MIN_MS == 2000,
          f"ASR_TAIL={CFG.ASR_TAIL} ASR_TAIL_MS={CFG.ASR_TAIL_MS} "
          f"ASR_CHUNK_MIN_MS={CFG.ASR_CHUNK_MIN_MS}")

    ears.turn_model.log("commit", p=0.91, threshold=0.5)
    log_path = os.path.expanduser(CFG.TURN_LOG_PATH)
    with open(log_path) as f:
        row = json.loads(f.readlines()[-1])
    check("the turn-log row carries asr_budget",
          "asr_budget" in row, row)
    check("...with the same tail_ms the Cadence has",
          row.get("asr_budget", {}).get("tail_ms") == cadence.tail_ms,
          row)
    check("...and the pass_s the warm-up measured",
          row.get("asr_budget", {}).get("pass_s") == cadence.pass_s,
          row)

    print("\n\033[1m2. red-proof — both halves of the adaptation arithmetic"
          "\033[0m")

    real_compute_cadence = budget.compute_cadence

    def wrong_multiplier(pass_s):
        """1.0x instead of §2.9's 1.25x — the tail floor moves but never
        clears the pass it is meant to stay ahead of."""
        if pass_s is None:
            return real_compute_cadence(pass_s)
        base_tail_ms = CFG.ASR_TAIL_MS
        base_chunk_min_ms = CFG.ASR_CHUNK_MIN_MS
        base_tail_on = CFG.ASR_TAIL
        from vori.inference import roles
        budget_s = roles.budget_for(roles.STT).seconds
        pass_ms = pass_s * 1000.0
        if budget_s is not None and pass_s > budget_s:
            tail_ms = max(base_tail_ms, round(1.0 * pass_ms))     # was 1.25
            chunk_min_ms = max(base_chunk_min_ms, round(3 * pass_ms))
        else:
            tail_ms, chunk_min_ms = base_tail_ms, base_chunk_min_ms
        tail_on = base_tail_on and not (pass_s > roles.ASR_PASS_CEILING_S)
        return budget.Cadence(tail_ms=tail_ms, tail_on=tail_on,
                              chunk_min_ms=chunk_min_ms, pass_s=pass_s)

    def _warm_cadence():
        """The cadence `Ears.load()` would adopt: the same selection, the
        same `budget.warm()` -> `compute_cadence` path, without re-opening an
        Ears. §1 already proves `Ears.load()` end to end; a second and third
        full load per red-proof fell back to the unmeasured default cadence
        on the CI runners (tail 700 ms, so `holds()` was False before anything
        was broken) -- the arithmetic is what these two proofs are about."""
        select.reset()
        return budget.warm({roles_mod.STT: select.choose(roles_mod.STT)}).cadence

    def _tail_ms_holds() -> bool:
        return _warm_cadence().tail_ms >= 3125

    red_proof(
        "ASR_TAIL_MS >= 1.25 x the measured pass, not 1.0x",
        holds=_tail_ms_holds,
        break_it=lambda: setattr(budget, "compute_cadence", wrong_multiplier),
        fix_it=lambda: setattr(budget, "compute_cadence", real_compute_cadence),
    )

    def wrong_ceiling(pass_s):
        """The tail-off ceiling raised to 20s instead of NFR-2's 2.0s — a
        2.5s pass no longer turns the live partial off."""
        if pass_s is None:
            return real_compute_cadence(pass_s)
        base_tail_ms = CFG.ASR_TAIL_MS
        base_chunk_min_ms = CFG.ASR_CHUNK_MIN_MS
        base_tail_on = CFG.ASR_TAIL
        from vori.inference import roles
        budget_s = roles.budget_for(roles.STT).seconds
        pass_ms = pass_s * 1000.0
        if budget_s is not None and pass_s > budget_s:
            tail_ms = max(base_tail_ms, round(1.25 * pass_ms))
            chunk_min_ms = max(base_chunk_min_ms, round(3 * pass_ms))
        else:
            tail_ms, chunk_min_ms = base_tail_ms, base_chunk_min_ms
        tail_on = base_tail_on and not (pass_s > 20.0)             # was 2.0
        return budget.Cadence(tail_ms=tail_ms, tail_on=tail_on,
                              chunk_min_ms=chunk_min_ms, pass_s=pass_s)

    def _tail_on_holds() -> bool:
        return _warm_cadence().tail_on is False

    red_proof(
        "ASR_TAIL turns off past NFR-2's 2.0s ceiling, not some looser one",
        holds=_tail_on_holds,
        break_it=lambda: setattr(budget, "compute_cadence", wrong_ceiling),
        fix_it=lambda: setattr(budget, "compute_cadence", real_compute_cadence),
    )

    print("\n\033[1m3. the timing pass leaves the VAD the way it found it"
          "\033[0m")

    # Why this section exists. The transport-seam regression was
    # this: the warm-up pushes a fixture frame through Silero, which is
    # RECURRENT, so the hidden state it leaves behind makes the next listener
    # judge its first real frames against warm-up audio. Measured at 9 frames
    # over threshold from a rested model against 3 from a primed one, either
    # side of a 7-frame MIN_UTTERANCE_MS floor — so the utterance never
    # committed and the callback never fired.
    #
    # It was fixed in two places, and that is the trap this section closes.
    # `_measure` resets after timing, and `Ears.load()` resets AFTER the warm-up
    # rather than before it. Either one alone is sufficient — verified by
    # breaking each separately and watching test_transport_seam.py stay at
    # 36/36 both times, and go to 2-of-35 only with BOTH broken. So neither
    # half had a test that could see its own removal, and deleting either as
    # redundant would have stayed green while halving the guard. This gives the
    # `_measure` half one of its own.
    from types import SimpleNamespace
    from vori.inference import roles as roles_mod

    class _RecordingBackend:
        def __init__(self) -> None:
            self.resets = 0
            self.probes = 0

        def probability(self, frame):
            self.probes += 1
            return 0.0

        def transcribe(self, audio, _prompt):
            self.probes += 1
            return ""

        def reset(self) -> None:
            self.resets += 1

    audio_f, sr_f = budget.load_fixture_audio(budget.FIXTURE_PATH)

    vad = _RecordingBackend()
    budget._measure(roles_mod.VAD,
                    SimpleNamespace(absent=False, backend=vad, id="fake-vad"),
                    audio_f, sr_f)
    check("the warm-up actually pushed a frame through the VAD",
          vad.probes == 1, f"probes={vad.probes}")
    check("...and _measure reset it afterwards, so the next listener starts "
          "on a rested model", vad.resets == 1, f"resets={vad.resets}")

    # The refusal side, because a test name is not an assertion: the reset is
    # for the RECURRENT role only. A stateless backend must not be reset on the
    # strength of a role check that has quietly widened.
    stt = _RecordingBackend()
    budget._measure(roles_mod.STT,
                    SimpleNamespace(absent=False, backend=stt, id="fake-stt"),
                    audio_f, sr_f)
    check("a non-VAD role is NOT reset — the rule is recurrence, not habit",
          stt.resets == 0, f"resets={stt.resets}")

    select.reset()
    print()
    if not all(_results):
        print(f"{_results.count(False)} failure(s)")
        return 1
    print("all good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
