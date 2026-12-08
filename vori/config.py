"""Every tunable in one place.

The plan left four things explicitly open. All four live here, so they can be
argued with by ear instead of by editing logic:
  - Whisper size            -> WHISPER_MODEL
  - Kokoro voice            -> KOKORO_VOICE
  - Barge-in aggressiveness -> BARGE_IN_*
  - Turn-end patience       -> END_OF_TURN_SILENCE_MS
"""
from __future__ import annotations

import os
import shutil
import stat
import sys
from dataclasses import dataclass, field

from . import brand as _brand
from .storage import paths as _paths


def _env(name: str, default):
    raw = os.environ.get(f"VORI_{name}")
    if raw is None:
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    if isinstance(default, int):
        return int(raw)
    if isinstance(default, float):
        return float(raw)
    return raw


def _role_backend(role: str, default: str) -> str:
    """The per-role override in `VORI_BACKENDS=role=id,role=id,...`, or `default`.

    One env var covers every role so a session can be launched with
    `VORI_BACKENDS=tts=kokoro_onnx` instead of a flag per role. Ahead of the
    platform selector (T1.4) landing, this is the only place a backend id
    is decided, so anything that needs to know which backend is doing the
    work — the phrase cache (§2.7, FR-6) today — reads it from here.
    """
    raw = os.environ.get("VORI_BACKENDS", "")
    for pair in raw.split(","):
        key, _, value = pair.partition("=")
        if key.strip() == role and value.strip():
            return value.strip()
    return default


@dataclass
class Config:
    # ---- which implementation fills which role ----------------------------
    # `VORI_BACKENDS="stt=fixture,addressing=none,audio=wasapi_apm"` — one
    # variable naming an implementation per inference role (design §2.8,
    # `vori/inference/select.py`) and per platform service
    # (`vori/platform/select.py`). A name that cannot be honoured here is a
    # start-up refusal with the reason, never a quiet fallback (FR-33,
    # ADR 0035), and `=none` is a deliberate absence.
    #
    # The two selectors read the environment variable directly rather than
    # this field, and must: the vault file lock selects an implementation
    # during bootstrap, before `CFG` exists. This is the same string, so
    # anything that wants to *print* what was asked for reads it here — and
    # a test overrides the environment, never this field.
    BACKENDS: str = _env("BACKENDS", "")

    # ---- ears -------------------------------------------------------------
    # large-v3-turbo is the default: near large-v3 accuracy at a fraction of the
    # latency, which is the trade that matters for conversation. Swap to
    # ...-small.en or ...-medium.en to feel the difference — scripts/eval_ears.py
    # will time all three on your own voice.
    WHISPER_MODEL: str = _env("WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
    # Whisper has never heard "vori" — it has no vocabulary entry for it, so it
    # substitutes the nearest common English phrase ("hey buddy", "have a great
    # day") and the word is gone before wake.py's phonetic matcher ever sees a
    # token to test. initial_prompt biases decoding toward whatever text sits
    # here, which is the only lever that gets "vori" onto the candidate list at
    # all. Keep it short: an overlong prompt drags general transcription
    # accuracy down and can itself induce hallucination.
    #
    # This is now the BASE SENTENCE the vocabulary layer builds on rather than
    # the whole prompt — `vori/extensions/vocab_inbound.py` appends the
    # vocabulary words to it and `Ears` asks that module, not this field, for
    # what to send. It also used to say "keep 'vori' first, Whisper weights
    # earlier prompt tokens more heavily". That is true of a prompt nothing
    # truncates and false of one that overflows: measured
    # (`scripts/measure_whisper_prompt_position.py`), a word at the head of an
    # over-long prompt scores exactly what no prompt at all scores, because
    # mlx_whisper keeps only the last 223 tokens. The important words go LAST.
    WHISPER_PROMPT: str = _env(
        "WHISPER_PROMPT",
        "A conversation, talking with taskctl about a worktree through Whisper, "
        f"with {_brand.NAME}, a specialist, an analyst, a planner, and a reviewer.",
    )
    # The ceiling on the whole rendered prompt, base sentence included, in
    # characters. Whisper's prompt window is 223 tokens (`n_text_ctx // 2 - 1`);
    # a made-up product name tokenises badly — three characters a token, not
    # the four ordinary prose gets — so 640 characters is the conservative
    # reading of that window rather than the optimistic one. Words that do not
    # fit are excluded and say so through `ext.vocab_effective`; the budget is
    # never allowed to be silent.
    VOCAB_PROMPT_CHARS: int = _env("VOCAB_PROMPT_CHARS", 640)
    SAMPLE_RATE: int = 16_000          # whisper + silero both want 16 kHz mono
    VAD_FRAME: int = 512               # silero v5 requires exactly 512 @ 16 kHz

    # How long a pause has to last before we look at what you said. This is no
    # longer the turn-end decision, only the trigger to ask the question — so it
    # can be short. The patience that used to live here now lives in
    # CONTINUATION_SILENCE_MS, and is spent only on sentences that need it.
    # 450 was too short in practice, and not because the gate was wrong — because
    # the question it opens can't always be answered. Speak in whole sentences
    # and the words look finished at every full stop you make, so a breath
    # between two sentences of the same thought reads as a completed turn and it
    # starts talking over the rest of it. No word list fixes that; the sentence
    # really is complete. Only the clock knows you were still going. 800 is past
    # a breath and still well inside the old flat 1100.
    # It is now also only the COLD-START value for that floor, and only when
    # RHYTHM is off. See rhythm.py: how long someone pauses mid-thought is a
    # property of their state in the moment, not of the language, so the floor
    # is measured from the user's own speech rather than picked.
    END_OF_TURN_SILENCE_MS: int = _env("END_OF_TURN_SILENCE_MS", 800)
    # Semantic endpointing: decide from the transcript, not the clock alone.
    # Off = the old behaviour, where END_OF_TURN_SILENCE_MS alone ends the turn.
    SEMANTIC_ENDPOINT: bool = _env("SEMANTIC_ENDPOINT", True)
    # ...and ask it IN THE LISTEN LOOP, against the live partial, rather than
    # only after the utterance has already been released.
    # This is the difference between holding a turn open and re-opening one. The
    # post-hoc check below (CONTINUATION_SILENCE_MS) still exists and is still
    # worth having, but it can only run once the gate has ALREADY fired: the
    # utterance is closed, the audio released, the transcript final. Everything
    # it then buys is a second utterance stitched onto the first. The partial is
    # already streaming while the user talks — the rolling tail publishes an agreed
    # prefix every ASR_TAIL_MS — so the same question can be asked before the
    # turn ends at all, and answered by simply not ending it.
    #
    # Set 0 to go back to deciding only after the fact.
    SEMANTIC_ENDPOINT_LIVE: bool = _env("SEMANTIC_ENDPOINT_LIVE", True)
    # When the partial reads FINISHED, fire sooner than the floor. Expressed as
    # a fraction of the floor rather than an absolute value so it tracks the user's
    # rhythm too: a clean sentence from someone talking fast should land faster
    # than a clean sentence from someone talking slowly.
    #
    # This is the half that makes the system feel quicker rather than more
    # patient. Every previous attempt to speed up end-of-turn did it by
    # shortening the wait for EVERY turn, which is why they all had to be
    # reverted — the fast turns and the slow ones were sharing one number. Only
    # turns whose words say they are finished pay the short wait.
    # This was briefly raised to 1.0 — switching the early fire off
    # entirely — and is back at 0.6 now the reason has been fixed properly.
    # Read off 3164 turn-log rows: the
    # early fire was not free when it failed, because a prosody veto on the
    # shortened clock latched for the whole rest of the pause. An early "no" at
    # ~740 ms therefore meant "wait for the wall at ~3700 ms", not "wait for
    # the floor at ~1230 ms" — a median 2543 ms penalty on 121 early vetoes
    # against a median 420 ms head start on 314 early commits, so the speed
    # feature was 2.6× net negative on the wall-only ledger.
    #
    # That was a defect in `Ears._prosody_gate`, not in this number, and it is
    # fixed there: an early veto now re-asks once when the silence reaches the
    # real floor, at the ordinary SMART_TURN_EAGERNESS. 0.6 buys the head start
    # again, and the failure costs the floor rather than the wall — which is
    # what `_end_of_turn_frames`' docstring claimed all along.
    #
    # If you do reach for 1.0 as a stopgap again, know that it is not a free
    # one: scripts/test_turnstate.py derives its shortened clock from this
    # value, so at 1.0 the shortened clock IS the floor and 14 checks fail.
    # That is the suite telling the truth, not a stale test.
    #
    # Stays fixed: converting it needs a cutoff row joined to the specific
    # early ask it indicts, and today's cutoff row (session.py) carries no
    # such link — only `path`/`since_last_turn_ms`, matched to a commit by
    # timestamp adjacency, not a real join.
    END_OF_TURN_COMPLETE_FACTOR: float = _env("END_OF_TURN_COMPLETE_FACTOR", 0.6)
    # When the partial reads UNFINISHED: how much extra silence to grant past
    # the ordinary floor before giving up and asking the gate to look again.
    #
    # This used to be a flat millisecond ceiling, defaulted to 0 (never look
    # again — no upper bound at all), on the reasoning that "Right now what we
    # need is" is not a finished thought after two seconds and is not one
    # after ten, so no fixed number is honest. That reasoning is still right
    # about the THOUGHT; it was wrong about what the 0 did to the MACHINERY.
    # `_end_of_turn_frames` returning inf does not just hold the turn open —
    # it keeps `_prosody_gate` from being called at all, and BOTH the wall
    # and the floor re-ask live inside that function. So an early veto whose
    # partial then read dangling went dark until the outer wall, unbroken:
    # an unbroken stall found 36% of walls were exactly this, a median of about
    # 3 s of pure silence with zero slack.
    # So this is a real bound now, not a switch. Expressed as a MULTIPLE of
    # the LEARNED rhythm floor (rhythm.py) rather than a flat figure, because
    # a flat figure is exactly the thing rhythm.py exists to replace — how
    # long a mid-sentence pause deserves depends on how the user is talking
    # now, not on a number picked once and left. This does not commit
    # anything early: it only restores the gate's ability to be ASKED again.
    # A genuinely unfinished sentence still gets vetoed at that ask and holds
    # on to the wall exactly as before; what changes is that the wall and the
    # re-ask are reachable again instead of bypassed.
    END_OF_TURN_INCOMPLETE_FLOOR_MULT: float = _env(
        "END_OF_TURN_INCOMPLETE_FLOOR_MULT", 1.5)
    # The hard backstop behind the multiplier above, independent of trusting
    # the floor to stay in bounds elsewhere: even if the learned floor were
    # to drift all the way to its own ceiling (RHYTHM_MAX_FLOOR_MS, 1500ms
    # today), the bound this produces must land comfortably clear of that
    # ceiling — not equal to it — so the old unconditional hold cannot come
    # back by the floor drifting. 2250ms is 750ms clear of RHYTHM_MAX_FLOOR_MS
    # and, at every floor value the tracker can produce, sits below the wall
    # (SMART_TURN_WALL_MS / _WALL_FLOORS), so the gate is always re-asked
    # with real room to spare before the turn would be forced anyway.
    END_OF_TURN_INCOMPLETE_MAX_MS: int = _env(
        "END_OF_TURN_INCOMPLETE_MAX_MS", 2250)
    # How long `_load_ears` waits on the weight prefetch thread before
    # giving up and loading Whisper with whatever is on disk right now
    # (graceful-failure audit G9): the join used to be unconditional, so a
    # trickling network held "warming up" — and everything `start()` still
    # has to do after it — open indefinitely. Minutes, not seconds: a real
    # ~2.3GB transfer in progress should be allowed to finish rather than
    # being cut off for looking merely slow.
    EARS_WEIGHTS_JOIN_TIMEOUT_S: float = _env(
        "EARS_WEIGHTS_JOIN_TIMEOUT_S", 300.0)

    # ---- prosodic endpointing (turn_model.py) -------------------------------
    # Smart Turn v3: a waveform classifier asked once per pause candidate, at
    # the moment the gate above would commit. It hears the one thing the text
    # endpoint admits it cannot — a complete-looking sentence said with the
    # pitch still up — and it can only VETO a commit, never force one. Off =
    # the gate commits exactly as before.
    SMART_TURN: bool = _env("SMART_TURN", True)
    SMART_TURN_MODEL: str = _env("SMART_TURN_MODEL", "pipecat-ai/smart-turn-v3")
    SMART_TURN_FILE: str = _env("SMART_TURN_FILE", "smart-turn-v3.2-cpu.onnx")
    # The commit threshold, named eagerness to match the Pipecat/LiveKit
    # vocabulary: p_finished at or above this commits, below it vetoes. So
    # HIGHER waits longer and lower jumps in sooner — the name reads the other
    # way round and has misled two diagnoses; the code is `commit = p >= bar`
    # and it is the code that is right. Deliberately a config value and not
    # a constant — the turn log exists so this number gets argued with from
    # data, and the bounded adaptation loop will eventually move it itself.
    # Raised from 0.5, from the log rather than by argument. 0.5
    # is the point of MAXIMUM uncertainty, and treating "I don't know" as a
    # decision is how p=0.5098 committed over the user mid-thought. Of 202 logged
    # commits, 181 scored ≥0.80 in a dense mass and 21 were spread thinly from
    # 0.51 to 0.799; the vetoes all sit below 0.49. The band between is the
    # model abstaining. A veto only HOLDS — the wall still ends the turn — so
    # the cost of raising this is a wait, and the cost of not raising it was a
    # reply spoken over the user. See floor.commit_threshold.
    # It applies only in the LEADING state: when the user is interrupting us, or
    # answering a question we asked, the veto is off entirely and this number
    # is not consulted. A short utterance means the opposite thing there.
    SMART_TURN_EAGERNESS: float = _env("SMART_TURN_EAGERNESS", 0.8)
    # ...and this stays the INSTRUCTED CENTRE. Design §2.12.4 puts a learned
    # offset beside it (`vori/eagerness.py`), and the two are deliberately
    # separate numbers: the slider and the `eagerness` verb write the line
    # above, the loop writes only the offset, and `floor.commit_threshold`
    # asks `eagerness.bar()` for the sum. A value the user set is therefore never
    # overwritten by anything automatic, which is the promise
    # the false-interrupts study was written about.
    #
    # Off by default. The learner observes and reports either way — every
    # raise, and every replay's verdict, lands in the turn log as an
    # `outcome: "eagerness"` row — but its offset only reaches the live bar
    # when this is on. A loop that changes how long vori waits before
    # speaking should be switched on deliberately, after the shadow rows
    # have been read: `python scripts/test_eagerness_replay.py`.
    EAGERNESS_ADAPT: bool = _env("EAGERNESS_ADAPT", False)
    # The cross-session offset, clamped to ±1 step at session start so a bad
    # evening is not tomorrow's opening position (RHYTHM_MAX_START_MS's
    # argument). Same never-fatal shape as RHYTHM_PRIOR_PATH.
    EAGERNESS_OFFSET_PATH: str = _env(
        "EAGERNESS_OFFSET_PATH", str(_paths.home() / "eagerness.json"))
    # ...and a second, higher bar when the SEMANTIC gate has already shortened
    # the clock. The three judges are an AND chain — floor, then words, then
    # prosody — and prosody never bypasses the floor. But when the partial read
    # "done" the required silence was cut to END_OF_TURN_COMPLETE_FACTOR of the
    # floor, and asking prosody to sign off on that shortened clock is a
    # different question from asking it to confirm a full one.
    # Both gates passed by the narrowest possible margin on the
    # same pause, in the same direction — the words said "finished" so the
    # clock dropped 1836 ms → 1120 ms, and the model then cleared 0.50 with
    # 0.5098. Neither call is indefensible alone. Two independent
    # barely-above-chance judgements must not be allowed to multiply into a
    # confident one, so the second gate's bar rises when the first has already
    # conceded ground. Also the bar applied after a confident recent veto.
    #
    # 0.92 sits inside the dense mass of the commit distribution.
    # The second half of that justification used to read "and the
    # 27% that don't wait the full floor rather than losing the turn." That was
    # simply not true of the code — a veto latched `_asked_this_pause` and the
    # next thing that could end the turn was the wall at ~3× the floor. It is
    # true now: `_prosody_gate` re-asks once at the floor, at the ordinary bar.
    # The other half aged badly too — 73% clearing this bar has fallen to 47%
    # (314/663 all-time). Leaving 0.92 alone anyway, because with the re-ask in
    # place a veto here costs the rest of the floor rather than the turn, and
    # lowering the bar for a SHORTENED clock is the failure above.
    # The place to be generous is the second ask, where the clock is satisfied.
    #
    # Stays fixed: same missing join as END_OF_TURN_COMPLETE_FACTOR (a cutoff
    # row is never attributed to the early ask it indicts) — and even with
    # that link, `endpoint.is_complete` returns a bool, not a score, so there
    # is no words-gate confidence to weigh against this bar's misses.
    SMART_TURN_EAGERNESS_EARLY: float = _env("SMART_TURN_EAGERNESS_EARLY", 0.92)
    # Hysteresis. The same pause scored 0.0164 and then 0.5098 2.4 s apart,
    # and nothing the user was doing changed in between — that is sampling noise on
    # a model whose 8 s window is sliding over a growing silence. A veto at or
    # below CONFIDENT, within HYSTERESIS_MS, raises the bar for the next
    # commit instead of being forgotten.
    #
    # Stays fixed: this only ever makes the gate hold longer, and the turn
    # log has no outcome for "held too long" — `cutoff` is the only recorded
    # error and it fires exclusively on committing too early. Nothing today
    # could tell a loop this bar is too strict.
    SMART_TURN_VETO_CONFIDENT: float = _env("SMART_TURN_VETO_CONFIDENT", 0.2)
    # Stays fixed: same gap as SMART_TURN_VETO_CONFIDENT above it — no logged
    # outcome ever marks a hysteresis-extended hold as having run too long.
    SMART_TURN_HYSTERESIS_MS: int = _env("SMART_TURN_HYSTERESIS_MS", 3000)
    # The veto ceiling, all three halves relative rather than absolute. A model
    # stuck on "incomplete" must never hang the session:
    #  - the WALL: continued silence at which the turn commits regardless of
    #    the verdict — max(WALL_MS, floor × WALL_FLOORS), so a deliberately
    #    slow speaker's stretched floor stretches the wall with it;
    #  - the CAP: vetoed PAUSES in one utterance after which the gate stands
    #    down and commits at the floor, because a model that has said "not
    #    done" this many times about one turn has stopped being evidence. Note
    #    pauses, not inferences: a pause vetoed early and again at the floor
    #    (see `_prosody_gate`) is one turn held, and counting it twice would
    #    make this 3 behave like 1.5.
    #  - the HOLD: wall-clock since this utterance's FIRST veto. The other two
    #    bounds both missed a 22-second hold — the wall
    #    measures one continuous silence and the user kept closing it with more
    #    speech, and the cap counts vetoes with no clock on them. A pure
    #    backstop, set generously: in states 1 and 3 the veto is off entirely,
    #    so this only ever fires in the state where holding is correct.
    #
    # Adaptive since T2b.3 (design §2.12.5): this value is now the CENTRE of
    # a measured range rather than the number the gate reads. It is the cold
    # start and the fallback with SMART_TURN_WALL_ADAPTIVE off; the live term
    # is `Ears.wall` (vori/wall.py), bounded by the two constants below.
    SMART_TURN_WALL_MS: int = _env("SMART_TURN_WALL_MS", 2500)
    # The range the measured absolute term lives in, and the only place the
    # safety of adapting it is stated. Below 1500ms the wall stops being a
    # backstop at all on a short floor; above 4000ms it is longer than any
    # firing the log has ever recorded as useful.
    SMART_TURN_WALL_MIN_MS: int = _env("SMART_TURN_WALL_MIN_MS", 1500)
    SMART_TURN_WALL_MAX_MS: int = _env("SMART_TURN_WALL_MAX_MS", 4000)
    # Off puts `Ears.wall` back to a constant at SMART_TURN_WALL_MS, which is
    # exactly the pre-T2b.3 behaviour. A gate that tunes itself needs a
    # switch that is not a code edit.
    SMART_TURN_WALL_ADAPTIVE: bool = _env("SMART_TURN_WALL_ADAPTIVE", True)
    # How far toward the measured target one qualifying firing may move it,
    # and how many milliseconds any single firing may move it at all. Both
    # directions are capped here, unlike the floor's: see vori/adaptive.py
    # property 3 and vori/wall.py on why this constant's descent does not get
    # the free fall the floor's does.
    SMART_TURN_WALL_ADAPT: float = _env("SMART_TURN_WALL_ADAPT", 0.25)
    SMART_TURN_WALL_MAX_DRIFT_MS: int = _env("SMART_TURN_WALL_MAX_DRIFT_MS", 60)
    # The target is this percentile of the dead air measured across the last
    # SMART_TURN_WALL_WINDOW qualifying firings, and it does not move until
    # there are SMART_TURN_WALL_MIN_FIRINGS of them. Low, because the whole
    # finding behind T2b.3 is that the dead air was waste.
    SMART_TURN_WALL_PERCENTILE: float = _env("SMART_TURN_WALL_PERCENTILE", 25.0)
    SMART_TURN_WALL_WINDOW: int = _env("SMART_TURN_WALL_WINDOW", 12)
    SMART_TURN_WALL_MIN_FIRINGS: int = _env("SMART_TURN_WALL_MIN_FIRINGS", 4)
    # The raise signal: the user started talking again within this long of a
    # wall-terminated turn, i.e. the wall cut the user off. Measured at 0 of 103,
    # which is why the stretch below is allowed to be large — it will almost
    # never fire, and when it does it is the only evidence in the system that
    # this number is too small.
    SMART_TURN_WALL_RESUME_MS: int = _env("SMART_TURN_WALL_RESUME_MS", 1000)
    SMART_TURN_WALL_STRETCH: float = _env("SMART_TURN_WALL_STRETCH", 1.5)
    # The cross-session prior, same shape as RHYTHM_PRIOR_PATH: without one a
    # qualifying firing is rare enough (a few per session) that the range
    # would be decorative. The start clamp is the mirror image of
    # RHYTHM_MAX_START_MS — for the floor the un-evidenced risk is starting
    # too PATIENT, for the wall it is starting too EAGER, so a stored value
    # below this is raised back to it and each session re-earns the bottom of
    # the range.
    SMART_TURN_WALL_MIN_START_MS: int = _env("SMART_TURN_WALL_MIN_START_MS", 2000)
    SMART_TURN_WALL_PRIOR_PATH: str = _env(
        "SMART_TURN_WALL_PRIOR_PATH", str(_paths.home() / "wall.json"))
    SMART_TURN_WALL_PRIOR_ADAPT: float = _env("SMART_TURN_WALL_PRIOR_ADAPT", 0.2)
    # 3.0 → 2.0. The multiplier itself was never reasoned: it
    # was born fully formed in 9e6b5bb, the SAME commit that
    # created the turn log the eagerness thresholds above cite by row count —
    # so it was chosen with no data, and it sat unexamined while the other two
    # thresholds were actively re-tuned. No decision record, note or doc
    # discusses the
    # value; the pre-implementation spec names the 2500ms absolute term and
    # says nothing about a scale factor.
    # Measurement shows the wall as it
    # actually fires: 253 of 272 firings (93%) sit in one unbroken silence
    # from the last veto to the wall — the user had already stopped, not merely
    # paused — at a median 2688ms of pure dead air, 839s over the era. The
    # safety case for moving it: 0 of 103 wall-terminated turns had the user
    # resume speaking in the following second. The wall has never once cut
    # the user off mid-thought. 2.0 saves a median 1302ms on 259 of 272 firings,
    # ~45s/day, and at the user's measured ~1459ms floor moves the wall from 4377ms
    # to 2918ms.
    #
    # Two caveats carried forward rather than buried: the note's cut-off
    # attribution throughout uses a 20s adjacency heuristic, not a hard join;
    # and the mid-thought-pause evidence is censored at roughly 1× the floor
    # by the two-ask rule in `_prosody_gate`, so 2.0's safety margin rests on
    # the 0/103 wall-resumption result above rather than on the veto table.
    #
    # Stays 2.0 and stays FIXED, and this one is a structural rule rather
    # than a missing error signal. The wall is `max(absolute, floor × this)`
    # and the absolute term became adaptive in T2b.3; a second adaptive term
    # inside the same `max()` would make the wall unattributable — no log
    # row, and no person, could ever again say which of the two moved it.
    # `scripts/test_wall.py` asserts that this is read straight off CFG at
    # exactly one site and reaches nothing adaptive. If that assertion is in
    # your way, the thing to change is the design, not the test.
    SMART_TURN_WALL_FLOORS: float = _env("SMART_TURN_WALL_FLOORS", 2.0)
    # Stays fixed: a capped pause commits (ears.py's "cap" row) without another
    # `predict()` call, so there is no p sample for the ask the cap prevented —
    # the counterfactual this would need to move on was never taken.
    SMART_TURN_VETO_CAP: int = _env("SMART_TURN_VETO_CAP", 3)
    # Stays fixed: same gap as SMART_TURN_VETO_CAP — a "hold-wall" commit is
    # logged without a further `predict()` call, so the ask the hold prevented
    # has no recorded p to learn from either.
    SMART_TURN_HOLD_MS: int = _env("SMART_TURN_HOLD_MS", 8000)
    # Trailing silence handed to the model is trimmed to this. Its training
    # data ends shortly after the speech does; a pause candidate arrives with
    # a floor's worth of silence attached, and re-judging ever-longer silence
    # would drift the input away from anything the model has seen.
    # Stays fixed: the right value is a property of Smart Turn v3's own
    # training distribution, not of anything vori logs about the user — the signal
    # that would justify moving it is the model's training/eval data, which
    # this codebase does not have.
    SMART_TURN_TAIL_TRIM_MS: int = _env("SMART_TURN_TAIL_TRIM_MS", 240)
    # Every ask, one JSONL row: probability, threshold, outcome, latency —
    # plus the downstream "cutoff" rows the session writes when a commit
    # turns out to have been wrong. The file the eagerness threshold is tuned
    # from; without it every adjustment is guesswork.
    TURN_LOG: bool = _env("TURN_LOG", True)
    TURN_LOG_PATH: str = _env(
        "TURN_LOG_PATH", str(_paths.home() / "turn-log.jsonl"))

    # ---- every discarded utterance, with its reason (drops.py) --------------
    # The turn log above records the endpointer's DECISIONS. This one records
    # what happened to the audio afterwards, and it exists because of a real
    # failure: two turns were committed at p=0.95 and p=0.98 and
    # neither reached the model, with no trace anywhere on disk of which gate
    # ate them. Every drop site now writes a row here — including the ones
    # behaving correctly, because "which gates fired just now" is only a
    # question you can answer if the correct ones logged too.
    DROP_LOG: bool = _env("DROP_LOG", True)
    DROP_LOG_PATH: str = _env(
        "DROP_LOG_PATH", str(_paths.home() / "drop-log.jsonl"))
    # A drop that had WORDS in it is a lost turn and also goes into the session
    # transcript, where the user actually reads. A drop with no words is a door or a
    # cough — real evidence, but not worth putting in front of the user.
    DROP_LOG_TRANSCRIPT: bool = _env("DROP_LOG_TRANSCRIPT", True)

    # ---- every ADDRESSING verdict, right or wrong (addressing.py) ----------
    # The measurement traded for turning ADDRESSING on by default (see
    # ADDRESSING above): one JSONL row per classification — armed or
    # abstained, addressed or not — with the FULL text, never truncated. A
    # verdict with no words behind it is useless for what this file exists
    # to do, which is reading the misses back. Same append-only,
    # never-fatal shape as DROP_LOG and TURN_LOG above.
    ADDRESSING_LOG: bool = _env("ADDRESSING_LOG", True)
    ADDRESSING_LOG_PATH: str = _env(
        "ADDRESSING_LOG_PATH", str(_paths.home() / "addressing-log.jsonl"))

    # ---- every task state transition, forever (tasklog.py) ------------------
    TASK_LOG_PATH: str = _env(
        "TASK_LOG_PATH", str(_paths.home() / "task-log.jsonl"))

    # ---- every state-socket handshake (state/log.py) ------------------------
    # The resync diagnosis: every log above is voice, turn-taking
    # or remote signalling, and NOTHING recorded what the state protocol did
    # to a reconnecting page. A protocol bug that had been silently freezing
    # the tasks board across session restarts took a day to find by reading
    # code paths; one row per hello — what the client claimed, what this
    # process holds, which slices were suppressed and whether the claim was
    # even about this process — makes the same question a grep. Bookkeeping
    # only: slice names, integers and a boolean, never slice content.
    STATE_LOG: bool = _env("STATE_LOG", True)
    STATE_LOG_PATH: str = _env(
        "STATE_LOG_PATH", str(_paths.home() / "state-log.jsonl"))

    # ---- who holds the floor (floor.py) -------------------------------------
    # "Is this turn finished?" has an opposite correct answer depending on who
    # currently holds the floor, and asking it as one question is the bug
    # behind both endpoint failures. Four states (the fourth,
    # CONTINUING); see floor.py for the reasoning and the log rows.
    TURN_FLOOR_STATES: bool = _env("TURN_FLOOR_STATES", True)
    # INTERRUPT — we are speaking or working, so anything the user says is a bid for
    # the floor. Not the learned floor: that number is measured from the user's
    # conversational rhythm, and interrupting speech is clipped and urgent by
    # construction (rhythm.py refuses to learn from it for exactly this
    # reason). The prosody veto is off here too, so this clock is the only
    # thing between "the user made a noise over us" and "the session has their words
    # and can kill the audio".
    # Originally 500 to tolerate pauses between phrases while interrupting; the
    # post-hoc `_await_continuation` net stitches a turn cut in two — being
    # early costs a stitch, being late costs seconds of being ignored. However,
    # 500 overcorrected: conversational floors in LEADING run well above one
    # second, and the flat 500ms interrupt floor ended turns mid-thought while
    # we were replying. 900ms sits near the LEADING floor rather than far below
    # it. The proper fix — restoring the prosody veto once an interruption is
    # established, rather than disabling it for the entire INTERRUPTING state —
    # landed as TURN_AWAIT_MAX_WORDS / `_fast_path_ok` below: past that
    # withdrawal clause the state reverts to LEADING and the veto, the learned
    # floor and the semantic hold are all back in force.
    TURN_FLOOR_INTERRUPT_MS: int = _env("TURN_FLOOR_INTERRUPT_MS", 900)
    # ANSWERING — we asked a closed question and are waiting. "Yes", "go
    # ahead", "no", "do it" are COMPLETE turns here and score as fragments on
    # every gate built for the opposite case. Same value as INTERRUPT, kept as
    # a separate knob because the reasons differ and they will want to move
    # apart: this one wants to go lower, that one probably does not.
    TURN_FLOOR_ANSWER_MS: int = _env("TURN_FLOOR_ANSWER_MS", 500)
    # How long an utterance may be and still count as an accelerated bid —
    # ANSWERING or INTERRUPT alike. Re-asked against the growing partial, not
    # decided when the utterance opens: you cannot know in advance whether the user
    # is saying "yes" or "yes, but only the first part, because...". Past
    # this the state hands straight back to the ordinary floor and the
    # ordinary gate.
    # This is the clause that makes states 1 and 3 safe rather than a hair
    # trigger, and it is why nothing here can cut the user off: only an utterance
    # that has ALREADY stayed short is ever accelerated. But word count alone
    # is not enough on its own — see `Ears.turn_floor_state` for the
    # `endpoint_state` check that now runs alongside it.
    # 3 → 2. A three-word fragment
    # before this change) held the fast path armed; the withdrawal test was
    # `words > 3`, so `3 > 3` was False, and the user was cut off 500ms later
    # against a learned floor of 1459ms. A DURATION cut was tested on top of
    # the word count instead of
    # tightening it, and killed it: the 1–2 word distribution is unimodal
    # (no second hump), thinking-shaped fillers are FASTER than genuine bids
    # at every percentile, and duration predicts a cut-off at only AUC 0.560
    # (95% CI [0.451, 0.665], spans 0.5). The word count is now 2, and the
    # `endpoint_state` check catches the 3-word case duration could not: AUC
    # 0.650, 60.3% vs 26.5% cut-off, CI clear of 0.5 — because it is computed
    # at the decision point already and was simply being thrown away.
    #
    # No longer kept equal to barge._MAX_BACKCHANNEL_WORDS (3) on purpose:
    # that window governs a different question (is this a nod or a turn) and
    # was not part of this fix. The two are allowed to disagree.
    TURN_AWAIT_MAX_WORDS: int = _env("TURN_AWAIT_MAX_WORDS", 2)

    # ---- the floor, learned from the user (rhythm.py) ----------------------------
    # Measure their own within-utterance pauses and set the floor clear of them,
    # continuously, over a rolling window of the last few utterances. Off =
    # END_OF_TURN_SILENCE_MS is the floor, flat, as it was.
    RHYTHM: bool = _env("RHYTHM", True)
    # How many recent utterances the window holds. Utterances rather than gaps,
    # so one long rambling turn cannot fill the window and speak for the last
    # ten minutes by itself. Small on purpose: the whole point is to track the user's
    # state NOW — how they are talking now, not this month — and a long
    # window smears exactly the signal being asked for.
    RHYTHM_WINDOW: int = _env("RHYTHM_WINDOW", 8)
    # How fast the floor chases the window. High, because the cold-start prior
    # has to be left behind within a minute or two of real speech: at 0.35 the
    # prior retains 18% of its weight after four utterances and 4% after eight.
    RHYTHM_ADAPT: float = _env("RHYTHM_ADAPT", 0.35)
    # Which end of the user's pause distribution the floor is set from. A mean sits in
    # the middle, which cuts off about half of the user's phrase boundaries.
    # The floor has to clear the user's LONG
    # pauses to be worth anything.
    RHYTHM_PERCENTILE: float = _env("RHYTHM_PERCENTILE", 90.0)
    # ...and then some, because sitting exactly on the observed long pause means
    # the next slightly longer one fails.
    RHYTHM_HEADROOM: float = _env("RHYTHM_HEADROOM", 1.6)
    # Clamps. The low one keeps a fast, clipped stretch of speech from driving
    # the floor under what ASR and the partial can actually keep up with; the
    # high one bounds how far a run of cut-off penalties can push it.
    RHYTHM_MIN_FLOOR_MS: int = _env("RHYTHM_MIN_FLOOR_MS", 350)
    # 2500 → 1500. The ceiling was set as a runaway guard and
    # got reached as a working value: one evening of long, considered
    # sentences with pauses inside them walked the floor from 1179 (stable for
    # three days) to a pinned 2500, and every turn then spent 2–2.5 s before
    # the question "is the user done" was even asked — a large share of the measured
    # 6.5 s median from their last word to our first sound.
    # 1500 rather than the 800–1000 first suggested, because 1179 is PROVEN to
    # work and 800 is below anything that has been shown to: undershooting
    # means cutting the user off mid-thought, which is the worse failure of the two
    # and the one this whole module was written to stop. 1500 leaves real
    # headroom over the proven value and still costs a second less than 2500.
    RHYTHM_MAX_FLOOR_MS: int = _env("RHYTHM_MAX_FLOOR_MS", 1500)
    # A ceiling alone was not enough: what was wrong was the RATE. One evening
    # moved the floor most of the way to its ceiling, and no single evening
    # should be able to. The learned floor may RISE by at most this much per
    # accepted utterance — falling is unconstrained, because being too short
    # is self-correcting (the user gets cut off, `penalise` stretches) while being
    # too long is silently paid on every turn and never complains.
    #
    # `penalise` is deliberately exempt. An actual cut-off is direct evidence
    # rather than a drifting estimate, and its whole design is to move fast.
    RHYTHM_MAX_RISE_MS: int = _env("RHYTHM_MAX_RISE_MS", 60)
    # What a session is allowed to START from. Distinct from the ceiling: the
    # ceiling bounds a live estimate that is being fed evidence, this bounds a
    # number carried in from a file with no evidence behind it at all. A
    # session that opens at an old drifted value spends its first minutes
    # slow before measurement pulls it back, and that is exactly the "carried
    # forward blindly" failure. Above this the prior is clamped, out loud.
    RHYTHM_MAX_START_MS: int = _env("RHYTHM_MAX_START_MS", 1300)
    # How many gaps the window needs before it is trusted over the prior.
    RHYTHM_MIN_GAPS: int = _env("RHYTHM_MIN_GAPS", 3)
    # What a cut-off costs. Multiplicative and compounding: being told twice in
    # a row that we are talking over the user is much stronger evidence than being
    # told once, and a linear bump would need a dozen rounds to reach where two
    # rounds of this gets to. See `Rhythm.penalise`.
    RHYTHM_CUTOFF_STRETCH: float = _env("RHYTHM_CUTOFF_STRETCH", 1.5)
    # The cross-session prior — the cold-start value for the first minute, and
    # nothing more. Written as a slow EMA so it stays a long-run number rather
    # than "wherever the last session happened to end up".
    RHYTHM_PRIOR_PATH: str = _env(
        "RHYTHM_PRIOR_PATH", str(_paths.home() / "rhythm.json"))
    RHYTHM_PRIOR_ADAPT: float = _env("RHYTHM_PRIOR_ADAPT", 0.05)
    # Extra quiet demanded when the words say you're mid-thought ("...so", "uh").
    # Total patience on a dangling sentence is this plus the trigger above —
    # deliberately MORE than the old flat value, because those are exactly the
    # turns that used to get cut off.
    CONTINUATION_SILENCE_MS: int = _env("CONTINUATION_SILENCE_MS", 1000)
    # Stop extending forever if you keep trailing off. After this much total
    # holding, send what we have rather than listen indefinitely.
    MAX_CONTINUATION_MS: int = _env("MAX_CONTINUATION_MS", 4000)
    # The accumulator's debounce: a
    # COMPLETE sentence still waits this long before it is sent, and anything
    # said inside the window is appended and the timer restarted — so "look at
    # the auth file… actually the router bit" reaches the model as ONE request
    # instead of two competing ones, and the failure mode (follow-on
    # speech overwriting the task it was following) cannot happen. The price is
    # this much added wait on every clean turn, which the spec accepts with
    # open eyes: the alternative was request thrashing that spiked
    # time-to-first-token to eleven seconds. ~1s is the spec's number; 0 turns
    # the debounce off entirely and restores send-on-complete.
    TURN_DEBOUNCE_MS: int = _env("TURN_DEBOUNCE_MS", 1000)
    # The debounce's own hard stop, mirroring MAX_CONTINUATION_MS: keep
    # appending as long as the user keeps talking, but past this much total holding
    # the buffer flushes regardless — an accumulator with no ceiling is a
    # machine that can be talked into never answering.
    TURN_DEBOUNCE_MAX_MS: int = _env("TURN_DEBOUNCE_MAX_MS", 6000)
    # Ignore blips: a turn needs this much actual voiced audio to count at all.
    MIN_UTTERANCE_MS: int = _env("MIN_UTTERANCE_MS", 350)
    # Hard stop so a stuck mic can't record forever. It is a backstop, not a
    # budget for how long you're allowed to think out loud: at 90 s it was
    # closing utterances mid-word on a long explanation. Raised because
    # INCREMENTAL_ASR removed the reason it had to be low — a long turn no
    # longer means a long wait after you stop.
    MAX_UTTERANCE_MS: int = _env("MAX_UTTERANCE_MS", 300_000)
    # Transcribe a long utterance in pieces while you are still talking, rather
    # than doing all of it once you stop. Those cycles are idle anyway.
    INCREMENTAL_ASR: bool = _env("INCREMENTAL_ASR", True)
    # A silence run this long is a safe place to cut: comfortably a gap between
    # words, and far short of END_OF_TURN_SILENCE_MS, so cutting here says
    # nothing about whether you've finished. It is not an endpoint decision.
    ASR_CHUNK_GAP_MS: int = _env("ASR_CHUNK_GAP_MS", 400)
    # Below this there is nothing to gain — a short turn is transcribed in one
    # pass, as before. Was 7000, which optimised for the original purpose
    # (bounding the wait after a LONG turn) and starved the new one: the live
    # partial only moves for certain when a chunk commits, so a seven-second
    # floor meant the prompt sat empty through most ordinary sentences. Two
    # seconds commits at the first natural gap in normal speech; the per-chunk
    # Whisper cost stays off the critical path either way, because chunks are
    # transcribed while you're still talking.
    ASR_CHUNK_MIN_MS: int = _env("ASR_CHUNK_MIN_MS", 2000)
    # Between gaps, re-transcribe the audio since the last cut on this cadence
    # and show only the prefix the last two passes agree on (LocalAgreement-2).
    # Agreement needs two passes, so the first words land about two ticks after
    # you start — 700 puts that near a second and a half, and each pass is a
    # skip-if-busy forecast that never queues ahead of real transcription.
    ASR_TAIL: bool = _env("ASR_TAIL", True)
    ASR_TAIL_MS: int = _env("ASR_TAIL_MS", 700)
    # Keep a little audio from before the trigger so the first word isn't clipped.
    PREROLL_MS: int = _env("PREROLL_MS", 320)
    VAD_THRESHOLD: float = _env("VAD_THRESHOLD", 0.5)

    # ---- barge-in (Phase 4) ------------------------------------------------
    # Every BARGE_* and DUCK_* constant below stays fixed. Barge-in is a
    # different ledger — `barge.jsonl` — and it does not exist yet: BARGE_LOG
    # today only writes debug lines to the console (ears.py, session.py), not
    # a JSONL row a loop could replay. Converting these constants is its own
    # project, named here so the absence is deliberate rather than an oversight.
    #
    # The mic stays open while Kokoro talks. With earphones there's no echo path,
    # so this is just about not tripping on room noise. Both bars are raised
    # while audio is playing: more confident VAD, and sustained speech, not a blip.
    BARGE_IN: bool = _env("BARGE_IN", True)
    # Was 0.88 against a normal bar of 0.5, because crossing it killed the reply
    # outright and a false trigger cost you the whole answer. With DUCK_ON_BARGE_IN
    # the trigger no longer decides anything — it ducks and asks — so false
    # positives are cheap and this can sit near normal speaking confidence.
    # Raise it back toward 0.88 if you turn ducking off.
    #
    # 0.65 was too eager in speaker mode: leaked echo cleared it several times
    # in a single reply, and each trigger is audible as a dip even when it is
    # correctly thrown away afterwards. The duck is cheap, but it isn't free.
    #
    # 0.78 still tripped on ordinary room noise mid-reply, and a duck you didn't
    # cause reads as a fault however cheap it is to undo. Sitting above normal
    # speaking confidence costs a fraction of a second on a deliberate cut-in and
    # buys back the dips you never asked for.
    #
    # 0.85 proved too high in use: ordinary-volume interjections were dropped,
    # and you had to raise your voice to be heard at all. Being ignored
    # is a worse fault than a dip you didn't ask for, and the echo text match now
    # runs ahead of the timbre tests, so a false trigger that IS us gets caught
    # by the words instead of riding on this threshold alone.
    # 0.78 → 0.5, and this one is a change of KIND rather than another move
    # along the same axis. Read the paragraph below: this number has been set
    # to 0.88, 0.65, 0.78, 0.85 and 0.78 again, and every move fixed one thing
    # by breaking another. That is the signature of a threshold being asked a
    # question it cannot answer.
    # The question it was being asked is "is this the user interrupting me". It
    # cannot answer that, because it is a VAD confidence and our own echo is
    # speech — genuinely, physically speech, played through a speaker. No
    # confidence value separates the user's voice from a recording of ours; the level
    # test against the measured echo floor does that, and the words do it
    # better still.
    # So this stops trying to answer it and answers a much easier one instead:
    # "did a human-shaped sound just happen". That is what 0.5 means — the same
    # bar an ordinary utterance clears when nothing is playing. Crossing it now
    # buys a DUCK and nothing else: reversible, unsent, costing a dip in volume
    # that is undone within a couple of hundred milliseconds if the words don't
    # back it up (see BARGE_ABANDON_SILENCE_MS). The expensive decision — kill
    # the reply, cancel the model's turn — waits for `_classify_barge`, which
    # reads what the user actually said.
    # That is the whole trade: the cheap half is twitchy so the user gets instant
    # feedback, the expensive half is strict so nothing is lost. Both halves
    # used to be gated by this one number, which is why it could never be
    # right.
    BARGE_IN_VAD_THRESHOLD: float = _env("BARGE_IN_VAD_THRESHOLD", 0.5)
    # Read the four paragraphs above as one finding: this number has been moved
    # 0.88 → 0.65 → 0.78 → 0.85 → 0.78, and every move fixed one setup by
    # breaking the other. It was never a tuning problem. One number was serving
    # two different physical situations.
    #
    # On speakers our own voice comes back into the mic, so the bar genuinely
    # has to sit above ordinary speech — that is what every raise was buying.
    # On earphones there is no acoustic path at all, nothing to reject but the
    # room, and the same bar only makes you shout to be heard. Neither value is
    # wrong; asking one number to cover both is.
    #
    # `ears` already knows which situation it is in and has for a while: it
    # learns the echo floor from what the mic hears while only we are talking,
    # and `Ears.coupled` stays false when nothing comes back. The level gate in
    # `interrupt_bar` has always consulted it. These two never did, which is why
    # they had to be tuned by hand against whichever setup was in the room that
    # day. So this is the pair used when no coupling has been measured — the
    # earphone case, where the raised bars are protecting against nothing.
    BARGE_IN_VAD_THRESHOLD_UNCOUPLED: float = _env(
        "BARGE_IN_VAD_THRESHOLD_UNCOUPLED", 0.5
    )
    # Interrupting has to be a deliberate act, so make it a sustained one. A
    # tick, a cough, a door — all short. Half a second of continuous speech is
    # not something a room produces by accident.
    # 450 was short enough that a passing noise with speech-like shape could hold
    # it; 600 is past what a room produces and still inside a spoken word or two.
    #
    # 600 then turned out to be the larger half of a ~1.1s stack — this, plus
    # BARGE_CONFIRM_MS, plus a transcribe — all of which you hear as it carrying
    # on talking after you've started. Ducking is what pays for a shorter bar:
    # the trigger costs a dip, not the answer, so it does not have to be certain.
    #
    # 250 down to 200: a short interjection — "wait", "no" — is barely longer
    # than the window itself, so a quarter second of sustain was quietly
    # requiring you to commit to a whole phrase before anything would listen.
    #
    # 200 → 120, joining the uncoupled value, and for the same reason the
    # threshold above came down. Sustain was the other half of "prove you mean
    # it", and proving it is no longer this stage's job. A syllable is enough to
    # earn a duck; it was never enough to earn a stop, and now it doesn't have
    # to be. The words that get used to interrupt are short ones — "wait", "no",
    # "hang on" — and 200 ms of sustained voicing is most of the word, which is
    # to say the trigger was arriving after the moment it was meant to catch.
    BARGE_IN_SUSTAIN_MS: int = _env("BARGE_IN_SUSTAIN_MS", 120)
    # Same split as the threshold above, same reasoning. Sustain exists to make
    # interrupting a deliberate act rather than something a room can do by
    # accident — but on earphones the room cannot reach the mic in the first
    # place, and what it actually costs you there is the first syllable of
    # every short interjection. The words that get used to interrupt are the
    # short ones; requiring 200 ms of them is requiring most of the word.
    BARGE_IN_SUSTAIN_MS_UNCOUPLED: int = _env("BARGE_IN_SUSTAIN_MS_UNCOUPLED", 120)

    # ---- duck, don't kill ---------------------------------------------------
    # On trigger, drop the output instead of stopping it, then decide from the
    # transcript. Three things fall out of this: you get instant feedback that
    # something was heard, the reply survives a false trigger, and the echo
    # floor drops while we're recording the very audio we need to transcribe.
    DUCK_ON_BARGE_IN: bool = _env("DUCK_ON_BARGE_IN", True)
    # Low enough to hear yourself over it, loud enough to still be there if it
    # turns out you only said "mm-hmm".
    #
    # 0.22 is a 13 dB drop — heard as the reply cutting out and coming back, not
    # as it stepping aside. Every false trigger then reads as a fault. Half
    # volume is enough headroom to talk over and shallow enough that a duck you
    # didn't mean to cause passes as a breath.
    #
    # But half volume is still two people talking, and when the user speaks
    # vori should not be. So the duck goes back down to a
    # clear yield. What makes that affordable now is the length of the dip, not
    # its depth: a false trigger is undone after BARGE_CONFIRM_MS rather than
    # sitting there. A deep dip you barely register is better than a shallow one
    # you have to talk over. Raise it toward 0.35 if false dips read as faults.
    DUCK_GAIN: float = _env("DUCK_GAIN", 0.15)
    # How much of your voice to buy before classifying. Long enough for Whisper
    # to have something to work with, short enough that a real interruption
    # still feels immediate — the ducking already answered you.
    # 500 → 300: with BARGE_EARLY_CUT this window IS the cut's
    # latency, and "Stop." is about 300 ms long. The 320 ms preroll rides in
    # front of it, so Whisper still gets ~0.6 s — and CONTINUATION_CONFIRM_MS
    # has run at 250 all along.
    BARGE_CONFIRM_MS: int = _env("BARGE_CONFIRM_MS", 300)
    # ...and the window ends sooner still on the first voiced→silence edge:
    # once BARGE_MIN_VOICED_MS of voicing is in, this much silence after it
    # means the word is over, and waiting out the rest buys nothing. 0 turns
    # the edge off and the window runs its full length.
    BARGE_CONFIRM_EDGE_MS: int = _env("BARGE_CONFIRM_EDGE_MS", 96)
    # ...but only if there is anything to buy. The window above is sized for a
    # real interruption; a cough, a chair, a leaked syllable of our own echo is
    # over almost immediately, and sitting out the full window plus a Whisper
    # pass to establish that is what makes a false duck audible as a fault
    # instead of a breath.
    #
    # So the window abandons early: this much unbroken silence, with less than
    # BARGE_MIN_VOICED_MS of voicing behind it, means whatever tripped the
    # trigger has already stopped. Return "noise" without transcribing — the
    # transcribe is the expensive half and there is nothing in the audio to
    # transcribe anyway.
    #
    # This is what pays for the lowered bars above. A twitchy trigger is only
    # affordable if being wrong is inaudible, and the length of the dip is what
    # makes it audible, not its depth (see DUCK_GAIN). ~200 ms of dip reads as
    # the reply breathing; ~900 ms reads as it cutting out.
    BARGE_ABANDON_SILENCE_MS: int = _env("BARGE_ABANDON_SILENCE_MS", 200)
    # Below this much voicing inside the confirm window there is not enough
    # signal for Whisper to say anything useful, so an early exit costs nothing
    # that waiting would have recovered. Above it, sit the window out — the user is
    # still talking and the words are the whole point.
    BARGE_MIN_VOICED_MS: int = _env("BARGE_MIN_VOICED_MS", 130)
    # Cut on acoustic evidence, classify the words afterwards. When the OS canceller is
    # verified active, the timbre guard had no suspicion and the confirm
    # window kept voicing past BARGE_MIN_VOICED_MS, the reply stops at the
    # end of the window instead of after a Whisper pass — 0.6 s idle, 2-14 s
    # with Kokoro on the same cores, which is "stop" at five landing at
    # eight. The pass still runs, off the listen thread, and an echo /
    # backchannel / noise verdict discards the utterance and puts the reply
    # back through the salvage. Off, or with no verified canceller, the stop
    # waits on the words exactly as before.
    BARGE_EARLY_CUT: bool = _env("BARGE_EARLY_CUT", True)
    # How long the end of an early-cut utterance waits for that verdict
    # before handing the clip to the utterance path, whose own echo and owner
    # gates then decide. The listen thread blocks for this; nothing is lost.
    BARGE_VERDICT_WAIT_MS: int = _env("BARGE_VERDICT_WAIT_MS", 1500)
    # ...and a verdict against the cut only undoes it if the user stopped talking
    # soon after. The verdict read the confirm window alone — with the window
    # ending on the first voiced→silence edge, possibly just "yeah" out of
    # "yeah, wait, stop" — while anything voiced after the cut was said over
    # a silent speaker, so it is neither our echo nor a nod. Past this much
    # voicing after the cut, the cut stands and the utterance path decides.
    BARGE_RETRACT_MAX_VOICED_MS: int = _env("BARGE_RETRACT_MAX_VOICED_MS", 400)
    # Classify barge clips on the backend's cheap variant (`tiny.en` on
    # whisper_onnx, when it is on disk) rather than the full tier: a
    # sub-second "stop" against our echo or a nod does not need `small`.
    BARGE_TINY_STT: bool = _env("BARGE_TINY_STT", True)
    # Pause Kokoro while a barge confirm is in flight (from the duck to the
    # unduck or the stop) so the confirm's Whisper pass has the cores. The
    # sentence already being synthesised finishes; the next one waits, never
    # longer than BARGE_SYNTH_HOLD_MAX_MS.
    BARGE_HOLD_SYNTH: bool = _env("BARGE_HOLD_SYNTH", True)
    BARGE_SYNTH_HOLD_MAX_MS: int = _env("BARGE_SYNTH_HOLD_MAX_MS", 3000)
    # How long the volume takes to travel between full and ducked, in ms. Not
    # zero: the gain is applied per block, so an instantaneous jump from 0.15 to
    # 1.0 is a step discontinuity in the waveform, which is a click. One click
    # per duck was tolerable while ducks were rare and deliberate; with the bar
    # lowered they are neither, and a click is a much worse artefact than the
    # dip it announces. Short enough to still read as instant.
    DUCK_RAMP_MS: int = _env("DUCK_RAMP_MS", 25)
    # Speaker mode hands whole items to the Swift helper, so ducking there means
    # restructuring playback into blocks. That half has never been tested, and
    # an untested duck on the barge-in path can eat the reply it is yielding
    # for — so it defaults OFF until someone actually tests it (review finding:
    # "flagged as untested, then defaulted on" is not a state to ship). Flip it
    # on deliberately, with ears on the result.
    DUCK_IN_SPEAKER_MODE: bool = _env("DUCK_IN_SPEAKER_MODE", False)
    # ...except where the reason above does not apply. The Windows duplex
    # sink (`WasapiDuplex`) is not a helper we hand items to: its render queue
    # is ours, `flush()` empties it exactly, and an empty queue renders zeros.
    # So chunked pushes there are a list append, the duck lands within the
    # chunked leg's 0.25 s lead, and without it "six" and "seven" played at
    # full volume under a log line that said ducked. On by default; the switch
    # is the way back to whole-sentence pushes.
    DUCK_ON_WASAPI: bool = _env("DUCK_ON_WASAPI", True)
    # Log every barge-in decision and why. The old code logged nothing about why
    # a barge-in did or didn't fire, which is exactly why tuning it was guesswork.
    BARGE_LOG: bool = _env("BARGE_LOG", True)

    # ---- you hadn't finished ------------------------------------------------
    # The case every threshold above gets wrong, because it isn't an
    # interruption at all. Your sentence ended cleanly, the gate expired, it
    # started answering — and you were still mid-thought and carried on. What
    # follows is not you deciding to cut in over a reply you were listening to.
    # It is the same turn you were already in the middle of.
    #
    # That distinction is worth having because the evidence is completely
    # different. Ordinarily a trigger has to prove itself: the room is full of
    # speech-shaped noise and the cost of believing it is a whole answer. Here we
    # know, from the clock alone, that you were talking a moment ago and that it
    # interrupted YOU. Noise doesn't wait politely for the reply to start.
    #
    # So for a short window after a turn is sent, every bar comes down and it
    # yields almost immediately. Outside the window nothing changes.
    # The same window now also feeds the END-of-turn side. An
    # utterance that opens as a continuation is priced as `floor.CONTINUING`
    # — the user's learned floor, the prosody veto, no early fire — rather than as
    # an INTERRUPT on the flat 900 ms clock with the veto off. Until then the
    # flag only made sure the rest of the user's sentence was HEARD; the floor state
    # went on calling it an interruption and cutting it off (four
    # fragments in one thought).
    CONTINUATION_GRACE_MS: int = _env("CONTINUATION_GRACE_MS", 3000)
    # Inside the window: enough to not be a mouth noise, and nothing more.
    CONTINUATION_SUSTAIN_MS: int = _env("CONTINUATION_SUSTAIN_MS", 120)
    # Still confirm — a cough while it answers is possible and the resume path
    # is not free — but buy the shortest window Whisper can say anything about.
    CONTINUATION_CONFIRM_MS: int = _env("CONTINUATION_CONFIRM_MS", 250)
    # You are not shouting over it here; you're finishing a sentence at the same
    # volume you started it. Demanding +19 dB is what makes carrying on feel
    # like it doesn't work. The echo floor still applies, so it can't answer
    # itself — this only relaxes the room test.
    CONTINUATION_SNR: float = _env("CONTINUATION_SNR", 4.0)
    # Send the continuation as part of the same message rather than as a new
    # question, so it answers the whole thought instead of the half it heard.
    CONTINUATION_MERGE: bool = _env("CONTINUATION_MERGE", True)

    # ---- don't start talking over a sentence the user is still saying
    # -------------. Everything above is about an utterance that opens while we
    # are ALREADY speaking — the barge path, `if busy and not in_speech`. The
    # mirror case had no defence at all: the user opens in a gap, we start a
    # reply over the top of them, and because `in_speech` is already True the
    # whole barge apparatus is unreachable for the life of that utterance.
    # Nothing anywhere consulted `ears.capturing` before the mouth started.
    # That was 7.7 seconds of us speaking directly over an open,
    # actively-capturing sentence.
    # Holding beats ducking. A reply generated against a sentence the user has since
    # extended is usually wrong, so the cheapest correct thing is to not say it
    # yet — and if their sentence does become a turn, `_preempt_turn` drops it
    # for us. Only the FIRST sound of a reply is held: once the mouth is
    # audible the ordinary barge path owns the case again.
    HOLD_FOR_OPEN_UTTERANCE: bool = _env("HOLD_FOR_OPEN_UTTERANCE", True)
    # Only for ears that report no voice evidence at all (`Ears.voice_evidence`
    # is None: no listen loop has ever run, which in practice means a test
    # stub). Real ears never hit it. Previously this was a wall-time
    # ceiling on every hold, sized when the user's longest turn was 18.5 s, and it
    # released two replies over 38-58 s dictation turns. The user may talk for
    # fifteen minutes; the hold now ends on evidence the capture is wedged
    # (HOLD_WEDGE_* below), never on how long the user has been talking.
    HOLD_FOR_OPEN_UTTERANCE_MAX_MS: int = _env(
        "HOLD_FOR_OPEN_UTTERANCE_MAX_MS", 25_000)
    # The wedge tests. Each one is evidence the open capture is no longer the user,
    # and none of them can be run up by them talking:
    #
    # - the listen loop has taken no frame this long: the stream died under
    #   an open capture, and `capturing` will never clear on its own. Frames
    #   arrive every 32 ms; this is a hundred-odd of them missing.
    HOLD_WEDGE_STALL_MS: int = _env("HOLD_WEDGE_STALL_MS", 5000)
    # - no voiced frame in the capture for this long. The endpointer ends a
    #   silent capture well inside this — the wall is at most
    #   SMART_TURN_WALL_MAX_MS and the veto hold SMART_TURN_HOLD_MS — so a
    #   capture still open past it is an endpointer that stopped deciding.
    #   Never used under either of those plus 2 s (`_hold_lapsed`).
    HOLD_WEDGE_QUIET_MS: int = _env("HOLD_WEDGE_QUIET_MS", 12_000)
    # - this much VOICED audio since the word count last grew: a VAD latched
    #   on the room. Counted in voiced seconds, so the user's pauses add nothing, and
    #   never under 1.5x the ASR's first-words delay (`Ears.words_timing`) —
    #   the longest their own speech can run ahead of its words is about one
    #   first-words delay. The old 5 s wall-clock window
    #   (HOLD_FRESH_WORDS_MS) read a pause plus the ASR catching up as "your
    #   words stopped"; it still applies to ears with no voice evidence.
    HOLD_WORDLESS_VOICE_MS: int = _env("HOLD_WORDLESS_VOICE_MS", 10_000)
    # Words, not sound, are what keep a reply held.
    # A capture is only "the user still talking" once its live partial carries this
    # many words — two, because Whisper will make one word ("you", "Thank")
    # out of a breath or a chair, and the caption-corpus strip only catches
    # the phrases it knows.
    HOLD_MIN_WORDS: int = _env("HOLD_MIN_WORDS", 2)
    # How long sound alone may hold a reply, counted from the capture OPENING,
    # not from the hold. The brief asked for 1.5-2 s; the measured cost of the
    # evidence says otherwise: a Whisper pass is 1.64 s here and the tail runs
    # every 2046 ms, so the first agreed words of a new utterance publish about
    # 4 s in. A cap under that would release over every continuation that
    # began just before the reply was ready — and once a capture is open the
    # barge path cannot stop the reply. A capture that has been open this long
    # with no words behind it is noise, and releases at once.
    HOLD_UNCONFIRMED_MS: int = _env("HOLD_UNCONFIRMED_MS", 5000)
    # (With voice evidence the clock here is VOICED seconds since the capture
    # opened, not wall seconds: "um", a four-second think, then the sentence
    # is not a latched mic.)
    # Once words confirm the user, the hold lasts while they keep coming. This long
    # with no new word and the capture still open is a VAD latched on the room
    # after the user stopped, not a sentence — about two tail ticks, so one skipped
    # pass (the model busy with a chunk) is not mistaken for silence. Only for
    # ears with no voice evidence; real ears use the HOLD_WEDGE_* tests above.
    HOLD_FRESH_WORDS_MS: int = _env("HOLD_FRESH_WORDS_MS", 5000)
    # A new reply must not queue behind the
    # undelivered remainder of the old one. `_preempt_turn` cancels the
    # MODEL when the user talks over us but has never touched the mouth, so
    # turn 25's audio was still reaching the device 4.7 s after they stopped
    # talking and turn 26's sentences queued behind it — they were cut off,
    # then made to hear the answer to the previous question first, and
    # experienced the wait as being ignored. By the time a new turn opens, the
    # utterance behind it has passed every gate, so there is nothing to salvage
    # and nothing to resume: whatever is left of the old reply is an answer to
    # a question the user has already moved past.
    NEW_TURN_CUTS_OLD_REPLY: bool = _env("NEW_TURN_CUTS_OLD_REPLY", True)
    # The two halves the hold does not cover.
    # An utterance the user opened in a gap stays their floor (CONTINUING, Smart Turn
    # consulted) when anything of ours starts over it, instead of falling to
    # INTERRUPT the moment the continuation window closes.
    GAP_UTTERANCE_KEEPS_FLOOR: bool = _env("GAP_UTTERANCE_KEEPS_FLOOR", True)
    # And if a reply does become audible over the user's open utterance, and they are
    # still talking, it stops. The barge path cannot see this case: it only
    # runs when an utterance opens.
    YIELD_TO_OPEN_UTTERANCE: bool = _env("YIELD_TO_OPEN_UTTERANCE", True)
    # `barge.is_backchannel` is stateless, so
    # "Okay." / "Okay." / "Yeah, yeah." over one reply was three nods rather
    # than one person trying three times to get a word in. A second
    # backchannel verdict this close to the first, inside the same reply, is
    # read as speech instead.
    #
    # 4 s rather than the CONTINUATION_GRACE_MS the note names: the logged
    # trio spans 4.15 s with a 3.42 s first gap, so 3000 would have recovered
    # the third bid and left the second binned, which is most of the failure
    # still standing.
    BACKCHANNEL_REPEAT_MS: int = _env("BACKCHANNEL_REPEAT_MS", 4000)

    # Interrupting cancels the model's turn — that's the point, and it's what
    # stops the next question queueing behind an answer you've moved past. But
    # the cancellation also kills whatever tool was running, and nothing tells
    # the model that. It treats your interjection as a fresh question, answers
    # it, and the half-finished job is silently gone: you asked one small thing
    # mid-task and quietly lost the task.
    #
    # So the interruption note names what was in flight and says to pick it back
    # up. Being interrupted should cost you the wait, not the work.
    RESUME_WORK: bool = _env("RESUME_WORK", True)

    # ---- and if the stop was wrong after all ---------------------------------
    # Ducking makes the *pre*-stop trigger reversible. This covers the case after
    # it: the 500 ms window said "speech", playback was killed, and then the full
    # utterance turned out to be the room, or its own echo, or nothing at all.
    # Without this the reply is simply gone and you have to ask again — which is
    # the same lose-lose the duck was introduced to end, just moved later.
    #
    # So `stop()` keeps what it binned, including the whole sentence it was
    # mid-way through — replayed from its start, never mid-word — and puts it
    # back if the interruption fails to materialise.
    BARGE_RESUME: bool = _env("BARGE_RESUME", True)
    # How long a killed reply stays recoverable with nothing arriving at all.
    # This is the silence case: the level meter fired, we stopped, and then you
    # never actually said anything. Long enough to be sure no utterance is still
    # being endpointed, short enough that the reply doesn't restart after you've
    # mentally moved on.
    BARGE_RESUME_MS: int = _env("BARGE_RESUME_MS", 2000)
    # ...but elapsed time alone is the wrong test, and was the bug. The timer was
    # armed the moment you cut in and fired blind: you would say "okay, so..."
    # to buy yourself a second to think, and get talked over at exactly 2000 ms.
    # Neither of us then yields, because nothing in the loop is watching the
    # other. So the clock only opens the question and the microphone answers it:
    # resume only if you have also been quiet for this long. A hesitation noise
    # resets it without ever reaching Whisper, which is the point — "uh" is the
    # clearest possible sign you are mid-thought and it never survives to text.
    BARGE_RESUME_QUIET_MS: int = _env("BARGE_RESUME_QUIET_MS", 700)
    # Waiting for quiet has to be able to give up, or a killed reply comes back
    # a minute later answering something nobody remembers asking.
    BARGE_RESUME_MAX_MS: int = _env("BARGE_RESUME_MAX_MS", 8000)
    # And if you interrupt the same reply again, the bar to start talking goes
    # up rather than staying put. Two people both refusing to yield is the
    # failure mode; backing off further each round is what breaks it.
    BARGE_RESUME_BACKOFF: float = _env("BARGE_RESUME_BACKOFF", 1.8)
    # Where you cut in is evidence about why. Interrupting the middle of a clause
    # is costly to do and people only do it holding something they mean to say —
    # so the odds are you are now assembling it, and the pause that follows is
    # thinking, not finishing. Waiting for the full stop first is the shape of
    # agreement instead: "yeah", "okay", "got it". So a mid-sentence stop
    # stretches both the wait and the silence it demands by up to this much,
    # scaled by how much of the sentence was left; a stop at a boundary is
    # unchanged. Note this reads the sentence IT was saying, not yours — no
    # transcript is involved and nothing has to be recognised for it to work.
    BARGE_RESUME_MIDSENTENCE: float = _env("BARGE_RESUME_MIDSENTENCE", 2.5)
    # WHEN you cut in is evidence about the whole reply, not just this pause.
    # Interrupting within the first few seconds of it becoming audible almost
    # always means it should not have started at all — the endpoint fired on
    # half your sentence, or you had more to say — so the answer it was giving
    # is treated as withdrawn: the model is told to respond fresh rather than
    # resume or defend it. Deeper in, an interruption is about something the
    # reply said, and the ordinary pick-the-thread-back-up note applies.
    EARLY_INTERRUPT_DISCARD_MS: int = _env("EARLY_INTERRUPT_DISCARD_MS", 3000)
    # A salvaged reply that comes back after a real gap gets a spoken lead-in
    # ("So — I was saying.") before the replayed sentence; inside this window
    # the context is still warm and the sentence just plays again from its
    # start, no bridge needed.
    RESUME_LEADIN_MS: int = _env("RESUME_LEADIN_MS", 5000)

    # The gate that actually stops a clock interrupting it. Silero answers "is
    # this speech-shaped?", not "is this near the mic?" — a quiet clock across
    # the room can score as high as you talking. So also require the audio to be
    # meaningfully louder than the room's own noise floor, which is measured
    # continuously rather than assumed.
    #
    # Ratio, not absolute: 6.0 is about +15 dB over the floor. Raise if the room
    # still trips it, lower if you have to lean in and shout to cut in.
    # 6.0 (+15 dB) let background noise clear the ratio in a live room; 9.0 is
    # about +19 dB, which is you near the mic rather than the room behind you.
    #
    # 9.0 → 5.0 (about +19 dB → +14 dB), the level half of the same retune. The
    # room test is the one gate at this stage still worth having — it is what
    # separates a voice inches from the mic from a television behind it, and
    # unlike VAD confidence it actually can — so it comes down rather than out.
    # +14 dB is still unambiguously "near the microphone"; it is no longer
    # "and projecting".
    BARGE_IN_SNR: float = _env("BARGE_IN_SNR", 5.0)
    # A hard minimum, so a silent room can't drive the floor so low that
    # anything at all clears the ratio.
    BARGE_IN_MIN_RMS: float = _env("BARGE_IN_MIN_RMS", 0.020)

    # The room's noise floor is not the bar that matters while it's talking.
    # If the mic can hear the speaker at all, its own voice is LOUD — far above
    # any room floor — so the test above passes and it interrupts itself after
    # one sentence.
    #
    # So we learn a second floor: how loud the mic reads while it is speaking
    # and you are not. That's the echo level. To interrupt, you have to beat it
    # by this ratio — which you naturally do, being far closer to the mic than
    # the speaker is. It self-calibrates to your volume and room.
    #
    # Lower it if you have to shout over it; raise it if it still cuts itself off.
    #
    # 2.0 meant speaking at a normal level over the top did not clear the bar —
    # you had to project. Dropped to 1.6 for the same reason the VAD threshold
    # came down: the words now decide whether a trigger was us, so this no
    # longer has to carry the whole echo case on its own.
    #
    # 1.6 → 1.3, continuing the direction that comment describes. Speaking at a
    # normal level over the top should clear it; you should not have to project
    # to be registered at all. What makes the last step affordable is that a
    # duck earned here is now abandoned within ~200 ms if no speech follows, so
    # leaked echo that clears the bar costs a dip too short to read as a fault
    # rather than most of a second of the reply cutting out and coming back.
    ECHO_SNR: float = _env("ECHO_SNR", 1.3)

    # The most our own voice can credibly read as, expressed against
    # BARGE_IN_MIN_RMS because that constant already encodes "roughly what a
    # voice close to the mic reads".
    #
    # Echo is our voice AFTER a speaker, the air, and the distance back — it
    # arrives attenuated, and that attenuation is the entire reason it can be
    # told apart from someone talking into the microphone. So there is a level
    # above which "that was us" has stopped being a claim about echo: measured
    # echo off a laptop speaker sits near 0.045, a voice a foot away near 0.12.
    #
    # Without a ceiling the estimator has a hole exactly where it hurts. The
    # window is emptied at every reply's onset, so if you are already speaking
    # when playback starts there is nothing in it but you — and no percentile,
    # minimum or median can find an echo in a window that contains none. The
    # floor is then seeded from your voice, the bar becomes your level times
    # ECHO_SNR, and you have to be 30% louder than yourself to be heard. This
    # is the failure `Ears._update_echo_floor` describes as impossible for a
    # moving average, arriving by the other door: not a ratchet within an
    # episode, but a bad seed at the start of one.
    #
    # Deliberately errs permissive, for the reason `Ears.coupled` gives: being
    # wrong here in the quiet direction costs one duck, which the classifier
    # then throws away. Being wrong in the loud direction costs the
    # interruption outright, and nothing downstream can recover a turn the gate
    # never opened for.
    ECHO_MAX_RATIO: float = _env("ECHO_MAX_RATIO", 3.0)

    # Keep treating output as "playing" for a moment after the last sample is
    # handed to the device. Writing the final block is NOT the same as the room
    # going quiet: the device has audio buffered, and the room has a reverb
    # tail. Without this window the mic drops back to the low, ungated
    # threshold just in time to record the end of its own sentence.
    OUTPUT_HANGOVER_MS: int = _env("OUTPUT_HANGOVER_MS", 450)

    # Last line of defence against a feedback loop: if an utterance that began
    # while audio was playing transcribes to something we just said, it's echo,
    # not you. Set 0 to disable the check.
    ECHO_REJECT_RATIO: float = _env("ECHO_REJECT_RATIO", 0.62)
    # ...but the check is a text match, and a short reply matches by accident.
    # "Go ahead" is two words: it will appear inside almost any sentence we just
    # spoke, so answering a question with permission to proceed got binned as
    # our own echo — the single most useful thing you can say, ignored.
    #
    # A real feedback loop is never two words. It is a whole clause of ours
    # coming back, because that is what the speaker played and the mic caught.
    # So below this many words the text check applies at a much higher bar
    # instead of the ordinary one.
    ECHO_REJECT_MIN_WORDS: int = _env("ECHO_REJECT_MIN_WORDS", 5)
    # That bar. Short clips were exempt outright, which let the tail end of our
    # own sentence through as a turn of yours — the exact failure this file
    # spends so many words trying to avoid, just from the other side. Set high
    # enough that only a near-verbatim run of what we just said trips it, which
    # "go ahead" won't unless we genuinely just said "go ahead".
    ECHO_REJECT_SHORT_RATIO: float = _env("ECHO_REJECT_SHORT_RATIO", 0.9)
    # ...which does not, on its own, do what the paragraph above says it does.
    # `echo_similarity` divides the matched run by the length of what was
    # HEARD, so a one-word clip scores exactly 1.0 whenever that word appears
    # anywhere in the last reply. Raising a ratio cannot reject a score that is
    # pinned at 1.0 by construction: "Stop." or "Wait" said over a reply that
    # used the word was binned as our own echo at every threshold ever set here.
    #
    # So the text test also requires an ABSOLUTE run this long, in normalised
    # characters. A real feedback loop is never one word — it is a whole clause
    # of ours coming back, because that is what the speaker played and the mic
    # caught. Twelve characters is two or three words: below it, a match is
    # coincidence rather than acoustics. See `session.looks_like_echo`.
    #
    # This only binds on short clips. At ECHO_REJECT_RATIO 0.62 a five-word
    # utterance already needs ~15 characters of contiguous match, so nothing
    # changes for the case the ratio was tuned on.
    ECHO_MIN_RUN_CHARS: int = _env("ECHO_MIN_RUN_CHARS", 12)
    # And when the two disagree, believe the microphone. Our voice reaches the
    # mic quiet and filtered, through a speaker and a room; you are inches away.
    # If the audio is this far above the measured echo floor it is you, whatever
    # the words happen to resemble. Set 0 to let the text check win outright.
    ECHO_REJECT_OVERRIDE_SNR: float = _env("ECHO_REJECT_OVERRIDE_SNR", 3.0)
    # The same check, applied when the acoustic guard has already said it might
    # be us but wouldn't commit. Lower than ECHO_REJECT_RATIO on purpose: two
    # weak signals pointing the same way is the whole basis for the verdict, so
    # the words don't have to match as closely as they would on their own. It is
    # only ever reached from the unsure branch, so it cannot make a confident
    # turn of yours easier to reject.
    ECHO_REJECT_UNSURE_RATIO: float = _env("ECHO_REJECT_UNSURE_RATIO", 0.45)

    # Last check before an acoustic verdict (pitch or timbre, with a second
    # opinion) convicts a clip: does the text actively disagree? A near-zero
    # longest-contiguous-verbatim match against what we just said is decisive
    # evidence the words are NOT ours — Whisper does not hallucinate our own
    # sentence back with under 20% overlap — but until this floor, nothing
    # below ECHO_REJECT_RATIO could veto, only meet or exceed it could
    # convict. So a 223-word transcription-loop rant and "ECO cancellation
    # not working." (0.006 and 0.179) got dropped as echo on pitch alone,
    # ignoring text evidence that screamed otherwise. 0.2 clears both with
    # room to spare while sitting well under the 0.63/0.74/1.00 a genuine
    # feedback loop scores that same log. Only binds when there is recent
    # output to compare the clip against — no recent speech means no basis to
    # veto, so this cannot loosen the gate when there is nothing to match.
    # Set 0 to disable.
    ECHO_ACQUIT_TEXT_FLOOR: float = _env("ECHO_ACQUIT_TEXT_FLOOR", 0.20)

    # ---- could this have been an echo at all? ------------------------------
    # The reason this block exists: turns were binned as "own echo (our voice)"
    # while `during_output` was FALSE, on earphones,
    # at all. There was no
    # echo to catch, because nothing had been played into the room.
    #
    # Two things are missing at once on such a device, and it takes both to
    # explain it:
    #
    #   - `_calibrate_own_timbre` correctly refuses to fingerprint a speaker
    #     the mic can't hear, so both timbre gates abstained and the verdict
    #     fell through to ONE autocorrelation pitch number.
    #   - `Ears.echo_floor` is 0.0 until the mic has actually heard our own
    #     output, which on earphones is never. The loudness override divides by
    #     that floor, so `loud` stayed 0.0 — and `loud < OVERRIDE_SNR` reads a
    #     missing measurement as "quiet, therefore ours". The escape hatch that
    #     exists precisely because pitch is too thin to bet a turn on was
    #     disarmed by the same fact that made pitch the only judge.
    #
    # That is the same disarm found elsewhere (a near-silent buffer made
    # `loud` tiny) arriving by a different road, and permanently rather than
    # occasionally. Fixed there by handing the gate the right buffer; fixed
    # here by making the gate ask whether an echo was POSSIBLE before ruling
    # that one happened.
    #
    # How long after our own audio stops a clip may still be an echo of it.
    # OUTPUT_HANGOVER_MS covers the device's buffer and `is_speaking` holds
    # through it; this covers everything after — the room's decay, and the slop
    # between the clip ending and this being asked. Past it there is nothing of
    # ours in the air, so an acoustic verdict has nothing to rule on and is not
    # consulted. Deliberately generous: it is a sanity bound, not a tuning knob.
    ECHO_SOURCE_WINDOW_MS: int = _env("ECHO_SOURCE_WINDOW_MS", 1500)
    # Below this much audio, "whose voice is it" is not a question the acoustic
    # tests can answer — `embed` wants voiced frames and `estimate_f0` wants
    # periods, and both will return SOMETHING for a clip too short to have
    # either. Undecidable is the honest verdict, and on this path undecidable
    # has to mean "keep it": a short echo fragment that survives costs a stop
    # that BARGE_RESUME undoes, a short turn binned here is gone outright.
    ECHO_ACOUSTIC_MIN_SECONDS: float = _env("ECHO_ACOUSTIC_MIN_SECONDS", 0.4)
    # A word-bearing echo drop is loud on screen, not a DEBUG line. The owner
    # gate already reasons this way — "a wake word refused for being a stranger
    # says so rather than looking like a dead microphone" — and the echo gate
    # is the one that actually looked like a dead microphone for a week.
    ECHO_TRACE_MIN_WORDS: int = _env("ECHO_TRACE_MIN_WORDS", 3)
    # Break the glass. This many consecutive word-bearing utterances binned on
    # ACOUSTIC evidence alone, and the classifier is the thing that is broken,
    # not the room: a real feedback loop repeats our own sentences, which the
    # text test catches and which are near-identical to each other. Three
    # different long sentences in a row is a person being ignored. The next one
    # goes through, and the model is told what was eaten.
    #
    # Text-matched drops never count toward this. Those carry their evidence
    # with them, and a genuine loop must not be able to talk its way out.
    ECHO_BREAK_GLASS: int = _env("ECHO_BREAK_GLASS", 3)
    # Self-echo recovery (`echo_recovery.py`): after this many detections of our
    # own voice on one device pair, offer to re-check the echo canceller.
    # `ECHO_RECHECK=0` turns the offer off.
    ECHO_RECHECK: bool = _env("ECHO_RECHECK", True)
    ECHO_RECHECK_ASK_AT: int = _env("ECHO_RECHECK_ASK_AT", 3)
    # Quiet needed before the offer, and before the test sound, and how long
    # each waits for it / for an answer before giving up.
    ECHO_RECHECK_QUIET_S: float = _env("ECHO_RECHECK_QUIET_S", 1.5)
    ECHO_RECHECK_WAIT_S: float = _env("ECHO_RECHECK_WAIT_S", 30.0)
    ECHO_RECHECK_ANSWER_S: float = _env("ECHO_RECHECK_ANSWER_S", 90.0)
    # How long a swallowed sentence stays worth mentioning to the model. Past
    # this the user has moved on and a note about it is noise.
    ECHO_TRACE_WINDOW_S: float = _env("ECHO_TRACE_WINDOW_S", 180.0)

    # How long a line we spoke stays usable as the thing an echo could be an
    # echo OF (`_recent_spoken`). ECHO_SOURCE_WINDOW_MS above bounds the
    # ACOUSTIC path the same way; this bounds the TEXT one, which runs whether
    # or not anything was playing and so had no bound at all.
    # The cause: the reference deque is twelve entries
    # with no clock on them, so after an eight-minute gap it still held
    # everything said BEFORE the gap. The user's first sentence after a pause is
    # nearly always referential, repeating what was just said to them — so it
    # scored high against words that had left the room minutes earlier, and
    # whole turns were binned as our own echo.
    #
    # Sized from playback, not from conversation. An entry is stamped when the
    # sentence is handed to the mouth, NOT when it is played, so the bound has
    # to cover everything that can sit between those two moments: up to twelve
    # queued sentences of one reply, spoken at the slowest rate the config
    # permits (SPEECH_SPEED_MIN 0.7, ~135 wpm) — call it a minute and a half —
    # plus OUTPUT_HANGOVER_MS of device buffer, ECHO_SOURCE_WINDOW_MS of room
    # decay, and one Whisper pass. 120s clears that with room to spare and is
    # still two orders of magnitude inside the gap that caused the bug. Err
    # generous: too tight drops an entry whose audio is genuinely still in the
    # air, which is a feedback loop nothing downstream can stop. Like
    # ECHO_SOURCE_WINDOW_MS it is a sanity bound, not a tuning knob. Set 0 to
    # go back to unbounded.
    ECHO_REFERENCE_WINDOW_S: float = _env("ECHO_REFERENCE_WINDOW_S", 120.0)

    # ---- whose voice is it -------------------------------------------------
    # The strongest version of the same question, asked acoustically. This is
    # not speaker identification in general — it's "is this the one fixed Kokoro
    # voice we synthesise with", which pitch answers with no model at all.
    #
    # Both references are measured, not assumed: ours from audio we synthesised
    # at startup, yours from turns that were accepted as real. It abstains when
    # the two are too close to separate, and the caller falls back to the checks
    # it had before — a classifier that is confidently wrong about who is
    # speaking is worse than none.
    VOICEID: bool = _env("VOICEID", True)
    # Minimum distance between the two voices before the test is trusted at all,
    # in octaves. 0.25 is about four semitones — comfortably more than the
    # spread within one person's speech, comfortably less than the gap between
    # most people and af_heart.
    VOICEID_MIN_SEPARATION: float = _env("VOICEID_MIN_SEPARATION", 0.25)
    # How much closer to one reference than the other before we'll name it.
    # Below 1.0 means "clearly closer": 0.7 demands the winning distance be
    # under 70% of the loser's. Near the midpoint it returns unknown, which is
    # the honest answer and costs nothing.
    VOICEID_MARGIN: float = _env("VOICEID_MARGIN", 0.7)
    # Read a passage at startup so the timbre reference exists before the first
    # utterance. Off now: it bought the reference a couple of turns earlier and
    # charged a scripted exchange for it every single session, before you had
    # said anything you actually meant. The first things you say are a sample —
    # they are your voice, recorded, at the volume and distance you'll use all
    # session. VOICEID_AUTOENROL below takes the reference from those instead.
    # Set 1 if you want the explicit passage back.
    VOICEID_ENROL: bool = _env("VOICEID_ENROL", False)
    VOICEID_ENROL_SECONDS: float = _env("VOICEID_ENROL_SECONDS", 6.0)
    # Promote the running reference to an enrolled one once enough of your real
    # turns have gone into it. Same audio the pitch reference already learns
    # from; the only thing this adds is deciding when it's solid enough to be
    # trusted like a read passage — which is what unlocks the hard gate.
    VOICEID_AUTOENROL: bool = _env("VOICEID_AUTOENROL", True)
    # Two thresholds, both required, because either alone has an obvious hole:
    # three one-word answers is not a voiceprint, and one long stretch might be
    # the radio. Kept low anyway — the enrolled verdict still has to clear
    # VOICEID_EMB_MARGIN before it decides anything, so this gates *when* we
    # start trusting the reference, not *whether* it has to be right.
    VOICEID_AUTOENROL_TURNS: int = _env("VOICEID_AUTOENROL_TURNS", 3)
    VOICEID_AUTOENROL_SECONDS: float = _env("VOICEID_AUTOENROL_SECONDS", 6.0)
    # How much closer to one timbre than the other before we'll name it, as a
    # difference of cosine similarities. Kokoro against a human sits far above
    # this; the same person twice sits far below.
    VOICEID_EMB_MARGIN: float = _env("VOICEID_EMB_MARGIN", 0.06)
    # With an enrolled reference the verdict stands on its own, and the loudness
    # escape hatch below is skipped. On by default: the escape hatch assumes our
    # own voice arrives quieter than yours, which is true on earphones and
    # exactly backwards on a speaker — there our playback is the loudest thing in
    # the room, so a correct "that was me" gets overruled and our own sentence is
    # handed back as a turn of yours. Set to 0 to restore the loudness override.
    #
    # This was off while the enrolled reference still drifted: accepted turns
    # were folded in unconditionally, so any echo that got through pulled your
    # reference toward ours until the two were indistinguishable. That drift is
    # fixed in `voice_id.observe_yours`, which now refuses observations the
    # timbre check doesn't positively attribute to you.
    #
    # It was also comparing two things measured differently: ours embedded from
    # clean TTS output at TTS_SAMPLE_RATE, yours from mic audio at SAMPLE_RATE,
    # with a mel bank spanning 0..sr/2. The same voice fingerprints differently
    # depending only on which path it arrived by, so everything reaching the mic
    # leaned "yours" — our own echo included — while real turns of yours were
    # attributed to us and dropped. Both references now come through the
    # microphone (`session._calibrate_own_timbre`), and when the mic genuinely
    # can't hear our playback no reference is taken at all, which makes this gate
    # inert rather than wrong. Set VOICEID_ENROL_HARD_GATE=0 to disable.
    VOICEID_ENROL_HARD_GATE: bool = _env("VOICEID_ENROL_HARD_GATE", True)
    # Ask whose voice it is at the barge-in trigger, before ducking. The barge
    # path used to decide from words alone, which meant our own playback — once
    # through the transcriber, no longer matching itself — read as a real
    # interruption: a volume dip on every sentence we spoke, and sometimes the
    # answer cut off. The acoustic check runs on the preroll we already hold,
    # costs a millisecond, and only ever *stops* things, so with no references
    # yet it is inert. Set 0 to restore words-only behaviour.
    VOICEID_BARGE_GUARD: bool = _env("VOICEID_BARGE_GUARD", True)

    # Measuring our own voice through the mic at startup. The room is sampled
    # first and our playback has to beat it by SELF_SNR before the fingerprint
    # is kept — on earphones it won't, and that silence is the correct answer.
    VOICEID_SELF_ROOM_SECONDS: float = _env("VOICEID_SELF_ROOM_SECONDS", 0.6)
    VOICEID_SELF_SECONDS: float = _env("VOICEID_SELF_SECONDS", 3.0)
    VOICEID_SELF_SNR: float = _env("VOICEID_SELF_SNR", 2.5)

    # Owner verification — is the person talking the one this session belongs
    # to? A different question from VOICEID's (which tells you apart from our
    # own playback): this one holds against other PEOPLE, so it uses a real
    # speaker-embedding model. See owner.py.
    # Owner detection. The switch is
    # a persisted user setting now — owner.detection_active() reads it live:
    # this env override, else the preference at OWNER_PREF_PATH, else "a
    # guided voiceprint is recorded". None here means VORI_OWNER_VERIFY is
    # unset, which is the normal case; set, it forces the gate on (1) or
    # off (0) whatever the setting says.
    # It shipped strict-by-default once with a print built
    # implicitly from whatever the mic heard first, and locked its owner out
    # for a day. What changed: the print is only ever recorded by guided
    # enrolment (five quality-checked samples, see owner_enrol.py), a print
    # without the `guided` marker is never trusted, the live threshold is
    # tied to the print's own self-similarity (OWNER_LOO_MARGIN), and
    # repeated rejections raise an on-screen notice with a way out.
    OWNER_VERIFY: bool | None = (
        None if os.environ.get("VORI_OWNER_VERIFY") is None
        else _env("OWNER_VERIFY", False))
    OWNER_PRINT_PATH: str = _env(
        "OWNER_PRINT_PATH", str(_paths.home() / "owner.json"))
    # The person's on/off choice, deliberately NOT inside owner.json:
    # deleting the print must never change it, and toggling must never write
    # the print. {"owner_detection": "default" | "on" | "off"}.
    OWNER_PREF_PATH: str = _env(
        "OWNER_PREF_PATH", str(_paths.home() / "owner-detection.json"))
    # Cosine similarity an utterance must reach against the stored print.
    # Resemblyzer's GE2E encoder typically scores the same speaker above ~0.8
    # and different speakers around 0.5–0.7 on clean recordings (see
    # recordings/ and scripts/test_owner.py: same source 0.88, different
    # source 0.57). 0.70 sits deliberately closer to the "different speaker"
    # end of that band — real mic audio, in a real room, at conversational
    # distance, scores lower than a clean lab recording, and a threshold tuned
    # to the clean numbers is exactly what rejected this owner's own real
    # speech for a whole session. STILL PROVISIONAL: this has been reasoned
    # about, not measured against this owner's sessions. Rejections now print
    # their score at normal (not DEBUG) verbosity specifically so a session's
    # worth of real use becomes the calibration data — retune this from what
    # those rejections actually show, not from the number above.
    OWNER_THRESHOLD: float = _env("OWNER_THRESHOLD", 0.70)
    # Lockout guard: the live threshold is
    # min(OWNER_THRESHOLD, loo_median - OWNER_LOO_MARGIN), where loo_median
    # is the guided enrolment's own leave-one-out median, saved in the print.
    OWNER_LOO_MARGIN: float = _env("OWNER_LOO_MARGIN", 0.15)
    # One voiceprint per microphone. On a mic with no print of its own, the voice is
    # scored against every print and accepted at that print's line minus
    # this margin, never under OWNER_FALLBACK_FLOOR — the same voice scored
    # 0.94 on its own mic and 0.60-0.68 on another, so the strict line
    # locks the owner out exactly when they change mic. 0.15 puts a
    # standard print's fallback line at 0.55, just under the one measured
    # different-source score (0.57, scripts/test_owner.py). PROVISIONAL:
    # more calibration data settles
    # it; if strangers reach 0.55, narrow to 0.10, never loosen.
    OWNER_FALLBACK_MARGIN: float = _env("OWNER_FALLBACK_MARGIN", 0.15)
    OWNER_FALLBACK_FLOOR: float = _env("OWNER_FALLBACK_FLOOR", 0.50)
    # Guided enrolment (owner_enrol.py). All provisional — tuned from real
    # recordings, not measured yet (spec Assumptions A10-A13).
    OWNER_GUIDED_SAMPLES: int = _env("OWNER_GUIDED_SAMPLES", 5)
    OWNER_GUIDED_MIN_SECONDS: float = _env("OWNER_GUIDED_MIN_SECONDS", 2.0)
    OWNER_GUIDED_MIN_SNR_DB: float = _env("OWNER_GUIDED_MIN_SNR_DB", 15.0)
    OWNER_GUIDED_MAX_CLIPPED: float = _env("OWNER_GUIDED_MAX_CLIPPED", 0.01)
    # Two halves of one clip, or a clip against the samples already taken,
    # scoring under this are "more than one speaker".
    OWNER_GUIDED_SAME_SPEAKER: float = _env("OWNER_GUIDED_SAME_SPEAKER", 0.70)
    OWNER_GUIDED_HALF_SECONDS: float = _env("OWNER_GUIDED_HALF_SECONDS", 1.5)
    # Each sample against the mean of the others must reach this, or the
    # weakest is re-asked and nothing is saved.
    OWNER_GUIDED_LOO_MIN: float = _env("OWNER_GUIDED_LOO_MIN", 0.75)
    OWNER_GUIDED_TIMEOUT_S: float = _env("OWNER_GUIDED_TIMEOUT_S", 600.0)
    # After vori finishes speaking an instruction, before it listens — so
    # its own voice is not the sample.
    OWNER_GUIDED_LISTEN_DELAY_S: float = _env("OWNER_GUIDED_LISTEN_DELAY_S", 0.6)
    # The on-screen-only "vori is ignoring this voice" notice (spec §3.6 as
    # amended). Near miss: N rejections within BAND under the print's
    # threshold inside WINDOW, then quiet for COOLDOWN. Wide: WIDE_COUNT
    # rejections of any score inside WIDE_WINDOW, once per session — the one
    # that catches a print scoring its owner far under the line. Both
    # counters go to drop-log.trace.jsonl so the rates can be measured.
    OWNER_NEAR_MISS_BAND: float = _env("OWNER_NEAR_MISS_BAND", 0.10)
    OWNER_NEAR_MISS_COUNT: int = _env("OWNER_NEAR_MISS_COUNT", 3)
    OWNER_NEAR_MISS_WINDOW_S: float = _env("OWNER_NEAR_MISS_WINDOW_S", 90.0)
    OWNER_NEAR_MISS_COOLDOWN_S: float = _env("OWNER_NEAR_MISS_COOLDOWN_S", 1800.0)
    OWNER_WIDE_COUNT: int = _env("OWNER_WIDE_COUNT", 5)
    OWNER_WIDE_WINDOW_S: float = _env("OWNER_WIDE_WINDOW_S", 600.0)
    # Below this, the owner check abstains on the WAKE path rather than
    # judging. "hey vori" is 0.6–0.9s of audio; a speaker embedding taken
    # from that is close to noise, and the cost of it being wrong is not
    # symmetric — a false accept is one unwanted "I'm here", a false reject
    # is a named-only state the owner cannot speak their way out of. Ordinary
    # turns are long enough to judge and are gated as before.
    OWNER_MIN_WAKE_SECONDS: float = _env("OWNER_MIN_WAKE_SECONDS", 1.2)
    # The pre-ASR speaker gate: the
    # same owner print, asked BEFORE Whisper instead of after, so a
    # stranger's sentence is dropped at the door — no transcription, no
    # context pollution, no spurious request. It can only ever REJECT once
    # the print is confident; every abstention accepts, and every rejection
    # writes its score and duration to drop-log.jsonl (no audio), which is
    # the calibration data the threshold below gets tuned from. OFF by
    # default for the same reason OWNER_VERIFY is: a never-calibrated gate
    # that drops audio before words exist is the lockout with
    # fewer witnesses. Turn it on (VORI_OWNER_GATE_PRE_ASR=1) once the print
    # has a real session's worth of this owner behind it. It rides the same
    # guided print owner detection uses, and follows its live switch.
    OWNER_GATE_PRE_ASR: bool = _env("OWNER_GATE_PRE_ASR", False)
    # The spec's short-utterance rule, on VOICED seconds rather than clip
    # length: under this the gate does not judge at all — "yes", "stop",
    # "carry on" must never be eaten by it, and an embedding off sub-second
    # speech is close to noise anyway.
    OWNER_GATE_MIN_SECONDS: float = _env("OWNER_GATE_MIN_SECONDS", 1.0)
    # Deliberately looser than OWNER_THRESHOLD: a rejection here is
    # invisible everywhere — no transcript, no turn, nothing on screen but
    # one QUIET line — which is the costliest failure the spec names
    # ("the user talking and nothing happening"). Start permissive, tighten
    # only from logged rejections.
    OWNER_GATE_THRESHOLD: float = _env("OWNER_GATE_THRESHOLD", 0.60)
    # ...and the line a short INTERRUPTION is held to after Whisper, too
    # (decided on the owner's behalf). "Stop." said quietly over
    # a short clip of the owner scores below the plain threshold, so it was
    # ignored after the reply had already been cut;
    # long utterances scored 0.77-0.89.
    # A clip under OWNER_BARGE_SHORT_SECONDS that cut a reply off is judged
    # at the looser line above, never exempted from the check.
    OWNER_BARGE_LOOSE: bool = _env("OWNER_BARGE_LOOSE", True)
    OWNER_BARGE_SHORT_SECONDS: float = _env("OWNER_BARGE_SHORT_SECONDS", 2.0)

    # Windowed scoring. The encoder AVERAGES its ~1.6 s partial
    # windows, so a stranger speaking over or right after the owner inside one
    # clip is blended in and the whole-clip score can still clear the line
    # (live: mixed clip 0.71 accepted; the same stranger alone 0.52-0.57).
    # After an accepted whole-clip verdict, a clip with at least
    # OWNER_WINDOW_MIN_WINDOWS voiced windows is also scored window by
    # window; any window with OWNER_WINDOW_MIN_VOICED seconds of voice that
    # lands more than OWNER_WINDOW_MARGIN under the route's line refuses it.
    # The line itself is never lowered. Margin from owner-log.jsonl: the
    # owner's whole-clip scores sit 0.71-0.93 (median 0.78), strangers
    # 0.52-0.57, so line-0.12 (0.58) catches a stranger window without
    # tripping on the owner's own window-to-window wobble.
    OWNER_WINDOWED: bool = _env("OWNER_WINDOWED", True)
    OWNER_WINDOW_MARGIN: float = _env("OWNER_WINDOW_MARGIN", 0.12)
    OWNER_WINDOW_MIN_VOICED: float = _env("OWNER_WINDOW_MIN_VOICED", 0.8)
    OWNER_WINDOW_MIN_WINDOWS: int = _env("OWNER_WINDOW_MIN_WINDOWS", 2)

    # Watch the score without acting on it (task 1). Independent of
    # OWNER_VERIFY and OWNER_GATE_PRE_ASR, both of which stay off — this exists
    # because the codebase has never once seen a real score: 2368 rows in
    # drop-log.jsonl, zero from the owner gate. On, every committed utterance
    # is embedded and one row lands in OWNER_SHADOW_LOG_PATH: voiced seconds,
    # cosine score, audio path, and the verdict that *would* have been taken at
    # OWNER_THRESHOLD and at OWNER_GATE_THRESHOLD. No audio, ever.
    #
    # Shadow never gates and never writes the print: it scores each
    # utterance against a guided print if one is recorded, and logs. It
    # used to enrol a print silently and delete one older than a cut-off
    # on launch; both went with guided enrolment — nothing but the explicit
    # delete removes a print now.
    #
    # A print enrolled on this machine's mic scores a phone call systematically
    # lower (Opus, 48kHz->16kHz, a different transducer, the browser's own
    # AGC — see the report's §2.3), so remote rows are tagged
    # `audio_path: "remote"` and the two populations stay separable.
    OWNER_SHADOW: bool = _env("OWNER_SHADOW", False)
    OWNER_SHADOW_LOG_PATH: str = _env(
        "OWNER_SHADOW_LOG_PATH", str(_paths.home() / "owner-log.jsonl"))

    # ---- addressing & routing (input-gating-latency-spec.md §§6-8) ---------
    # Is this utterance for vori at all? A small local LM asked once per
    # completed turn, with the rolling window as context. Was OFF by
    # default pending the §11.6 measurement scripts/eval_addressing.py was
    # meant to produce — nobody ever ran it, because the feature never
    # shipped to produce numbers from. There is no
    # point building a feature and then not turning it on; arm it, watch
    # ADDRESSING_LOG_PATH, and turn it back off if the numbers are bad. A
    # wrong "not addressed" eats a real turn — the same failure class as
    # every deafness bug this project has buried — which is why EVERY
    # verdict, not just the rejections, writes the full text, the verdict,
    # and the latency to ADDRESSING_LOG_PATH (see addressing.log_verdict).
    # The off switch is exactly this one flag back to False.
    ADDRESSING: bool = _env("ADDRESSING", True)
    # The spec's pick (§6): Qwen3-0.6B, 4-bit, MLX-community build. ~400MB
    # of weights fetched from Hugging Face on first load, ~0.5-0.6GB
    # resident, tens of milliseconds warm. Gemma 270M noted in the spec as
    # a future fine-tune target, not for now.
    CLASSIFIER_MODEL: str = _env(
        "CLASSIFIER_MODEL", "mlx-community/Qwen3-0.6B-4bit")
    # The state rule beside the model: if our own audio left the room less
    # than this many seconds ago, the exchange is open and the classifier
    # is not consulted at all — strict from cold, loose mid-conversation.
    ADDRESS_OPEN_SECONDS: float = _env("ADDRESS_OPEN_SECONDS", 15.0)
    # The rolling window (§8): the last few utterances, kept ONLY as
    # classifier context — never sent to the CLI, never persisted, pruned
    # by count and by age. This is the privacy decision, in numbers.
    ROLLING_WINDOW_TURNS: int = _env("ROLLING_WINDOW_TURNS", 8)
    ROLLING_WINDOW_SECONDS: int = _env("ROLLING_WINDOW_SECONDS", 120)
    # There is deliberately no ROUTE_CHAT / CHAT_MODEL here any more. The
    # classifier's chat/work verdict is logged (addressing-log.jsonl) and
    # routes nothing: the light path was removed (spec §6b).

    # ---- acknowledgements (input-gating-latency-spec.md §7) ----------------
    # The spoken "on it" that makes the wait feel intentional. Stage one
    # only: a bank of short clips pre-synthesised with the session's own
    # Kokoro voice, cached on disk, played the moment a work turn commits.
    # Zero runtime synthesis, no-repeat window below. Generated acks (the
    # classifier's optional third output) are deliberately unbuilt until
    # the bank has actually been lived with and found canned.
    # Lived with, and found canned. OFF by default: the bank fires on a keyword
    # match, so "got it" lands while the user is still
    # mid-thought and speaking slowly, which reads as interruption rather than
    # attentiveness. A short wait for a real answer is better than filler. Set
    # SPOKEN_ACKS=1 to bring them back.
    SPOKEN_ACKS: bool = _env("SPOKEN_ACKS", False)
    ACK_DIR: str = _env("ACK_DIR", str(_paths.home() / "acks"))
    # The spec's number: a small bank across a two-hour session sounds
    # like a script. Fifty-plus variants, and none repeated inside this
    # many picks.
    ACK_NO_REPEAT: int = _env("ACK_NO_REPEAT", 10)

    # ---- mouth -------------------------------------------------------------
    # The synthesis backend actually doing the work, not the voice riding on
    # top of it — today there is only one candidate (`kokoro_torch`, design
    # §2.8's CANDIDATES table), but the phrase cache is keyed by this (§2.7,
    # FR-6) so a future backend switch can never serve audio a different
    # backend synthesised. `VORI_BACKENDS=tts=<id>` overrides it ahead of the
    # platform selector (T1.4) landing.
    TTS_BACKEND: str = _role_backend("tts", "kokoro_torch")
    KOKORO_VOICE: str = _env("KOKORO_VOICE", "af_heart")
    KOKORO_LANG: str = _env("KOKORO_LANG", "a")   # 'a' US, 'b' UK
    # Kokoro's `speed` scales the duration predictor, so pitch doesn't shift.
    # It is NOT linear: 1.0 -> 1.3 only buys ~21% shorter audio, then 1.4 jumps
    # to ~45%. So small bumps under 1.3 are subtle, and 1.4 is a big step.
    # Measured on af_heart: 1.0 ~193 wpm, 1.2 ~217 wpm, 1.3 ~233 wpm.
    #
    # This is the shipped default, not the live value — rate.py loads whatever
    # is in SPEECH_RATE_PATH over top of it at startup and mutates this field
    # from there. It stays the DEFAULT because "normal speed" (docs/decisions,
    # the ADR on instructable rate) means back to what shipped, not back to
    # wherever a previous session's nudges happened to leave off.
    SPEECH_SPEED: float = _env("SPEECH_SPEED", 1.2)
    # Bounds and step for voice-instructed rate changes (rate.py). Clamped so
    # "a bit faster" said ten times lands on the ceiling, not on gibberish —
    # 1.6 is the fastest af_heart stays intelligible in casual listening, 0.7
    # the slowest that still sounds like speech rather than a drawl. 0.1 is
    # audible per step without needing more than a couple of asks to feel it.
    SPEECH_SPEED_MIN: float = _env("SPEECH_SPEED_MIN", 0.7)
    SPEECH_SPEED_MAX: float = _env("SPEECH_SPEED_MAX", 1.6)
    SPEECH_SPEED_STEP: float = _env("SPEECH_SPEED_STEP", 0.1)
    # Where a voice- or setting-chosen rate survives to the next session — the
    # same shape as RHYTHM_PRIOR_PATH and OWNER_PRINT_PATH. Unlike those two,
    # nothing here is ever learned or inferred: this file only ever holds a
    # value someone asked for outright. See docs/decisions (instructable rate).
    SPEECH_RATE_PATH: str = _env(
        "SPEECH_RATE_PATH", str(_paths.home() / "speech-rate.json"))
    TTS_SAMPLE_RATE: int = 24_000                 # Kokoro's native rate

    # Output volume — the same instructable shape as SPEECH_SPEED above, and
    # deliberately the ONLY place spoken-output level lives (volume.py). It
    # multiplies into Mouth._apply_gain ALONGSIDE the duck gain, not instead
    # of it: `target = CFG.OUTPUT_VOLUME * self._gain`, so a duck stays a
    # proportional dip off whatever you last set rather than a jump to
    # DUCK_GAIN's absolute floor regardless of volume.
    OUTPUT_VOLUME: float = _env("OUTPUT_VOLUME", 1.0)
    # 2.0 permits recovering the headroom a quiet built-in speaker costs
    # without editing config. Past `audio_dsp.MAX_OUTPUT_GAIN` (~1.12, set
    # by PEAK_CEILING) the knob stops adding level rather than clipping: this
    # used to be a flat multiply with only a safety-net np.clip, and 2.0
    # hard-clipped audibly; see
    # `Mouth._apply_gain`/`_capped_volume`. 0.2 is the quietest that still
    # reads as speech rather than a mumble under a room's noise floor.
    OUTPUT_VOLUME_MIN: float = _env("OUTPUT_VOLUME_MIN", 0.2)
    OUTPUT_VOLUME_MAX: float = _env("OUTPUT_VOLUME_MAX", 2.0)
    OUTPUT_VOLUME_STEP: float = _env("OUTPUT_VOLUME_STEP", 0.1)
    # Where a voice- or setting-chosen volume survives to the next session —
    # same shape as SPEECH_RATE_PATH. Nothing here is ever learned; every
    # value came from an explicit ask.
    VOLUME_PATH: str = _env(
        "VOLUME_PATH", str(_paths.home() / "volume.json"))

    # LOCAL_REPLY_GAIN_DB (the Mac-speaker twin of the phone leg's old
    # REMOTE_REPLY_GAIN_DB) used to live here: two flat per-leg gains, each
    # guessing at
    # Kokoro's headroom from one measured sentence, replaced by one
    # per-sentence loudness stage upstream of every sink — see
    # `vori.audio_dsp.normalize_sentence`.

    # ---- feel --------------------------------------------------------------
    # How long real silence may last mid-turn before we say what's actually
    # running ("still searching", "reading ears.py"). Measured, not guessed: a
    # repo-search turn had gaps of 3.3s, 2.0s and 6.1s. Token streaming closes
    # most of that; this covers what's left, during tool execution, when the
    # model structurally cannot say anything.
    #
    # Raise it to talk less. Set very high to stay silent and let gaps happen.
    SILENCE_PATIENCE_MS: int = _env("SILENCE_PATIENCE_MS", 2200)

    # A turn that has produced NOTHING is not a slow turn; every rung of the
    # watchdog's ladder above the bed needs model output to exist. A held line
    # is text the model wrote, narration needs a tool call to describe, and the
    # bed is a "still here" pulse that says nothing about what is happening. So
    # zero tokens degenerates to a tick, forever, and no log anywhere says why.
    # Well above SILENCE_PATIENCE_MS: this is not a gap in a reply, it is a
    # reply that never started, and 25s of that is already abnormal — the
    # healthy turn before it had a ttft of 5.3s on a 154k context.
    NO_TOKEN_STALL_S: float = _env("NO_TOKEN_STALL_S", 25.0)

    # What to do with that silence, in the order we'd rather do it.
    #
    # The model can't talk during a tool call — it emits its text, the tool runs,
    # and nothing arrives until the tool returns. But it CAN write more than one
    # line before it goes quiet. So it's asked to put spare narration in
    # <hold>…</hold>, which we don't speak immediately: we bank it and release one
    # line each time the silence outlasts SILENCE_PATIENCE_MS. Real sentences,
    # written by the model about its own work, spent exactly when they're needed.
    HOLD_LINES: bool = _env("HOLD_LINES", True)
    # Reading the tool call and describing it ourselves ("Reading ears.py",
    # "Still searching"). This was the only fallback, and it's the one thing in
    # the session that sounds like a machine: same words every time, no idea what
    # the work is for, and the register jumps out against the model's own voice.
    # Kept as a switch because it IS informative — just off, because the banked
    # lines say the same thing in a human register.
    NARRATE_TOOLS: bool = _env("NARRATE_TOOLS", False)
    # And when even the banked lines run out, stop pretending to speak. A quiet
    # periodic pulse under the silence says the line is alive without claiming
    # to be a reaction to anything. It has to route through the same output path
    # as speech, or in speaker mode the mic hears a sound the canceller has
    # never been given a reference for — and pulses start reading as barge-in.
    # Defaults OFF. It already went
    # through one softening pass — the original was a percussive tick at 1400 ms
    # and got described as being tapped on the head, which is why `_make_pulse`
    # swells and fades instead of clicking — but a sound repeating every few
    # seconds is still a repeating sound. A bad earcon is worse than none, and
    # absent a better one, the answer is silence, not a new sound.
    # `VORI_BED=1` brings it back for anyone who wants it.
    BED: bool = _env("BED", False)
    # Don't start it early. Under about a second, silence is just a pause, and a
    # pulse there is the new mechanical noise rather than a fix for the old one.
    BED_START_MS: int = _env("BED_START_MS", 1200)
    # Gap between pulses, measured from the end of one to the start of the next.
    # Slower than a resting heartbeat on purpose: anything clock-like reads as
    # urgency or a stuck loop, and the earlier 1400 ms tick landed exactly there
    # — it got described as being tapped on the head. This says "still here" at
    # the pace of someone breathing, not something counting.
    BED_INTERVAL_MS: int = _env("BED_INTERVAL_MS", 3000)
    # Under the speech it would sit beneath, not at conversational level. Loud
    # enough to notice if you listen for it, quiet enough to talk over. Lower
    # than the old tick's 0.045: a sustained swell carries more energy than a
    # 55 ms tap did at the same peak.
    BED_GAIN: float = _env("BED_GAIN", 0.035)
    # A single low sine — no harmonics, nothing for the ear to grab. A pure high
    # tone is what makes an earcon feel like an alarm; down here it's a hum.
    BED_TONE_HZ: float = _env("BED_TONE_HZ", 220.0)
    # How long each pulse lasts, swell and fade together. Replaces BED_TICK_MS,
    # which sized the old percussive tick; an old VORI_BED_TICK_MS override is
    # still honoured if the new name isn't set, since both mean "sound length".
    BED_PULSE_MS: int = _env("BED_PULSE_MS", _env("BED_TICK_MS", 600))

    # ---- speaking when nobody asked -----------------------------------------
    # Everything above fills silence INSIDE a turn. This fills the silence after
    # one — the conversation going quiet and simply staying there, with threads
    # worth continuing dropped because there was no mechanism to continue them.
    #
    # Same trick as HOLD_LINES and for the same reason: the model banks lines
    # during a turn, while it is already holding the context and the marginal
    # cost is near zero. A generator woken on a timer would have to reconstruct
    # what we were doing, and it would sound like it.
    OUTBOUND: bool = _env("OUTBOUND", True)
    # How long the room stays quiet before a banked line is worth spending.
    # Well above SILENCE_PATIENCE_MS: that one covers a pause inside our own
    # answer, this one is you having actually stopped.
    OUTBOUND_GAP_MS: int = _env("OUTBOUND_GAP_MS", 11000)
    # And a settle window on top, because a pause between your sentences is not
    # a gap. Measured from when YOU last made a speech-shaped sound, which the
    # ears already track for the endpoint gate.
    OUTBOUND_SETTLE_MS: int = _env("OUTBOUND_SETTLE_MS", 2500)
    # Each line spent asks for more silence before the next. Without this the
    # threshold is a metronome, and a metronome is the thing that makes any of
    # this unbearable by the third time.
    OUTBOUND_GAP_GROWTH: float = _env("OUTBOUND_GAP_GROWTH", 1.7)
    OUTBOUND_MAX_GAP_MS: int = _env("OUTBOUND_MAX_GAP_MS", 180000)
    # Nudges you don't answer. Two is the whole budget — past that it isn't
    # conversation, it's a process talking to itself, and it stays quiet until
    # you speak again.
    OUTBOUND_IGNORED_LIMIT: int = _env("OUTBOUND_IGNORED_LIMIT", 2)
    # A banked idea goes stale. A finished piece of work stays true for longer,
    # so it gets its own, much longer life.
    OUTBOUND_TTL_MS: int = _env("OUTBOUND_TTL_MS", 240000)
    OUTBOUND_REPORT_TTL_MS: int = _env("OUTBOUND_REPORT_TTL_MS", 900000)
    # Bounded so a long session can't accumulate a backlog it then works
    # through. If they're arriving faster than gaps appear, the cheap ones die.
    OUTBOUND_MAX_ITEMS: int = _env("OUTBOUND_MAX_ITEMS", 6)
    # How often the attention-queue poke re-derives `needs_attention()` from
    # disk and re-pushes onto the outbound queue (docs/attention-queue-
    # spec.md §7). Deliberately its OWN cooldown, not `Pacing.nudge_gap`: the
    # nudge's backoff exists to stop asking a QUESTION nobody is answering,
    # and this isn't one — it's a standing fact, like a banked report, that
    # must keep restating itself on its own clock even through a stretch of
    # ignored nudges. Fifteen minutes: often enough that a loose end doesn't
    # go quiet for the rest of a session, rare enough that it never reads as
    # nagging.
    ATTENTION_POKE_COOLDOWN_S: int = _env("ATTENTION_POKE_COOLDOWN_S", 900)

    # The escalation rule's third case (machine-channel.md §6.7): a silent
    # turn may declare the chain blocked — `<escalate>stopped …</escalate>`
    # — and nothing further is handed to the model until a human is back.
    #
    # A flag, not because the policy is in doubt, but because it is the one
    # place in this design where the MODEL can stop the machine: if it ever
    # learns to say "stopped" too readily, a night's work becomes one held
    # row and a silent queue, and the fix has to be available without a
    # deploy. Off means a declared stop is still recorded and still phrased
    # as a stop on resume — it just doesn't hold the queue.
    CHAIN_STOP: bool = _env("CHAIN_STOP", True)

    # When the gap opens and there's nothing banked, ask for a line live rather
    # than let the silence stand. The reconstruction objection above is exactly
    # what makes this the version worth having: it goes through the main bridge,
    # which is still holding the conversation, so it costs a turn but it lands
    # on the topic we're actually on.
    SILENCE_NUDGE: bool = _env("SILENCE_NUDGE", True)
    # Guided tours, decision 4: the ONE
    # spoken first-run offer waits for a longer pause than any nudge — it is
    # an offer about the product, not the conversation continuing — and is
    # made at most once a session. Seconds of quiet; the loop also holds it
    # to at least twice the nudge gap.
    TOUR_OFFER_WAIT_S: float = _env("TOUR_OFFER_WAIT_S", 45.0)
    # Deliberately shorter than OUTBOUND_GAP_MS. A banked line is a leftover and
    # can wait for a real gap; a live question IS the conversation continuing,
    # and six seconds of nothing is already long enough to feel like a stall.
    SILENCE_NUDGE_MS: int = _env("SILENCE_NUDGE_MS", 6000)
    # How long a `<quiet>` stands the nudges down for. Only the model can tell a
    # brush-off from a pause, so it emits the tag and we obey it — but for a
    # cooldown, not forever. Fifteen minutes is long enough that it reads as
    # having listened, short enough that the session isn't mute for good.
    SILENCE_NUDGE_MUTE_MS: int = _env("SILENCE_NUDGE_MUTE_MS", 900000)

    # Keep the prompt cache alive across conversational gaps. The cache lives
    # five minutes from the last request; a voice session idles past that
    # constantly, and the next turn then rebuilds the whole prefix at 1.25×
    # input price where a warm turn pays ~0.1×. A silent ping just inside the
    # window costs one cache read (item 3) — cheaper than
    # one rebuild for any gap up to roughly KEEPWARM_MAX pings long, which is
    # why the counter stops there: past that point you've clearly left, and
    # letting the cache die once beats pinging an empty room all night.
    KEEPWARM: bool = _env("KEEPWARM", True)
    # Just inside the 5-minute TTL, with margin for the ping's own round trip.
    KEEPWARM_S: int = _env("KEEPWARM_S", 270)
    # Consecutive pings without a real turn before giving up (~50 minutes).
    KEEPWARM_MAX: int = _env("KEEPWARM_MAX", 11)
    # How long the ping may wait for its one-word answer while holding the
    # turn lock. It normally answers in about a second; this is the ceiling on
    # a CLI that has stopped talking to us. The ping gives the lock up early
    # the moment the user speaks or types (`_keepwarm_loop`), so this is a backstop
    # rather than the wait they can feel — but it is their wait either way, which
    # is why it is a number here and not one buried in the loop.
    KEEPWARM_WAIT_S: float = _env("KEEPWARM_WAIT_S", 60.0)

    # ---- the context swap (context.py, ctxswap.py; decision 0022) -----------
    # Measured over 865 turns: the wait from last word to first sound is a
    # median 6.50s, of which 4.12s is the model's first token. The tier is
    # worth ~400ms and the 28KB system prompt ~300–500ms; the floor is ~1.5s.
    # What is left is conversation history, visible within a single session by
    # turn index (3.85s over turns 1–10 → 5.39s over turns 21–30) on the same
    # model and the same prompt. So the history is periodically thrown away
    # and rebuilt from a written seed, by swapping the bridge process.

    # The log is NOT the swap, and it is on by default while the swap is not:
    # `cli_bridge` has always read the cache counters off every result event
    # and shown them only at DEBUG, so there has never been anything on disk
    # to pick a threshold from. This is that file. It is also the instrument
    # the calibration loop reads, so it stays on even when the swap is off.
    CTX_LOG: bool = _env("CTX_LOG", True)
    CTX_LOG_PATH: str = _env(
        "CTX_LOG_PATH", str(_paths.home() / "context-log.jsonl"))

    # ON, and deliberately a plain constant rather than an env lookup. It was
    # env-gated while the mechanism was being validated, and that is exactly
    # how it stayed off by accident: an export lives for one shell, so a
    # session turned on by hand is one nobody remembers to turn on again, and
    # the log fills with turns the swap never saw. Measured: zero
    # swaps since the log began, against a median TTFT of 5.5s
    # (target 3.0). Turning it off is a one-line edit here, which is the
    # point: the state is written down, not carried in a shell.
    CTXSWAP: bool = True

    # WHICH MECHANISM. Settled by measuring the installed CLI
    # (2.1.260) in exactly the mode cli_bridge spawns — docs/context-swap.md
    # §"the addendum" has the numbers and how to re-run them.
    #
    #   "compact"  the CLI's own compaction, driven down the pipe we already
    #              own by sending "/compact" as an ordinary user turn. The
    #              process is never replaced, so the real message history, the
    #              reasoning state and the session id all survive; the CLI
    #              summarises the bulk itself. Measured 98,098 → 8,269 tokens
    #              in one 19.3 s turn, with three facts planted before the
    #              boundary all answered correctly after it.
    #   "swap"     decision 0022 as built (ctxswap.py) — write a prose
    #              handover, spawn a replacement, seed it, move the pointer,
    #              kill the original. Everything the seed did not say is gone.
    #
    # Defaulting to "compact" on the evidence: it keeps strictly more, costs
    # one turn instead of two plus a process, and cannot strand a parked tool
    # call because nothing is killed. "swap" is kept whole rather than deleted
    # so the two can be compared on the same trigger and the same gap rules —
    # and so this is one word to roll back, written down here rather than
    # carried in a shell, for the reason the paragraph above gives.
    # REVERSED to "swap": it is the only
    # mechanism that works on every engine and drops tool residue, which is
    # 70-91% of a heavy window; compact leaves what is kept to the CLI.
    CTX_STRATEGY: str = _env("CTX_STRATEGY", "swap")
    # A compaction holds the live process for as long as it runs — 19.3 s
    # measured on haiku at 98k, and a real session is bigger and slower. The
    # ceiling is generous for the same reason the seed's is: it costs nothing
    # precisely because it is abandoned the instant the user speaks, and abandoning
    # one leaves the history whole (verified — not half-summarised).
    CTX_COMPACT_TIMEOUT: float = _env("CTX_COMPACT_TIMEOUT", 240.0)

    # Fixed, not calibrated. Measured (one
    # full session): TTFT vs prompt size, 37k–164k tokens, r = −0.10 — the
    # largest context, 163,530 tokens at 99.7% cache hit, was
    # the fastest turn recorded (2.36s). The cost of a compaction is the
    # cache rebuild it forces on the next turn, so it should only fire when
    # the CLI's own context ceiling is actually near, not before.
    # Both bands are FRACTIONS of the running model's context window
    # (`models.Adapter.context_windows`) — no absolute token counts, since
    # windows run from 100k to 1M across engines. SOFT: below it a swap
    # never happens; between it and HARD a swap needs this model's own
    # latency to have degraded (vori/context.py `should_swap`). HARD: swap
    # regardless of latency, for the cost and window latency cannot see.
    CTXSWAP_SOFT_FRAC: float = _env("CTXSWAP_SOFT_FRAC", 0.20)
    CTXSWAP_HARD_FRAC: float = _env("CTXSWAP_HARD_FRAC", 0.70)
    # "Latency degraded": the median TTFT of the last LAT_WINDOW turns is
    # past LAT_FACTOR times a baseline this model set for itself — the
    # median of its first LAT_WARMUP usable turns. No seconds anywhere:
    # engines differ by multiples in natural speed, so only a ratio against
    # the running model's own pace means anything. LAT_SKIP turns after a
    # start/swap are ignored (the cache is rebuilding). The baseline is
    # kept per model across swaps and relearned when the model changes.
    CTXSWAP_LAT_WINDOW: int = _env("CTXSWAP_LAT_WINDOW", 5)
    CTXSWAP_LAT_FACTOR: float = _env("CTXSWAP_LAT_FACTOR", 1.5)
    CTXSWAP_LAT_WARMUP: int = _env("CTXSWAP_LAT_WARMUP", 10)
    CTXSWAP_LAT_SKIP: int = _env("CTXSWAP_LAT_SKIP", 2)
    # Turns in the rolling median. Never one turn: one session ranged 1.9s to
    # 39s and the 39s one had nothing to do with context. The median no
    # longer triggers anything — it is still logged per row and shown in
    # summary() as a measurement.
    CTXSWAP_WINDOW: int = _env("CTXSWAP_WINDOW", 10)
    # Turns that must pass after a swap before another can be considered.
    CTXSWAP_MIN_TURNS: int = _env("CTXSWAP_MIN_TURNS", 8)
    # How many of the most recent turns cross into the seed verbatim — put
    # there by the program, whole, not retyped by the summariser. This is
    # the number that makes it feel like the same conversation rather than a
    # briefing, so it is the last one to trim if the seed gets expensive.
    CTXSWAP_VERBATIM_TURNS: int = _env("CTXSWAP_VERBATIM_TURNS", 10)
    # Hard cap, in characters, on the whole handover (the model's note plus
    # the appended task board). ~3k tokens. When a day of swaps pushes the
    # note past it, the OLDEST one-line topics collapse into grouped lines
    # (handover_window.enforce_cap); the recent tier is never shrunk.
    CTXSWAP_NOTE_CAP: int = _env("CTXSWAP_NOTE_CAP", 12_000)
    # The summariser's one turn (ctxswap._summarise, a
    # separate summary-model process reading the transcript, off the turn
    # lock). Past this it is stuck, and the attempt is dropped and counts
    # towards the cooldown. Generous on purpose: measured 24s for a
    # four-turn session on haiku, and a real transcript is an order of
    # magnitude bigger. A long ceiling costs nothing because nobody waits
    # on it — the live conversation carries on throughout.
    CTXSWAP_SEED_TIMEOUT: float = _env("CTXSWAP_SEED_TIMEOUT", 240.0)
    # The replacement's first turn pays its own cold start (~2.3–4.4s
    # measured) where nobody can hear it. Generous: this covers process spawn,
    # auth handshake and the seed's own cache write.
    CTXSWAP_BUILD_TIMEOUT: float = _env("CTXSWAP_BUILD_TIMEOUT", 180.0)
    # How long a fully-built replacement waits for a gap before giving up and
    # being torn down. There is no deadline on the swap itself — if there is
    # no gap it waits — but a replacement held open all night is a second
    # process and a second cache for nothing. It rebuilds next time.
    CTXSWAP_GAP_WAIT: float = _env("CTXSWAP_GAP_WAIT", 1800.0)

    # ---- workers ------------------------------------------------------------
    # The main session does not do work: anything with tools or duration goes
    # to a worker by default, so the conversation stays free to narrate, poll
    # and react. docs/vori-worker-architecture.md is the design.
    WORKERS: bool = _env("WORKERS", True)
    # Conversational cap, not a technical one: past this the user cannot hold
    # the set in their head without a screen, and coalescing degrades into
    # reading a list. CLI processes are mostly network-waiting and cheap —
    # this is deliberately NOT a memory or CPU limit, and there is no
    # adaptive adjustment from either: the user considered that and called
    # it over-engineering. A plain setting with a sensible default and an
    # informed override is the whole feature (settings screen · Engine, and
    # `/workercap`). Live by construction: workers.py reads CFG.WORKER_CAP
    # fresh at every spawn check rather than a value captured at boot, so
    # raising it takes effect on the very next spawn — no restart, which
    # would kill every task already running.
    WORKER_CAP_DEFAULT: int = 4
    WORKER_CAP: int = _env("WORKER_CAP", WORKER_CAP_DEFAULT)
    # A fat-finger guard on the settings control and the /workercap command,
    # nothing more — not a computed resource ceiling.
    WORKER_CAP_MAX: int = 20
    # VS Code tabs (`kind: ide`) are not lanes and never count toward
    # WORKER_CAP. This caps the tab PROCESSES running at once, machine-wide,
    # so an editor full of chats can never starve a lane spawn — and a lane
    # spawn can never be what stops a tab. Read fresh at every check.
    IDE_CAP: int = _env("IDE_CAP", 6)
    # When a tab's CLI process stops (design §3.2b). Two clocks, both on
    # `clock.now()`: 30 minutes since the last turn ended, or 10 minutes since
    # it ended with no VS Code client attached. Never while a turn is open.
    IDE_PARK_IDLE_S: float = _env("IDE_PARK_IDLE_S", 1800.0)
    IDE_PARK_NOCLIENT_S: float = _env("IDE_PARK_NOCLIENT_S", 600.0)
    IDE_PARK_TICK_S: float = _env("IDE_PARK_TICK_S", 30.0)
    # How long a tab keeps its lease on the files it wrote after its last
    # turn ends (design §4.3): the main brain and the other tabs forward
    # changes to those files instead of making them. Dropped at park too.
    IDE_TOUCH_HOLD_S: float = _env("IDE_TOUCH_HOLD_S", 600.0)
    # How long a tab may have no VS Code client before the asks and news of
    # the lanes it spawned move to the app (design §4.4). `clock.now()`.
    IDE_ASK_FALLBACK_S: float = _env("IDE_ASK_FALLBACK_S", 120.0)
    # A VS Code window proves it is there by a heartbeat (`ide_alive`, every
    # ~15 s from the page). No beat for LEASE seconds and it is gone — the
    # crash fallback, since a killed editor says nothing. An explicit
    # `ide_detach` (the extension's deactivate) ends the lease at once. Once
    # a folder has had no window for GRACE seconds its open chats deregister
    # (close), so they stop listing everywhere; the grace covers a window
    # reload, which detaches and re-attaches within seconds. `clock.now()`.
    IDE_WINDOW_LEASE_S: float = _env("IDE_WINDOW_LEASE_S", 45.0)
    IDE_DEREGISTER_GRACE_S: float = _env("IDE_DEREGISTER_GRACE_S", 15.0)
    # `/compact` goes down a tab's pipe when a turn's largest single call
    # passes this share of the window. The window is a number here because
    # the registry carries none (A10 records what the CLI reports).
    IDE_CONTEXT_WINDOW: int = _env("IDE_CONTEXT_WINDOW", 200_000)
    IDE_COMPACT_AT: float = _env("IDE_COMPACT_AT", 0.6)
    # Foreground sub-agents from a tab (design §13.3): running at once in one
    # tab, started in one turn, and running across every tab. `/subagent-check`
    # reads them fresh at every call.
    IDE_SUBAGENT_CAP: int = _env("IDE_SUBAGENT_CAP", 3)
    IDE_SUBAGENT_TURN_MAX: int = _env("IDE_SUBAGENT_TURN_MAX", 8)
    IDE_SUBAGENT_MACHINE_CAP: int = _env("IDE_SUBAGENT_MACHINE_CAP", 6)
    # The voice router (design §4.2). The scope call's timeout — past it the
    # main brain gets the utterance, as it does when the call is unsure — and
    # how long "no, that was for vori" can still move the last one.
    IDE_ROUTE_CLASSIFY_S: float = _env("IDE_ROUTE_CLASSIFY_S", 8.0)
    # A voice-originated tab reply is said aloud as one sentence (design §4.2,
    # T34). Off silences it; the reply is still on screen in the tab.
    IDE_SPEAK_REPLIES: bool = _env("IDE_SPEAK_REPLIES", True)
    IDE_SPEAK_TIMEOUT_S: float = _env("IDE_SPEAK_TIMEOUT_S", 15.0)
    IDE_MISROUTE_HOLD_S: float = _env("IDE_MISROUTE_HOLD_S", 60.0)
    IDE_ROUTE_LOG_PATH: str = _env(
        "IDE_ROUTE_LOG_PATH", str(_paths.home() / "ide-route-log.jsonl"))
    # Deliberately NOT the empty "inherit the CLI's default" convention that
    # MODEL uses. Workers that silently inherit the account default (top-tier)
    # burn output tokens fast — the 5-hour usage limit
    # gone early. The typical worker brief (edits, merges, test
    # runs, doc recovery) does not need the top tier; sonnet is the floor
    # that still does real coding. Per-task escalation is a spawn-time
    # decision: `taskctl spawn --model <tier> ...` when it's genuinely hard.
    #
    # Empty now = the adapter's declared worker-role model (models.py), which
    # is still sonnet — the ownership moved, not the answer. Setting this is
    # the USER-override layer of docs/attention-model.md §6 and survives
    # adapter updates. Empty never means "inherit the CLI default"; that
    # convention is what 0016 buried.
    WORKER_MODEL: str = _env("WORKER_MODEL", "")
    # Summarising a result is easier than producing it, so tier the model by
    # task difficulty. Empty = the adapter's declared summary-role model
    # (models.py); setting it is the user override of decision 0016's chain.
    WORKER_SUMMARY_MODEL: str = _env("WORKER_SUMMARY_MODEL", "")
    # Each worker gets its own git worktree so parallel workers cannot collide
    # on files. Off = workers share the project directory, first come first
    # served.
    WORKER_WORKTREES: bool = _env("WORKER_WORKTREES", True)
    # A worker turn is agentic and long — an hour is a backstop against a
    # hang, not a budget. Surfacing absence happens far earlier, from events.
    WORKER_TURN_TIMEOUT_S: int = _env("WORKER_TURN_TIMEOUT_S", 3600)
    # How many times a worker may end a turn WITHOUT the mandated `NEWS:`
    # finish line before the harness stops nudging it and calls it failed.
    # A turn-end with no finish line is a yield, not a finish (workers.py
    # `_judge_turn`); each one costs a resume prompt and a round-trip, so the
    # cap is what stops a lane that will never finish from looping forever.
    # Three because the resume prompt tells it exactly what is missing, and a
    # lane that has ignored that three times is not going to act on a fourth.
    # Reset by any inbound `send_message`: an instruction from outside is a
    # new mandate, not a continuation of the loop the cap exists to break.
    WORKER_MAX_YIELDS: int = _env("WORKER_MAX_YIELDS", 3)
    # The worker-side `Stop` hook (second line): the
    # only place a lane can be told "not yet" BEFORE its turn end reaches the
    # harness. Defence in depth over `_judge_turn`, never instead of it — off
    # here changes nothing about the verdict, only about how early the lane
    # hears it.
    WORKER_STOP_HOOK: bool = _env("WORKER_STOP_HOOK", True)
    # (TEAM_VOCABULARY removed, Extensions decision 6: role names
    # come from the vault's six system agents and nowhere else. An env var
    # that forced a different set would be a second source of truth that
    # silently disagreed with what the Agents tab shows. Rename them there.)

    # ---- the trigger engine (Extensions design §3.4.3) ---------------------
    # A second background beat, deliberately: the dreamer runs on idle at
    # minutes-to-hours granularity and a five-minute schedule is a stated
    # requirement. In-process timer, not cron, for the janitor's reason.
    TRIGGERS: bool = _env("TRIGGERS", True)
    # 20s, so cron resolution is one minute and any UI saying "to the
    # minute" is telling the truth. Everything a trigger does costs far
    # more than the tick that noticed it was due, so a tighter beat buys
    # nothing.
    TRIGGER_TICK_S: int = _env("TRIGGER_TICK_S", 20)
    # A failing check doubles its own interval up to this. One hour is the
    # point past which backing off further would only delay recovery from
    # something that fixed itself.
    TRIGGER_BACKOFF_MAX_S: int = _env("TRIGGER_BACKOFF_MAX_S", 3600)
    # Consecutive errors before a trigger auto-pauses with a reason. At the
    # one-hour cap that is roughly a day of failing, which is the design's
    # own line: a thing that has failed for a day is not backing off, it is
    # broken.
    TRIGGER_ERROR_PAUSE: int = _env("TRIGGER_ERROR_PAUSE", 20)
    # A `startup` trigger waits for the resume line so its report never
    # competes with the greeting. This is the headless fallback: a run with
    # no voice never speaks a resume line, and without a ceiling those
    # triggers would wait forever for something nobody was going to say.
    TRIGGER_STARTUP_GRACE_S: int = _env("TRIGGER_STARTUP_GRACE_S", 120)
    # Chain depth, from task 36:
    # How many hops a trigger-fired task may chain before it is refused: a
    # `task_finished` trigger reacting to a task another trigger just filed,
    # reacting in turn to ITS task finishing, and so on. Unbounded
    # chains run away. Three hops is enough
    # for a real handoff chain and short enough that a misconfigured pair of
    # triggers cannot loop the worker cap away silently.
    TRIGGER_CHAIN_MAX: int = _env("TRIGGER_CHAIN_MAX", 3)

    # ---- the workflow runner (Extensions design §3.5.3, task 65) -----------
    # Off means nothing is constructed: no thread, no slice writer, no
    # step-kind registration, no tick subscription
    # (`vori/extensions/workflow_runner.py:start`). Was OFF while six of the
    # ten step kinds were still being built — a runner that can walk half a
    # graph is worse than one that is not there — with the standing note to
    # flip it once tasks 60-64 had landed. They have: all ten kinds validate
    # and save, and the e2e pass verified that enabling a
    # workflow runs validation, so a half-written one cannot be switched on.
    # ON. Previously `start()` also had no caller at all, so
    # flipping this used to do nothing whatsoever; `boot.start_workflows()`
    # closes that. The runner's beat is the trigger tick, so it has no
    # interval of its own to configure — and it still beats with
    # `CFG.TRIGGERS` off.
    WORKFLOWS: bool = _env("WORKFLOWS", True)

    # ---- hooks (design §3.4.5, task 42 `hookcatalog`) ----------------------
    # A hook is a trigger turned inward and made synchronous, so every
    # number here is about how long vori is willing to be held.
    # The default deadline when a definition names none. Five seconds is
    # long enough for a script or a probe and short enough that a hook on
    # every gated tool call is still a usable session.
    HOOK_TIMEOUT_S: int = _env("HOOK_TIMEOUT_S", 5)
    # The waiter's pool. Bounded on purpose: a hung hook's thread cannot be
    # killed, so without a ceiling a repeatedly-hanging hook would leak one
    # thread per fire. Three strikes stops it long before this matters.
    HOOK_POOL_MAX: int = _env("HOOK_POOL_MAX", 4)
    # Consecutive timeouts before a hook pauses itself. A permanently hung
    # `tool.pre` hook otherwise taxes every gated tool call for the rest of
    # the session, and that reads as vori getting slow rather than as one
    # hook being broken.
    HOOK_STRIKES_MAX: int = _env("HOOK_STRIKES_MAX", 3)

    # ---- the janitor --------------------------
    # A housekeeping thread: no voice, no attention rights, cheap model.
    # Reconstructs dead workers from transcript tails, keeps the continuity
    # note speakable, clears long-finished registry entries. In-process
    # timer, not cron — missed cycles cost nothing because transcripts are
    # the durable truth and notes are a derived convenience.
    JANITOR: bool = _env("JANITOR", True)
    # Adaptive interval, same shape as the coupling probe: tighten while
    # workers are active, back off when the registry is quiet.
    JANITOR_ACTIVE_S: int = _env("JANITOR_ACTIVE_S", 120)
    JANITOR_IDLE_S: int = _env("JANITOR_IDLE_S", 600)
    # Finished and cancelled records older than this stop being kept. Long
    # enough that "what did the auth one do" still answers.
    JANITOR_PRUNE_H: int = _env("JANITOR_PRUNE_H", 72)
    # The attention queue's own ceiling: a terminal record nobody has closed
    # (`closed_at == 0`) is exempt from the ordinary JANITOR_PRUNE_H sweep —
    # yanking a still-open loop off the board on a 72-hour clock is the
    # exact silent-loss failure the queue exists to prevent — but that
    # exemption cannot be permanent, or the queue never gets worked down
    # and 307 finished records just sit there.
    # A week: long enough that a recently-finished item with an open loop
    # is never yanked out from under the user, short enough that an attention
    # item nobody has touched in a week is treated as debris, not an open
    # loop, and archives like everything else.
    JANITOR_ATTENTION_PRUNE_H: int = _env("JANITOR_ATTENTION_PRUNE_H", 168)
    # Reclaim the WORKTREE (not the record — that's JANITOR_PRUNE_H's job),
    # and its branch, for a task that is finished, failed, or cancelled, the
    # instant it is safe: no uncommitted changes, tracked or untracked, and
    # no commits missing from every branch in JANITOR_INTEGRATION_BRANCHES.
    # Without it worktrees pile up by the dozen, at gigabytes apiece.
    # Was OFF by default while uncommitted work was being rescued. Cleared once
    # by hand, the worktrees regrew with nothing automatic pulling them back
    # down — most already fully merged, pure dead weight. Hand-swept
    # again, and within that same day the count was already
    # climbing again (91 worktree-carrying records on a fresh check). That
    # re-check is also what justifies flipping this on now rather than
    # leaving it for later: 75 of the 91 were reapable, the other 16
    # correctly held for a real reason (genuinely unmerged branches), zero
    # false holds. `taskctl worktrees` still names what would go and what is
    # being held and why, on demand.
    #
    # Fires on the janitor's own tick — which already includes the startup
    # pass, so "on session start" and "periodically while running" are the
    # same code path — rather than at the moment a branch is merged. There
    # is no merge event inside vori to hook: merges happen outside this
    # process, by hand or by the orchestrating session (the standing merge
    # permission), never through a vori call. Polling the existing adaptive
    # cadence (JANITOR_ACTIVE_S/JANITOR_IDLE_S) is the natural point that's
    # actually wired to something — cheap (a handful of git commands), and a
    # missed cycle costs nothing, same as every other janitor job here.
    JANITOR_REAP_WORKTREES: bool = _env("JANITOR_REAP_WORKTREES", True)
    # The branches a worktree's HEAD must be reachable from before its
    # worktree is considered safe to reap — reachable from ANY one of these
    # is enough. Comma-separated, same convention as EXTRA_DIRS.
    JANITOR_INTEGRATION_BRANCHES: str = _env(
        "JANITOR_INTEGRATION_BRANCHES", "main")
    # Extra branches a finished task counts as delivered into, for lanes cut
    # from `main` but merged into a release branch (`delivery.targets_for`).
    # Comma-separated; empty by default. Reporting only — the janitor's reap
    # rule stays on JANITOR_INTEGRATION_BRANCHES.
    DELIVERY_RELEASE_BRANCHES: str = _env("DELIVERY_RELEASE_BRANCHES", "")
    # The category tags the janitor may put on a task (comma list, in the
    # order the UI offers them). A tag, never a folder.
    TASK_CATEGORIES: str = _env("TASK_CATEGORIES", "Personal,Work,Ginu")

    # Launches `python -m vori.nightwatch run` as its own detached OS
    # process alongside the session and stops it on a clean shutdown — see
    # vori/nightwatch.py's module docstring for why it has to be a separate
    # process rather than a thread. Built but never wired to
    # anything until this flag; the only reason it ever ran was by hand.
    NIGHTWATCH: bool = _env("NIGHTWATCH", True)

    # ---- the gap before the first token -------------------------------------
    # The Haiku filler that used to react here is gone. It was structurally
    # asked to say something meaningful about an unfinished utterance, and
    # every failure mode — "go on" after you'd finished, a question your own
    # sentence had already answered — came from that. Post-hoc validation (the
    # 0017 judge) reintroduced the latency the filler existed to hide. The gap
    # is covered prompt-side instead: the main reply opens with a brief
    # orienting phrase, written with full context.

    # The ~3s between you finishing and the model's first token is API latency
    # and can't be closed. Optionally mark it with a soft two-note blip instead
    # of a spoken filler — a receipt rather than a fake reaction. Off by default.
    ACK_TONE: bool = _env("ACK_TONE", False)

    # Per-turn latency breakdown, printed and written to the transcript.
    # On by default: "it feels slow" is unfixable without knowing which of the
    # five serial stages is actually slow, and the console numbers were being
    # thrown away rather than recorded.
    SHOW_TIMING: bool = _env("SHOW_TIMING", True)

    # Whether to print the per-turn dollar figure the CLI reports.
    #
    # On a Claude subscription that number is NOTIONAL — it's what the tokens
    # would have cost at API rates. You aren't billed per turn; you're spending
    # against a usage window. Showing it there is just alarming, so it's hidden
    # unless you're actually on metered API billing (ANTHROPIC_API_KEY set).
    # Force it on with VORI_SHOW_COST=1.
    SHOW_COST: bool = _env("SHOW_COST", bool(os.environ.get("ANTHROPIC_API_KEY")))

    # ---- brain -------------------------------------------------------------
    CLAUDE_BIN: str = _env("CLAUDE_BIN", "claude")
    # Kept separate from CLAUDE_BIN: the engine registry probes each CLI in
    # its own vocabulary, and a shell alias for one must never masquerade as
    # the other.
    CODEX_BIN: str = _env("CODEX_BIN", "codex")
    # Kiro's CLI, detect-only: vori has no adapter for it, so the row shows
    # as "detected — not yet supported" and nothing tries to drive it. The
    # binary name is unverified (onboarding design §17 item 2) and is data
    # on purpose — a wrong guess reads as "not installed", never an error.
    KIRO_BIN: str = _env("KIRO_BIN", "kiro-cli")
    # DeepSeek is not a third CLI. It publishes an Anthropic-compatible
    # endpoint, so it runs on the Claude binary with two variables pointed
    # elsewhere — which is why there is no DEEPSEEK_BIN here.
    #
    # These two are read by the SESSION but never set on it. They are handed
    # to a worker's own process at spawn (`cli_bridge.bridge_for`), because a
    # base URL exported into this process would silently move the
    # conversation itself onto DeepSeek. Worker engine, never brain engine.
    # A plain DEEPSEEK_API_KEY is honoured so the usual spelling works;
    # VORI_DEEPSEEK_API_KEY still wins if both are set.
    DEEPSEEK_API_KEY: str = _env(
        "DEEPSEEK_API_KEY", os.environ.get("DEEPSEEK_API_KEY", ""))
    DEEPSEEK_BASE_URL: str = _env(
        "DEEPSEEK_BASE_URL", "https://api.deepseek.com/anthropic")
    # Antigravity / Gemini CLI: Google's AI agent CLI.
    # Discovered via GEMINI_BIN, gemini, or agy on PATH.
    GEMINI_BIN: str = _env(
        "GEMINI_BIN",
        "gemini" if shutil.which("gemini") else ("agy" if shutil.which("agy") else "gemini"),
    )
    GEMINI_API_KEY: str = _env(
        "GEMINI_API_KEY", os.environ.get("GEMINI_API_KEY", os.environ.get("GOOGLE_API_KEY", "")))
    GEMINI_BASE_URL: str = _env(
        "GEMINI_BASE_URL", "")
    # Where the CLI runs — this is the project it can see. Defaults to cwd.
    WORKDIR: str = _env("WORKDIR", "")
    # Empty = the adapter's declared main-role model (models.py: opus on the
    # Claude adapter — the sane floor for conversation and orchestration,
    # with the ceiling one `taskctl model <tier>` verb away). Setting this
    # is the user-override layer of. Empty NEVER
    # falls through to the CLI's account default: that silent inheritance is
    # what decision 0016 buried — at $10/$50 per Mtok, the top tier was
    # running the small talk.
    MODEL: str = _env("MODEL", "")
    # The Ginu permission mode: read_only / ask / edit / full_auto. Not a CLI
    # mode any more — the main engine is always spawned gated
    # (`--permission-prompt-tool stdio`) and the mode is a policy inside vori's
    # gate, so switching between Ask, Edit automatically and Full auto touches
    # no process. The live value is `permissions.current_mode()` (env, then
    # ~/.vori/permission-mode.json, then Full auto); the session mirrors it
    # here at start and on every switch. Old CLI spellings in
    # VORI_PERMISSION_MODE map once (bypassPermissions -> full_auto,
    # acceptEdits -> edit, plan -> read_only, default/vori -> ask).
    PERMISSION_MODE: str = _env("PERMISSION_MODE", "full_auto")
    # Workers get the vori permission gate regardless of the main session's
    # mode, on by default: they are the agent's hands (threat framing §4.1),
    # they run unattended, and their ask-tier questions already have a
    # delivery channel — the blocked-worker flow. Off = workers inherit
    # PERMISSION_MODE, exactly the pre-gate behaviour.
    WORKER_PERMISSIONS: bool = _env("WORKER_PERMISSIONS", True)
    # Standing grants ("always allow commits") — per action class, never
    # blanket, listed and revoked via /permissions. See permissions.Grants.
    PERMISSIONS_GRANTS_PATH: str = _env(
        "PERMISSIONS_GRANTS_PATH", str(_paths.home() / "permissions.toml"))
    # The Ginu permission mode the user picked (read_only / ask / edit /
    # full_auto), persisted so a restart keeps it. VORI_PERMISSION_MODE in
    # the environment still wins. See permissions.current_mode().
    PERMISSION_MODE_PATH: str = _env(
        "PERMISSION_MODE_PATH", str(_paths.home() / "permission-mode.json"))
    # Every classify/allow/deny decision, one JSONL row — the file the tier
    # table gets argued with from, like the turn log before it.
    PERMISSIONS_LOG_PATH: str = _env(
        "PERMISSIONS_LOG_PATH",
        str(_paths.home() / "permission-log.jsonl"))
    # Directories the CLI may reach outside WORKDIR, comma-separated. Without
    # these it is confined to the project it was launched in, which means the
    # vault and the global harness config are invisible to it — and the refusal
    # arrives as a spoken "I can't read that", mid-conversation.
    EXTRA_DIRS: str = _env("EXTRA_DIRS", "~")

    # ---- shell (vori/shell/tmux.py; side-navigation design §6) --------------
    # Every Shell terminal is a tmux session, and this is the only place the
    # binary is named — every call in vori/shell/tmux.py goes through it.
    # Default resolves on PATH, same posture as CLAUDE_BIN. The desktop
    # build could point this at a bundled sidecar binary later; nothing else
    # would need to change.
    TMUX_BIN: str = _env("TMUX_BIN", "tmux")
    # The cap is about a list staying legible, not about memory — only
    # visible shells hold a pty, so an idle shell past the cap still costs
    # nothing but a row (design.md assumption 10).
    SHELL_MAX: int = _env("SHELL_MAX", 16)
    # tmux has `exit-empty on`, and every call above runs on tmux's DEFAULT
    # socket with no `-L`/`-S` anywhere — shared with the user's real shells
    # and with every other process on the machine that types `tmux`. A test
    # that adopts an unrecognised `vori-*` session (`registry.reconcile`) and
    # kills everything it thinks it owns can, on that shared socket, adopt
    # and kill someone else's live session — and the server exits behind it.
    # Empty (the default) means the real default socket, unchanged for
    # production use. Tests set this to a private, per-run name so
    # `list-sessions` on it can only ever see sessions that test itself created
    # — the class of bug becomes impossible rather than merely less likely.
    TMUX_SOCKET: str = _env("TMUX_SOCKET", "")

    # ---- the UI layer (components.py / screen.py) ---------------------------
    # Two flags, independent. The hard requirement in the UI-layer spec §1.3
    # still stands and is unchanged: flag-OFF IS the current program, not a
    # degraded cousin of it. What changed is only which side is
    # the default. Panels were off because they were under development and
    # might annoy in daily use; that was a development-phase default, and the
    # layer is now stable enough to live with. Components stay off — nobody
    # has asked for them yet, and the flags die independently by design.
    UI_COMPONENTS: bool = _env("UI_COMPONENTS", False)
    UI_PANELS: bool = _env("UI_PANELS", True)
    # The one absolute number in the whole layer (§4.3): the width below
    # which a split is refused — and collapsed, if the window shrinks under
    # it mid-split. 120 is the spec's hypothesis, to be tuned on the real
    # setup, not defended.
    UI_MIN_SPLIT_COLS: int = _env("UI_MIN_SPLIT_COLS", 120)
    # TURN_RULE_MAX lived here and is gone. It capped the turn
    # rule at 60 columns to stop a rule drawn wide from wrapping into three
    # rows of dashes after a resize — a real hazard, since line-drawing
    # characters don't reflow the way text does. The rule is now measured
    # from the name it sits on (ui.py's `_rule_width`), which is eight or
    # nine columns, so there is nothing left for a cap to protect against and
    # a knob that can only ever cut into the name is worse than no knob.
    # A panel idle this long while the conversation moved elsewhere closes
    # itself with one spoken line — reopening is cheap (§4.9).
    UI_PANEL_IDLE_CLOSE_S: int = _env("UI_PANEL_IDLE_CLOSE_S", 420)
    # Per-pane scrollback bound (§4.6): a runaway worker fills a window,
    # never the memory.
    UI_PANEL_BUFFER_LINES: int = _env("UI_PANEL_BUFFER_LINES", 5000)
    # The explicit redraw cap (§6.2): panes repaint on this clock. Load
    # shedding drops this before it drops panels.
    UI_REDRAW_HZ: float = _env("UI_REDRAW_HZ", 4.0)

    # ---- the web scratchpad's own idle-close (padclose §2) -------------------
    # A sibling of UI_PANEL_IDLE_CLOSE_S above, scoped to the browser pad
    # rather than the terminal split, and shaped differently: it never just
    # closes. Idle elapses, THEN a countdown appears in the pad's own banner,
    # and only an untouched countdown actually closes it — never a silent
    # vanish. SCRATCHPAD_AUTOCLOSE turns the whole mechanism off; it is on,
    # because what made it irritating was never the closing itself but the
    # three faults fixed below — reading not counting as activity, a floor
    # too short to finish a panel in, and a keep-open that only snoozed.
    #
    # "Idle" counts interaction with the pad itself only — scrolling it,
    # zooming, its full-screen/light-mode controls, opening a diagram full
    # screen, selecting its text, or the pointer merely moving over it while
    # it's being read (throttled client-side to about once a second, so
    # reading counts without a timer restart on every mousemove). Talking to
    # vori does not reset it: conversation is continuous, so if it did the
    # pad would never close.
    #
    # The countdown's own "keep open" control is a latch, not a snooze:
    # press it once and auto-close is done for that pushed content for
    # good — no more idle clock, no more banner — until the next push
    # replaces it and starts clean. Ordinary interaction above still only
    # restarts the clock.
    #
    # The idle window scales with how much is actually there to read — a
    # floor, plus one increment per SCRATCHPAD_IDLE_PER_CHARS characters of
    # the pushed content's raw source (a diagram's source counts the same
    # way prose does — one measure, no per-type cases), capped so nothing
    # defers forever:
    #
    #   idle_s = min(ceiling, floor + (chars // per_chars) * per_chars_s)
    SCRATCHPAD_AUTOCLOSE: bool = _env("SCRATCHPAD_AUTOCLOSE", True)
    SCRATCHPAD_IDLE_FLOOR_S: int = _env("SCRATCHPAD_IDLE_FLOOR_S", 60)
    SCRATCHPAD_IDLE_PER_CHARS: int = _env("SCRATCHPAD_IDLE_PER_CHARS", 400)
    SCRATCHPAD_IDLE_PER_CHARS_S: int = _env("SCRATCHPAD_IDLE_PER_CHARS_S", 1)
    SCRATCHPAD_IDLE_CEILING_S: int = _env("SCRATCHPAD_IDLE_CEILING_S", 120)
    SCRATCHPAD_CLOSE_COUNTDOWN_S: int = _env("SCRATCHPAD_CLOSE_COUNTDOWN_S", 15)

    # ---- local audio hardware ----------------------------------------------
    # An install-time fact about the machine, set by whoever provisions it —
    # never sniffed from `/dev/snd` or `pactl` and never inferred from an
    # absence that could mean anything.
    # True everywhere by default; a cloud box with no sound card that will
    # only ever be reached over a paired browser or phone sets
    # `Environment=VORI_LOCAL_AUDIO=0` once, in whatever starts vori there.
    #
    # False stops three things, all of them today's silent-infinite-retry
    # gap (§2.3): `platform.select.choose("audio")` short-circuits to
    # `Absent` before probing for hardware; `Ears`/`Mouth`'s plain-stream
    # fallback refuses to open `legacy_audio_index` at all instead of
    # retrying forever; and `session._start_aec`/`coupling.detect()` no-op
    # instead of attempting to bring up or measure a room that does not
    # exist.
    LOCAL_AUDIO: bool = _env("LOCAL_AUDIO", True)

    # Set by whatever launched this engine headless (VS Code extension
    # design §2.3, T5): no window, audio off, `/health` says so. False
    # everywhere by default; T5 is the first thing that ever sets
    # `VORI_HEADLESS=1`, on the child it spawns for `--headless`.
    HEADLESS: bool = _env("HEADLESS", False)

    # ---- audio devices -----------------------------------------------------
    # Worth setting explicitly, because the obvious config is the bad one.
    #
    # If AirPods are used as BOTH mic and speaker, macOS drops the whole device
    # into call-quality mode for as long as the mic is open — and this design
    # holds the mic open the entire session for barge-in. Kokoro would then
    # always play through a degraded codec, which sabotages the one thing you're
    # judging by ear.
    #
    # Better: built-in mic for input, AirPods for output. The AirPods still play
    # into your ears, so the built-in mic can't hear them — the echo path stays
    # closed and you keep full-quality playback. Wired earphones also avoid it.
    #
    # Accepts a device index or a substring of its name (see `scripts/devices.py`).
    INPUT_DEVICE: str = _env("INPUT_DEVICE", "")
    OUTPUT_DEVICE: str = _env("OUTPUT_DEVICE", "")
    # A headset's microphone belongs with its speaker. When the device we are
    # playing through also offers an input, listen on that input — even if
    # INPUT_DEVICE names something else.
    #
    # Overriding an explicit setting needs justifying, so: the reason anyone
    # pins the built-in mic while wearing earphones is playback quality. macOS
    # keeps Bluetooth on the high-quality profile only while nothing is using
    # the headset's mic, so avoiding it keeps the audio clean. That is a real
    # trade and a defensible one for listening to music. It is the wrong way
    # round for a conversation, where the thing being optimised away is the
    # half where you talk — you end up on a far-field mic across the room while
    # wearing something with a microphone an inch from your mouth, and no
    # amount of gate tuning downstream recovers a voice that was never captured
    # properly.
    #
    # Set false to keep whatever INPUT_DEVICE says, no matter what.
    FOLLOW_OUTPUT_MIC: bool = _env("FOLLOW_OUTPUT_MIC", True)

    # Devices come and go mid-session — AirPods leave for a phone call, a dock
    # is unplugged — and the failure is silent. A stream opened against the old
    # device keeps "playing" into nothing: no error, no sound, no clue. Worse,
    # nothing pulls the AirPods back, because a device only switches to the Mac
    # when something *asks* for an audio route, and we never ask again.
    #
    # So watch the default device and reopen when it changes. Reopening is also
    # what asserts the route, which is why the same action both fixes the
    # session and brings the earphones back.
    DEVICE_WATCH: bool = _env("DEVICE_WATCH", True)
    DEVICE_POLL_MS: int = _env("DEVICE_POLL_MS", 900)
    # A handover isn't atomic. The default can land on the built-in speakers for
    # a beat on its way somewhere else, and reopening against that intermediate
    # state means doing the whole thing twice — and hearing both.
    DEVICE_SETTLE_MS: int = _env("DEVICE_SETTLE_MS", 700)
    # Longest any one PortAudio call waits for the process-wide lock in
    # `platform/legacy_audio_index.py` before giving up with "audio is busy".
    # Bounded so a wedged native call degrades into the ordinary open-failed
    # path instead of stacking every other audio thread behind it.
    PORTAUDIO_LOCK_WAIT_S: float = _env("PORTAUDIO_LOCK_WAIT_S", 5.0)
    # A device change re-measures the room (see coupling.py), and the probe
    # plays a sound — so the handler waits for a safe moment first: Kokoro
    # already stopped, you not mid-utterance. Bounded, because a device that
    # left mid-conversation must not leave the session wedged waiting for a
    # silence that never comes. Only spent when the pair is new; a cached
    # verdict answers without playing anything.
    DEVICE_REPROBE_MAX_WAIT_MS: int = _env("DEVICE_REPROBE_MAX_WAIT_MS", 4000)
    # The device a person picked in the app, kept across restarts: a
    # preference like VOLUME_PATH. `null` for a leg means "follow the system".
    AUDIO_CHOICE_PATH: str = _env(
        "AUDIO_CHOICE_PATH", str(_paths.home() / "audio-choice.json"))
    # A chosen device that is present but fails to open is treated as
    # unavailable for this long, so a half-connected Bluetooth device cannot
    # cause a rebuild loop.
    DEVICE_CHOICE_RETRY_S: float = _env("DEVICE_CHOICE_RETRY_S", 60.0)
    # The whole of one user-initiated device switch, close to open. Same
    # number as `platform.audio.STARTUP_DEADLINE_S`.
    DEVICE_SWITCH_DEADLINE_S: float = _env("DEVICE_SWITCH_DEADLINE_S", 20.0)
    # The Devices tab's "Play test sound": the tone's length (make_test_tone
    # builds to it; the button reads "Playing…" for this plus half a second)
    # and the pause before another press is accepted.
    TEST_SOUND_S: float = _env("TEST_SOUND_S", 0.8)
    TEST_SOUND_COOLDOWN_S: float = _env("TEST_SOUND_COOLDOWN_S", 1.5)
    # The wake path already pauses the watchdog across its rebuild
    # (session.py's `_recover_from_sleep`); a device change tears down and
    # rebuilds the exact same audio path and was missing that pause entirely
    # (device-change-diagnosis.md §4) — the watchdog fired into the teardown,
    # raced its own restart against `_refresh_portaudio`, and latched dead.
    # This has to outlast the worst case, not the common one:
    # `_start_aec` goes through the platform selector, which gives the audio
    # candidate `VERIFY_ATTEMPTS` (2) goes, and each `coreaudio_vpio.start`
    # takes up to 15s across 3 internal attempts (`darwin/audio.py`) —
    # 2 * 3 * 15 = 90s, plus the self-checks and teardown either side of it.
    # Rounded well past that.
    DEVICE_REPROBE_WATCHDOG_PAUSE_S: float = _env(
        "DEVICE_REPROBE_WATCHDOG_PAUSE_S", 120.0)

    # ---- surviving the lid closing (wakeup.py) ------------------------------
    #
    # The machine sleeping is the device-change problem's bigger sibling, and
    # it used to be entirely invisible: the CLI child survived suspended but
    # its connection did not, so the first turn after waking hung; every
    # duration in the process had the whole sleep dumped into it at once; and
    # background workers sat behind a dead socket with nobody to tell them.
    WAKE_WATCH: bool = _env("WAKE_WATCH", True)
    # How often the two clocks are compared. Cheap — two clock reads — so the
    # only thing this trades is how soon after the lid opens recovery starts.
    WAKE_POLL_S: float = _env("WAKE_POLL_S", 5.0)
    # Unaccounted time below this was scheduling jitter, a GC pause, or a
    # model load holding the GIL — none of which need a bridge restart. Well
    # above anything the process does to itself, well below any lid close
    # worth recovering from.
    WAKE_MIN_SLEEP_S: float = _env("WAKE_MIN_SLEEP_S", 60.0)
    # Resume background workers on wake WITHOUT asking (docs/decisions and
    # the worker architecture's §2): the user consented when they started the work,
    # and a prompt waiting on their return is the thing this exists to avoid.
    # Off turns the whole worker half off, not the reporting — a worker that
    # was running is still named in the wake report either way.
    WAKE_RESUME_WORKERS: bool = _env("WAKE_RESUME_WORKERS", True)
    # The cold-start twin of the above (resume design §10): lanes that were
    # running when vori quit, was killed or the machine rebooted are picked
    # back up at boot, told in words that they were interrupted. Off means
    # the same as WAKE_RESUME_WORKERS off — named, not resumed, verb offered.
    RESUME_INTERRUPTED_LANES: bool = _env("RESUME_INTERRUPTED_LANES", True)
    # Lane reuse (vori/lane_reuse.py): how long after a lane FINISHES a
    # `send` to it relaunches the same engine session in the same worktree
    # instead of answering "no live worker". Counted from the record's
    # `terminal_at`, so each follow-up's own finish resets it. The reaper
    # holds the worktree for the same span. 0 turns reuse off.
    LANE_REUSE_WINDOW_S: int = _env("LANE_REUSE_WINDOW_S", 1800)
    # How long the spoken half of the wake report stays worth saying. Longer
    # than an ordinary report's TTL: opening the lid means the user IS coming back,
    # so the line should survive the walk to the desk, but a report spoken
    # into a session the user never rejoined is noise.
    WAKE_REPORT_TTL_S: float = _env("WAKE_REPORT_TTL_S", 600.0)

    # Speaker mode: route BOTH directions through Apple's echo canceller (the
    # VoiceProcessingIO unit) via the native helper in native/, so the mic can
    # stay open without hearing Kokoro.
    #
    # On by default. It was off on the theory that earphones don't need it and
    # the processing isn't free — but the cost turned out to be small (Whisper
    # wants 16 kHz regardless, so what's left is gain-control and suppressor
    # artefacts) and the failure it prevents is total: on speakers, its own voice
    # comes back as your next turn and the conversation eats itself. Detecting
    # earphones to decide would be guessing from a device name that lies —
    # a dock, a display, a virtual device. Always-on costs a little quality;
    # guessing wrong costs the session.
    SPEAKER_MODE: bool = _env("SPEAKER_MODE", True)

    # The above stands as the default and as the answer whenever we don't know.
    # What changed is that we can now find out: `coupling.py` plays a short
    # quiet burst at startup and listens for it coming back, which settles the
    # question the device name could only guess at. On a real speaker the
    # canceller comes up exactly as before; on earphones it is skipped, and with
    # it Apple's residual suppressor — the part that was gating your voice
    # whenever Kokoro was talking, upstream of every threshold in this file.
    #
    # Cached per device pair, so the burst is heard once per pair of devices,
    # not once per session. `--speaker` still forces it on and skips the probe.
    COUPLING_PROBE: bool = _env("COUPLING_PROBE", True)
    # Long enough for a stable RMS over a noisy room, short enough to read as a
    # startup sound rather than an event.
    COUPLING_PROBE_MS: int = _env("COUPLING_PROBE_MS", 350)
    COUPLING_QUIET_MS: int = _env("COUPLING_QUIET_MS", 250)
    # How much louder the room has to get before we call it a speaker. Generous
    # on purpose: the two populations are not close together — a speaker returns
    # its own output many times the noise floor, an earbud returns nothing at
    # all — so this sits in a wide empty gap rather than on a boundary, and the
    # cost of the two errors is not symmetric. Too low and we run the canceller
    # we didn't need; too high and it eats itself on speakers.
    COUPLING_PROBE_SNR: float = _env("COUPLING_PROBE_SNR", 2.5)
    # The probe's playback half must always finish. `sd.wait()` blocks until
    # the burst has been consumed, and playback into a device that just left
    # the table never reports consumed — it hangs, which is the wedge where
    # `/remeasure` logged "re-measuring…" and then never came back. The whole
    # probe (quiet baseline + burst + tail) is well under a second on healthy
    # hardware; this is the bound that turns "playback into a gone device" from
    # a hang into a raised TimeoutError, which `detect()` turns into a logged
    # failure the next `/remeasure` can retry from.
    COUPLING_PROBE_TIMEOUT_S: float = _env("COUPLING_PROBE_TIMEOUT_S", 5.0)
    # The line under which "the room" was not a room — see `coupling.py`'s
    # module docstring for the failure this exists for. Both
    # halves of the coupling measurement come off the same capture stream,
    # so a stream delivering nothing reads as room 0, probe 0, ratio 0:
    # perfect, confident earphones. This is the RMS floor below which that
    # reading is treated as a dead capture rather than a quiet room.
    #
    # 1e-5 sits in a gap two decades wide, with a measured edge on each
    # side rather than a guess in the middle:
    #   · below — 1e-6 is the digital-silence line `coreaudio_vpio`'s own
    #     self_check already stands behind ("a working mic's thermal noise
    #     alone sits orders of magnitude above 1e-6"), and the broken
    #     entries read 0.0 exactly, well under that. The principle is the
    #     house's already, not a new one: test_audiodevidx.py §4 is titled
    #     "zero frames is a broken device, not a quiet room".
    #   · above — the quietest genuinely-measured floor on record in
    #     `coupling.json` is an AirPods Pro mic, in an ear, in a quiet room,
    #     at 1e-4. This is a full decade below that, so the earphone
    #     verdicts that motivated the whole probe keep working.
    # Wrong in the low direction costs one extra probe; wrong in the high
    # direction would start calling real earphones unmeasurable and run the
    # canceller on them, which is the tolerable error but not a free one.
    COUPLING_MIN_ROOM_RMS: float = _env("COUPLING_MIN_ROOM_RMS", 1e-5)

    # The passthrough gate in `coreaudio_vpio.self_check`: how many times over the
    # room floor its own probe may come back before the canceller is judged
    # absent. The two populations are far apart here too — a working canceller
    # measured 18–28× during the short probe (it is still converging that
    # early), raw passthrough ~200× — so this sits in the wide gap between
    # them. 30 was tried first and sat inside the working tail: a healthy
    # instance failed at 33× and got relaunched for nothing.
    # macOS 26's VP unit comes up dead, passthrough, or working, at random,
    # per launch.
    AEC_MAX_LEAK: float = _env("AEC_MAX_LEAK", 60.0)

    # ---- the product API's one host -----------------------------------------
    #
    # Every first-party endpoint the app calls by name derives from this one
    # value — feedback (feedback.py), anonymous statistics
    # (statistics_sender.py) and the artifact checker's contact link
    # (verify.py) — so promoting from the beta host to the apex is a one-line
    # change here and nowhere else. Host-side account and sign-in commands,
    # when they land, mint from it too.
    #
    # NOT the relay. `remote.vori.dev` (REMOTE_URL below) is a different host
    # with its own env var, and folding the two together would make a relay
    # move look like a product-API move.
    #
    # NOT the release manifest either, not anymore — see RELEASES_BASE_URL
    # just below. The two used to be the same value; they stopped being one
    # when the API started on beta while the installer's home stayed
    # fixed at the apex forever.
    API_BASE_URL: str = _env("API_BASE_URL", _brand.SITE_ORIGIN)
    # Master switch for the usage-statistics sender. Off (VORI_STATS=0) means
    # nothing is posted whatever consent says — tests and CI set it so a boot
    # on a scratch home can never mint a device in the real stats table.
    STATS: bool = _env("STATS", True)

    # ---- the release manifest's one host, deliberately not the line above --
    #
    # "API runs on beta, then the apex" is a decision about where the *API*
    # lives while it matures. The installer's manifest has no such runway:
    # `scripts/release_manifest.py`'s PUBLIC_BASE publishes it to the apex
    # on day one and it stays there forever, because a URL baked into a
    # shipped build has to outlive whatever host the API is on this month.
    # `vori-server`'s beta distribution refuses to serve `/releases/*` on
    # purpose (site-stack.ts) — coupling this to API_BASE_URL would 404 the
    # update check the moment that's true, which is what it did until this
    # was split out. `scripts/test_releases_base_url.py` pins this default
    # against release_manifest.PUBLIC_BASE so the two can never drift apart
    # again without a test going red first.
    RELEASES_BASE_URL: str = _env("RELEASES_BASE_URL", _brand.RELEASES_BASE_URL)

    # ---- remote access (vori/remote/*) -----------
    # ON by default. Off still means *absent*, not idle —
    # "the rule that overrides everything" (remote-build-plan.md) is that
    # flag-off is byte-for-byte today's program, so every caller imports
    # vori/remote/ behind this flag rather than unconditionally. That rule
    # is why defaulting this on is cheap: construction reads the secret off
    # disk and builds a client object, and NOTHING contacts the server until
    # `/remote` actually opens a session. A missing secret sheds to one quiet
    # line. So the flag bought a guarantee, not a runtime cost, and the
    # guarantee is unchanged by which way it points.
    REMOTE: bool = _env("REMOTE", True)
    # The server's base URL. Empty means unconfigured, so a bare "/remote"
    # can answer "not set up" instead of guessing one — same posture as
    # OWNER_NAME falling back to "" rather than a guessed name.
    REMOTE_URL: str = _env("REMOTE_URL", _brand.RELAY_ORIGIN)
    # Where the PHONE reaches the stack, when that differs from where the
    # Mac does. Empty means "same as REMOTE_URL" — the deployed case, one
    # domain for both. It differs exactly in local LAN testing
    # (in the server repo): the Mac talks plain http to
    # the signalling server on loopback, while the phone needs the https
    # vite origin on the LAN IP for its mic permission — and the QR must
    # encode the phone's door, not the Mac's.
    REMOTE_PUBLIC_URL: str = _env("REMOTE_PUBLIC_URL", _brand.RELAY_ORIGIN)
    # The Mac->server bearer secret (vori-server ADR 0006): one long random
    # value, provisioned once alongside the server and dropped here by hand —
    # this repo never generates or rotates it, and it never reaches a log
    # file (screen and memory only).
    # load_remote_secret() below is the only reader; it refuses a file
    # readable outside its owner, the same posture session.start() already
    # gives the transcript roots.
    REMOTE_SECRET_PATH: str = _env(
        "REMOTE_SECRET_PATH", str(_paths.home() / "secrets/remote")
    )
    # wire-protocol.md §2: the Mac polls for a waiting offer at this cadence
    # whenever a session is open and has no live peer.
    REMOTE_OFFER_POLL_S: float = _env("REMOTE_OFFER_POLL_S", 2.0)
    # wire-protocol.md §9.1's proposed default — a hypothesis to tune once a
    # real frame is painted on a real phone, not a measured number.
    REMOTE_FRAME_WINDOW_LINES: int = _env("REMOTE_FRAME_WINDOW_LINES", 100)
    # wire-protocol.md §9.2: how often session/kind:"duration" repeats after
    # the handshake burst.
    REMOTE_DURATION_TICK_S: int = _env("REMOTE_DURATION_TICK_S", 60)
    # wire-protocol.md §7's exact-match version gate. Bump this in the same
    # commit that changes the wire doc in a way that isn't purely additive —
    # never on its own.
    REMOTE_PROTOCOL_VERSION: int = _env("REMOTE_PROTOCOL_VERSION", 1)
    # remote-build-plan.md ruling 4: no default duration, and `/remote
    # <duration>` is bounded to this range — the security bound on the
    # credential's lifetime, not a UX nicety. Widening it is a deliberate
    # config change ("a settings override, not a command-line argument"),
    # never something a duration string typed at the prompt can reach past.
    REMOTE_MIN_DURATION_S: int = _env("REMOTE_MIN_DURATION_S", 1800)
    REMOTE_MAX_DURATION_S: int = _env("REMOTE_MAX_DURATION_S", 43200)
    # REMOTE_REPLY_GAIN_DB lived here: the phone is too quiet at maximum volume
    # because starting Apple's echo canceller forces the PhoneCall volume scale, already
    # pinned at maximum with no headroom, so the lever left is the reply's
    # own level before it leaves for the phone. It was a flat gain applied
    # only in `vori/remote/audio.py`'s `RemoteSink`, sized from one measured
    # sentence — and `Mouth`'s matching `LOCAL_REPLY_GAIN_DB` was the
    # identical guess for the Mac's own speaker. One per-sentence loudness
    # stage replaced both,
    # upstream of every sink (`vori.audio_dsp.normalize_sentence`,
    # applied in `Mouth._synth_loop`), so the two can never stack and the
    # target no longer depends on which single sentence was measured.
    # remote/log.py: one append-only row per lifecycle event. Cause 8 of the
    # diagnosis — the remote layer wrote nothing durable, so two investigations
    # in one month had to infer what happened instead of reading it. The
    # pairing token still never reaches it; `log.event` drops the forbidden
    # field names at the choke point.
    REMOTE_LOG: bool = _env("REMOTE_LOG", True)
    REMOTE_LOG_PATH: str = _env(
        "REMOTE_LOG_PATH", str(_paths.home() / "remote-log.jsonl"))
    # How long a drop may hold the mic and speaker pointed at a peer that is
    # gone before the session takes them back (`_wire_remote.on_peer_closed`).
    # Long enough for a lift, a tunnel or a cell handover; short enough that
    # a drop costs seconds instead of the rest of the session, which is what
    # it cost. Not a tuning knob so much as a ceiling: while it
    # runs, vori is deaf and mute at the desk too.
    # 8 s, not the 20 s it was previously, and the number is measured
    # rather than chosen. Across the
    # 275 `peer_closed` rows in ~/.vori/remote-log.jsonl, a phone that comes
    # back at all comes back fast: 69 % inside 3 s, 78 % inside 8 s, 81 %
    # inside 20 s. The whole of the 8→20 s band is 8 drops out of 275 (2.9 %)
    # — and losing that band costs those 8 one extra hand-off, not a broken
    # session, because a phone that lands after the window is adopted again
    # by `on_peer_connected` (189 times in the same log). What the 12 seconds
    # bought back is 12 fewer seconds of guaranteed deafness on the 31 % of
    # drops where nothing comes back at all. Going lower stops paying: 5 s
    # would cost 12 more hand-offs to save 3 more seconds.
    REMOTE_DROP_REVERT_S: float = _env("REMOTE_DROP_REVERT_S", 8.0)

    # How long a remote transport may hold the microphone while delivering no
    # audio at all before the session takes it back (`_wire_remote`'s peer
    # tick). A phone connecting is not a phone that can be heard through:
    # `on_peer_connected` fires when the data channel opens, and the inbound
    # media track is a separate thing that may never arrive
    # eight consecutive re-pairs adopted the mic onto peers whose ICE then
    # failed, and nothing but a 25 s idle check and a 20 s timer behind it
    # ever noticed.
    #
    # 6 s, measured the same way. A live browser sends real frames of
    # near-zeros at full cadence even in silence (remote/audio.py's module
    # doc), so inbound audio is a heartbeat, not a voice-activity signal:
    # across 8 249 consecutive `source_push` rows inside connected spans,
    # 99.4 % are within 1.2 s of each other and only 0.18 % exceed 6 s — and
    # the distribution is flat from 6 s to 20 s, so a six-second silence is
    # never jitter in this data, it is an outage. The other side of it: the
    # first inbound frame after `peer_connected` arrived within 0.98 s on
    # every one of 21 connects, so 6 s is six times the worst observed
    # start-up and cannot punish a connection that is going to work.
    #
    # The trade, stated: a phone whose mic genuinely stalls past 6 s with the
    # connection otherwise healthy (iOS backgrounding does this) has its
    # audio parked on the Mac. It costs one hand-off and one system line, and
    # the same tick adopts it straight back when frames resume.
    # AMENDED. That trade was priced wrong and the reasoning above
    # is kept because it is where the error is. "Only 0.18 % exceed 6 s" was
    # measured over spans that this very deadline had already truncated —
    # every silence longer than six seconds ended in a hang-up, so of course
    # almost none were observed. The same rule
    # fired four times in fifteen minutes and every drop began with it. This
    # number now governs ONE direction only: how fresh an inbound frame must
    # be for a parked phone to count as audible again and win the mic back.
    # Coming home is `REMOTE_AUDIO_STALL_S` below, which is a different
    # question with different evidence behind it.
    REMOTE_AUDIO_PROVE_S: float = _env("REMOTE_AUDIO_PROVE_S", 6.0)

    # How long inbound audio may be quiet before the Mac asks whether the
    # phone is still there at all. Longer than PROVE_S because it answers a
    # heavier question, and because the clock does not run at all while vori
    # is speaking, this is 25 s of quiet AFTER the mouth stopped — a length
    # of pause nobody produces by accident mid-conversation. It is also
    # matched to REMOTE_PEER_IDLE_S on purpose: the corroborating signal is
    # the data channel going quiet for that long, so a shorter deadline here
    # would only ever reach a verdict of "not yet".
    REMOTE_AUDIO_STALL_S: float = _env("REMOTE_AUDIO_STALL_S", 25.0)

    # The tail on "vori is speaking". `mouth.silent_for` reads 0.0 while we
    # are audible and counts up from the moment the room goes quiet; inside
    # this window a silent microphone is the person being polite, not a
    # failure. Two seconds covers the gap between two sentences of a reply
    # (OUTPUT_HANGOVER_MS already holds `is_speaking` across it) plus the
    # beat before the user answers.
    REMOTE_AUDIO_SPEAK_GRACE_S: float = _env("REMOTE_AUDIO_SPEAK_GRACE_S", 2.0)

    # How long a peer must survive before the session stops treating its
    # death as part of a storm. Peer lifetimes in the same log are bimodal:
    # the median is 42.9 s and the 25th percentile 41.7 s — a dense cluster
    # against the ~40 s WebKit ICE timer (docs note `remote-drop-is-mid-tts`)
    # — while the 75th percentile is 280 s. 63 % of peers die inside a
    # minute. A peer that reaches 60 s has cleared the cliff; one that does
    # not proves nothing about the path.
    REMOTE_PEER_PROVEN_S: float = _env("REMOTE_PEER_PROVEN_S", 60.0)

    # How many unproven peers in a row before the microphone stops following
    # the phone out on trust. Two, because the first drop is the one the
    # revert window exists for — a lift, a tunnel — and the second drop in a
    # row is evidence that reconnecting is not producing a working path.
    # Above this count the audio comes home the instant a peer closes, with
    # no window at all, and the next peer has to deliver audio before it gets
    # the mic. The storm was eight such re-pairs over six minutes;
    # at this threshold it costs one window, not eight.
    REMOTE_UNPROVEN_DROPS: int = _env("REMOTE_UNPROVEN_DROPS", 2)

    # A phone that posts a fresh offer while the Mac still holds a peer wins:
    # the Mac drops its own and answers. Without this the Mac refuses to even
    # LOOK for an offer until its peer dies, and its peer dies of aioice
    # consent freshness — CONSENT_INTERVAL(5) x CONSENT_FAILURES(6), measured
    # at 29.8 s and 29.1 s — while the phone's answer-poll
    # budget is 30 attempts at 1 s. Recovery was a coin flip on a one-second
    # margin, and it landed wrong the second time. Off restores the old
    # poll-only-when-idle behaviour, for a bisect and nothing else.
    REMOTE_OFFER_PREEMPTS: bool = _env("REMOTE_OFFER_PREEMPTS", True)

    # How long a state-dialect phone may say nothing before the Mac treats it
    # as gone. vori-web pings every 10 s, so this tolerates two consecutive
    # missed pings and still notices a dead phone in a fraction of the ~30 s
    # consent-freshness window that used to be the Mac's only signal — which
    # matters because the mic and speaker point at that peer the whole time.
    # 0 disables the check. Frame-dialect phones have no heartbeat and are
    # never subject to it.
    # The phone's own liveness verdict is 5 s x 6 = 30 s (state-sync T10,
    # `Connection`'s remote ping options), aligned with aioice's consent
    # window so the two detectors agree instead of racing. This sits one
    # ping interval past it: the Mac gives the phone the chance to notice
    # first and re-open its own channel (T11) before declaring it gone.
    # 0 disables the check. Frame-dialect phones have no heartbeat and are
    # never subject to it.
    REMOTE_PEER_IDLE_S: float = _env("REMOTE_PEER_IDLE_S", 35.0)

    # ---- the outbound sender to a paired phone (state-sync §4.3) -----------
    # How many bytes of BULK may be in flight to the phone at once. Not a
    # politeness limit: in aiortc a message is chunked whole into SCTP's
    # outbound queue and nothing behind it moves until every chunk has been
    # transmitted once, so the longest a pong can wait behind bulk is one
    # frame's worth of chunks. With no frame over PART_MAX (8 KB, remote
    # audio starvation analysis B1) that is under 0.2 s at 40 KB/s and
    # under 0.1 s on a LAN. The window is only an ack clock: the phone
    # reports `rx` on receipt (>= 2 KB, at most every 50 ms), and the
    # burst and the bucket below pace the relay, not the window. `bufferedAmount`
    # cannot be used instead: aiortc decrements it when a message is
    # CHUNKED, not when it is sent, so it reads 0 with a thousand chunks
    # still queued.
    REMOTE_BULK_WINDOW_BYTES: int = _env("REMOTE_BULK_WINDOW_BYTES", 32 * 1024)

    # The size ceiling on the CONTROL class (remote-state-transport design
    # §6.1). `PeerSender.submit` classifies a frame as control by type AND
    # size: pong/ack/result/hello/error (and anything stamped `urgent`)
    # only skip the window while they serialize to CTL_MAX bytes or fewer.
    # Above it, the same frame is bulk — windowed and budgeted like
    # everything else, just not split (that split is a later piece). This
    # is what an `archived_list` ack of 1.88 MB used to dodge: "ack" alone
    # was enough to let it wall the one aiortc outbound queue every other
    # channel waits on.
    CTL_MAX: int = _env("CTL_MAX", 2 * 1024)

    # The most bulk bytes `PeerSender` will hand to the data channel in one
    # admitted emission (remote audio starvation analysis B1). Below this,
    # aiortc's `channel.send()` still fragments into SCTP chunks internally,
    # but ~3 chunks is small enough that a burst of them does not evict a
    # 20 ms Opus RTP packet from coturn's `max-bps=64000` policer the way a
    # whole 48 KB part used to. A large bulk item leaves as several of
    # these instalments, one `_arm()` wait apart, rather than one wall.
    REMOTE_BULK_BURST_BYTES: int = _env("REMOTE_BULK_BURST_BYTES", 4 * 1024)

    # Until the phone reports what it has received (T8's `rx` on the control
    # channel), the window has no real ack to open on. The interim: treat
    # everything sent as acked once the channel reports nothing buffered AND
    # this long has passed. Deliberately conservative and deliberately
    # temporary — it is a timer pretending to be a measurement.
    REMOTE_BULK_DRAIN_S: float = _env("REMOTE_BULK_DRAIN_S", 1.5)

    # Bulk bytes per second when the phone reports a RELAY candidate pair,
    # where coturn's own policer (max-bps=64000) drops whatever exceeds it
    # without caring which stream it belonged to. 24 KB/s + 11 KB/s of Mac
    # speech + 6 KB/s of phone mic = 41 KB/s, inside the measured 0 %-loss
    # region. 0 means unlimited, which is what a direct pair gets: there is
    # no policer on the path and the link is the only limit.
    REMOTE_BULK_KBPS_RELAY: float = _env("REMOTE_BULK_KBPS_RELAY", 24.0)
    REMOTE_BULK_KBPS_DIRECT: float = _env("REMOTE_BULK_KBPS_DIRECT", 0.0)

    # The adaptive step on top of the budget above, driven by the phone's
    # own concealment (the one metric that IS the requirement). Halve the
    # budget when concealment exceeds CONCEAL_HIGH over three samples while
    # the Mac is speaking; grow it back by 1.5x after 10 s under
    # CONCEAL_LOW. Floor so a bad minute never stops state moving entirely.
    REMOTE_BULK_ADAPT: bool = _env("REMOTE_BULK_ADAPT", True)
    REMOTE_BULK_KBPS_FLOOR: float = _env("REMOTE_BULK_KBPS_FLOOR", 4.0)
    REMOTE_CONCEAL_HIGH: float = _env("REMOTE_CONCEAL_HIGH", 0.05)
    REMOTE_CONCEAL_LOW: float = _env("REMOTE_CONCEAL_LOW", 0.01)
    REMOTE_CONCEAL_RECOVER_S: float = _env("REMOTE_CONCEAL_RECOVER_S", 10.0)

    # The budget rows (remote-state-transport design §3.2, build L8):
    # `REMOTE_BULK_KBPS_RELAY` above is R1's number — both audio legs live,
    # the only row that was ever measured, and the ceiling `PeerSender`
    # forces the bucket down to the instant outbound speech starts. These
    # two are the ceilings the other rows may only EARN their way up to
    # (§3.4's loss loop, never a jump): R2/R3/R4 (one audio leg live, or
    # none) share 36 KB/s; R5 (both muted — nothing outbound, nothing
    # inbound) gets 44, the policer minus the mic leg's packets minus a
    # reserve for control, RTCP and `vori-ctl`.
    REMOTE_ROW_QUIET_KBPS: float = _env("REMOTE_ROW_QUIET_KBPS", 36.0)
    REMOTE_ROW_SILENT_KBPS: float = _env("REMOTE_ROW_SILENT_KBPS", 44.0)

    # How long the Mac waits for a replacement data channel on a peer whose
    # ICE is still up before it treats the close as a drop (state-sync T11).
    # A channel can die while the connection carrying it is perfectly
    # healthy — DCEP opens a new one with no SDP renegotiation — and
    # rebuilding ICE for that costs the TURN allocation, both audio tracks
    # and ~37 s of recovery for something that takes one round trip.
    REMOTE_CHANNEL_REOPEN_S: float = _env("REMOTE_CHANNEL_REOPEN_S", 10.0)

    # How long `PeerSender.inflight` may sit without shrinking, while bulk
    # is actually queued, before the Mac treats the bulk stream itself as
    # wedged (state-sync T13, optional, design §5.5). 0 disables the
    # detector. Deliberately the same order of magnitude as
    # REMOTE_CHANNEL_REOPEN_S above but a separate knob: that one paces
    # how long the Mac waits for a replacement AFTER a close, this one
    # paces how long it waits before DECIDING to close.
    REMOTE_BULK_STUCK_S: float = _env("REMOTE_BULK_STUCK_S", 10.0)

    # The SCTP wedge detector (remote chat freeze). The phone's
    # chat rides the data channel; when the association stops getting acks
    # aiortc's cwnd collapses to one MTU and the same chunks sit in flight
    # while RTP audio carries on. Both logged stalls (10 s and 26 s) ended in
    # a peer drop. aiortc's first RTO is 3 s and doubles, so 6 s unchanged is
    # at least two missed retransmissions and still inside the shorter stall.
    # 0 disables. ESCALATE is how long after the reopen attempt a still-wedged
    # association is declared dropped instead (a close cannot get through a
    # wedge — it rides the same association).
    REMOTE_SCTP_WEDGE_S: float = _env("REMOTE_SCTP_WEDGE_S", 6.0)
    REMOTE_SCTP_WEDGE_ESCALATE_S: float = _env("REMOTE_SCTP_WEDGE_ESCALATE_S", 3.0)
    REMOTE_SCTP_MTU: int = _env("REMOTE_SCTP_MTU", 1200)
    # `level` is a meter; the phone does not need 12 Hz of it.
    REMOTE_LEVEL_S: float = _env("REMOTE_LEVEL_S", 0.25)

    # How fresh a message on `vori-ctl` must be to count as "the phone is
    # still there" for the check above. Looser than REMOTE_BULK_STUCK_S:
    # the phone pings every 5 s on the remote path (T10), so this must
    # tolerate a miss or two without reading a live peer as gone — that
    # misreading is the exact bug T11 fixed, one layer up.
    REMOTE_BULK_STUCK_CTL_ALIVE_S: float = _env("REMOTE_BULK_STUCK_CTL_ALIVE_S", 15.0)

    # ---- the view/tier mechanism (remote-state-transport design §5.3, L4) --
    # A tier-3 (off-screen) slice mark is resolved — the relay's cursor
    # moved, an answer computed — at most this often. Tiers 1-2 (the
    # screen-independent "live" slices and whatever the declared `view`
    # is showing) are never gated by this: it only throttles the 70% of
    # bytes nobody is looking at.
    REMOTE_TIER3_INTERVAL_S: float = _env("REMOTE_TIER3_INTERVAL_S", 5.0)

    # However busy tiers 1-2 stay, a tier-3 mark that has been waiting
    # this long is sent anyway — the starvation guard that keeps a phone
    # that switches to a long-idle surface inside the ring (a diff) rather
    # than falling off it (`RING_MAX_AGE_S`) and costing a full slice.
    REMOTE_TIER3_STARVE_S: float = _env("REMOTE_TIER3_STARVE_S", 20.0)

    # ---- L9 (remote-state-transport design §4, §7, build L9) ---------------
    # `stream:tail` is a window, not an archive: each label keeps at most
    # this many queued lines. Older ones are dropped from the QUEUE, not
    # from the terminal — the `agents` patch still carries the record, so
    # nothing is lost, only re-paced onto the slower path.
    REMOTE_TAIL_CAP: int = _env("REMOTE_TAIL_CAP", 40)

    # On-demand remote: a
    # phone behind a PeerSender whose `have` claimed proto 4 is sent only
    # the slices and tails its `want` frames name, plus the always-on set.
    # The kill switch: False until a real-phone check (T17) — every client
    # then keeps today's push-everything path and no `scoped` feature is
    # advertised.
    # How many agent tails one scoped client may subscribe to at once: the
    # focus pane and its two running neighbours (design §2.4). More in one
    # `want` are trimmed, focus entries first, and logged as `want_trimmed`.
    REMOTE_TAIL_SUBS_MAX: int = _env("REMOTE_TAIL_SUBS_MAX", 3)
    REMOTE_SCOPED_PUSH: bool = _env("REMOTE_SCOPED_PUSH", False)

    # `stream:level`/`stream:pairing` are 12 Hz nominal and meant for
    # `vori-ctl`'s lossy, unbudgeted channel. When the phone never opened
    # one, the fallback is ordinary bulk — and 12 Hz of "latest wins" marks
    # would still cost twelve resolves a second on the one channel that
    # also carries `conversation`. Throttled to this interval instead.
    REMOTE_STREAM_FALLBACK_S: float = _env("REMOTE_STREAM_FALLBACK_S", 0.25)

    # ---- plumbing ----------------------------------------------------------
    # Under home(), like everything else this file resolves — not a repo
    # path. A worktree booted with a scratch VORI_HOME (a worker, a test)
    # must never write session transcripts into the real store just because
    # it happens to run from inside a checkout of this repo.
    TRANSCRIPT_DIR: str = _env(
        "TRANSCRIPT_DIR", str(_paths.recordings())
    )
    SAVE_AUDIO: bool = _env("SAVE_AUDIO", False)

    # ---- the platform-independence audio corpus (corpus_retain.py) ---------
    # ADR 0004 deferred exactly this: "a --record debug flag is deferred,
    # opt-in, post-v1." The speech benchmark needs twenty real-conversation
    # clips — including at least three with
    # the far end playing, which cannot be staged by reading a script aloud —
    # and read-aloud prosody is not conversation prosody, so the fixture
    # corpus this project is judged against for its whole life has to come
    # from real sessions. Off by default: this is a deliberate, sat-down
    # decision to harvest a session's own voice, not a background default.
    CORPUS_RETAIN: bool = _env("CORPUS_RETAIN", False)
    # Dated subdirectories under here, one wav per captured segment plus one
    # shared `capture-log.jsonl` row per segment carrying its transcript,
    # endpoint timestamp, far-end-playing flag and drop verdict. `~/.vori`,
    # never a vendor or cache directory — this is retained project data, not
    # something a tool's own housekeeping is free to sweep.
    CORPUS_RETAIN_DIR: str = _env(
        "CORPUS_RETAIN_DIR", str(_paths.home() / "corpus-capture"))
    # The ceiling this cannot grow past if left on for a week. Oldest wav
    # pruned first once the directory's total exceeds it; the jsonl index
    # itself is never pruned (one row is a few hundred bytes — the audio is
    # what threatens the disk).
    CORPUS_RETAIN_MAX_MB: int = _env("CORPUS_RETAIN_MAX_MB", 2000)
    # The ceiling on ONE clip, which is a different question from the
    # directory ceiling above. The retain buffer the ears keep for this
    # feature is the only copy of a whole utterance in the process, and
    # `MAX_UTTERANCE_MS` lets an utterance run to 300 s — 300 s × 16 kHz ×
    # 4 bytes is ~19 MB of float32 held in RAM for one sentence, which a
    # stuck microphone would reach without anybody saying anything.
    # 120 s is ~7.7 MB and is far past any conversational turn; nothing T0.2
    # wants is longer. A clip that actually hits this is written SHORT and
    # its jsonl row carries `capped: true` — the one thing that must never
    # happen here again is a clip that is quietly shorter than its own
    # transcript.
    CORPUS_RETAIN_MAX_MS: int = _env("CORPUS_RETAIN_MAX_MS", 120_000)

    # ---- the continuous session recorder (session_tap.py) ------------------
    # CORPUS_RETAIN's per-utterance clips
    # are stubs, because incremental ASR deletes each transcribed chunk out of
    # the buffer the writer is handed. This does not fix that path — it goes
    # around it, tapping `Ears._feed` (the one point every frame reaches,
    # above the mute gate, the VAD and all the chunking logic) and writing the
    # raw stream to one wav for the whole session. Off by default, same
    # discipline as `CORPUS_RETAIN` and `SAVE_AUDIO`: recording a room
    # continuously is never a silent default.
    SESSION_TAP: bool = _env("SESSION_TAP", False)
    # A separate directory from `CORPUS_RETAIN_DIR` — this is a different kind
    # of capture (the raw stream, not curated per-utterance clips) and must
    # not be pruned or curated as if it were the other. Dated subdirectories
    # under here, same as corpus-capture; a shared `session-log.jsonl` index
    # at the root, one row per closed recording.
    SESSION_TAP_DIR: str = _env(
        "SESSION_TAP_DIR", str(_paths.home() / "session-tap"))
    # The ceiling one session's own recording cannot grow past. Reaching it
    # stops that recording rather than rolling to a second file — "one wav
    # per session" stays true, and the stop is logged loudly (both in
    # session-log.jsonl and on screen) rather than silently producing a short
    # file, which is exactly the failure this module exists to route around.
    SESSION_TAP_MAX_MB: int = _env("SESSION_TAP_MAX_MB", 2000)

    # `CFG.MUTE` used to live here, and it is gone (modeone).
    #
    # It began as a MICROPHONE gate, became a mirror of `mode`, and ended up
    # answering two different questions at once — "is the speaker off?" for
    # the absence detector and the nudge, "is the mic named-only?" for the
    # barge gate and the hold loop. A global that answers two questions is a
    # global that will eventually answer one of them wrong, and every read
    # of it had to be re-derived by hand from whichever door moved last.
    #
    # Both questions now have an owner and neither has a flag:
    #   speaker off  ->  `session.mode == ui.TEXT`, itself `Mouth.muted`
    #   named-only   ->  `session._mic_dictating()`, itself `mic_muted_by`
    #
    # What survives is the boot default below, which is a request made once
    # on the command line and never written again: `--mute` and `--text` are
    # the same request now, "start with the speaker off".
    START_MUTED: bool = _env("MUTE", False)
    # LANDING (home brief): the session does NOT auto-start. It
    # boots named-only — the mic closed until one of three doors opens it:
    # the Start button, a typed message, or the wake word — and the browser
    # paints the written greeting from disk meanwhile. Off = today's boot.
    LANDING: bool = _env("LANDING", True)
    # -- the state layer --------------------------
    # STATE_STORE gates the queryable state model: slice writers publish,
    # the snapshotter persists, restore validates. Flag-off is byte-for-byte
    # the pre-state program — the writers check this before touching the
    # bus. Default off until one live session validates flag-on (the
    # state/21 flip is deliberate, not automatic).
    STATE_STORE: bool = _env("STATE_STORE", True)
    # Incognito (state/16, ruling R8): the session writes nothing about the
    # conversation. Gated when true: the transcript and WAVs, the session
    # note, the drop/turn/context logs, new TTS-cache entries, and the
    # rhythm/owner learning writes. NOT gated: state snapshots (they carry
    # shape, never words — snapshot.py strips conversation content), the
    # task registry (agents must still function), and the permission audit
    # log (asks answered incognito remain auditable). One writer: the
    # session's /incognito command, mirrored like MUTE.
    INCOGNITO: bool = _env("INCOGNITO", False)
    # -- memory ----------------------------------
    # Each session writes one line about itself when it ends, so the
    # dreamer reads session history instead of reverse-engineering turns
    # (vori/session_summary.py). The line is always written; this gates
    # only whether a model is asked to make it a sentence — off falls back
    # to the mechanical line, which costs nothing.
    SESSION_SUMMARY: bool = _env("SESSION_SUMMARY", True)
    # How long quitting may wait for that one call. Bounded on purpose:
    # the call sits on the shutdown path, and an exit that hangs on a
    # summary is a worse trade than a session with a mechanical line.
    SESSION_SUMMARY_TIMEOUT_S: int = _env("SESSION_SUMMARY_TIMEOUT_S", 12)
    # The dreamer runs on a trigger rather than only when asked
    # (vori/memory/dreamer/triggers.py). Off leaves both seeded triggers
    # on disk and answers every fire with `skipped` — the switch a user
    # gets is the trigger itself, which is deletable; this is the one for
    # a test or a session that wants no passes at all.
    DREAMER_TRIGGERS: bool = _env("DREAMER_TRIGGERS", True)
    # How quiet the conversation has to have been before a pass starts.
    # Fifteen minutes is "the user has stopped", not "they are thinking" — short
    # enough that an evening of work gets a pass, long enough that a gap
    # while reading a diff does not.
    DREAMER_IDLE_S: int = _env("DREAMER_IDLE_S", 900)
    # The idle owned-work nudge fires once per quiet stretch. If the model
    # got it and did nothing, that one line was the whole safety net
    # . So while nothing moves, no lane
    # finishes and no turn opens, it is said again after this long, at most
    # OWNED_RENUDGE_MAX more times; any real turn starts the count over.
    OWNED_RENUDGE_S: int = _env("OWNED_RENUDGE_S", 1200)
    OWNED_RENUDGE_MAX: int = _env("OWNED_RENUDGE_MAX", 3)
    # How often the idle trigger ASKS. Idleness is not a source kind the
    # engine can watch, so this is an ordinary schedule whose callback
    # answers `skipped` while the session is in use.
    DREAMER_IDLE_CHECK_S: int = _env("DREAMER_IDLE_CHECK_S", 300)
    # Floor between two passes. A pass that commits moves the vault head,
    # which the next check reads as "something new" — correct, and
    # exactly how a quiet evening could turn into a treadmill of model
    # calls without this.
    DREAMER_MIN_GAP_S: int = _env("DREAMER_MIN_GAP_S", 3600)
    # -- attribution on use -----------------
    # When a retrieved note may be credited out loud — "going off what you
    # told me about the type scale". At most the top hit of a turn is ever
    # eligible, and these two decide whether even that one is; the design's
    # own unresolved risk is that constant attribution is worse than
    # silence, so both default high and silence is the failure mode.
    #
    # Measured over the live 64-note vault, all 21 scopes, with the real
    # MiniLM encoder: `scripts/measure_memory_attribution.py`, 25 probe
    # turns in three groups — a note exists and the turn is about it, a
    # plausible technical turn with no matching note, ordinary chatter.
    #
    # The measurement settled one thing: **neither condition works alone**,
    # and they fail in opposite directions.
    #
    #   score (the FLOOR's axis) separates a turn that has an answer in
    #   the vault from one that does not, and does it cleanly —
    #     matched      0.622 … 1.040
    #     no matching note   0.181 … 0.355
    #     chatter            0.127 … 0.390
    #   …but says nothing about whether the winner beat the field.
    #
    #   margin (the MARGIN's axis) separates "it won" from "it sorted
    #   first", and overlaps badly at the bottom —
    #     matched      0.115 … 1.940
    #     no matching note   0.067 … 0.231
    #     chatter            0.031 … 0.300
    #   …so a margin-only rule credits a WRONG note on a turn whose real
    #   answer is simply not in the vault, because when every candidate is
    #   noise one of them still wins by a wide margin. That is the worst
    #   outcome available here — worse than crediting a weak note, and far
    #   worse than silence.
    #
    # Hence the floor at 0.45: below every no-matching-note top (0.355) and
    # every chatter top (0.390), above no genuinely-matched top.
    #
    # FLOOR reads `score`, not raw cosine, deliberately — recency and
    # confirmation count are part of why a note won, so they belong in the
    # test of whether it won enough.
    MEMORY_ATTRIBUTION_FLOOR: float = _env("MEMORY_ATTRIBUTION_FLOOR", 0.45)
    # How far ahead of SECOND place the top hit has to be, as a fraction of
    # second place — scale-free on purpose, so it keeps meaning the same
    # thing as the corpus grows. A bigger corpus crowds second place
    # upward, which makes attribution rarer: the safe direction.
    #
    # 0.35 clears the highest chatter margin measured (0.300) with room, and
    # costs two of ten matched turns. Both
    # losses are correct: each was a turn where the runner-up was also
    # genuinely about it and the winner led by 0.12–0.20, which is the
    # design's "it was just nearest", not "it shaped the answer".
    #
    # The joint rule fires on 8/10 matched turns, 0/5 no-matching-note,
    # 0/10 chatter. Raise toward 0.5 if attribution ever starts to grate;
    # 0.25 and below re-admits chatter and is the noisy direction.
    MEMORY_ATTRIBUTION_MARGIN: float = _env("MEMORY_ATTRIBUTION_MARGIN", 0.35)
    # Tone preset (state/33, ruling R5): warm | professional | eager. Rides
    # the per-turn marker — the cache-safe channel — never the cached
    # system prefix. Persisted beside the voice in ~/.vori/voice.json;
    # env/flag wins over the file at startup, same rule as the voice.
    TONE: str = _env("TONE", "warm")
    # STATE_SERVER additionally opens the localhost WebSocket for the
    # browser client. Independent of STATE_STORE's default so the store can
    # run with no socket open; implies nothing remotely — the phone path
    # has its own flag on the remote side.
    STATE_SERVER: bool = _env("STATE_SERVER", True)
    STATE_PORT: int = _env("STATE_PORT", 8765)
    # The Origin/Host allowlist (design.md §8, T1) refuses any browser page
    # that isn't the app's own webview or a same-machine tab by default.
    # Vite's dev server (vori-web/vite.config.ts, port 5173) is a legitimate
    # extra origin only in dev, so it's gated on this flag rather than
    # allowed always — a stray production build must not widen the
    # allowlist just because someone forgot to unset an env var. The
    # default is "running from a source checkout" (a .git beside the
    # package): the 5173 dev server is how UI work is verified here, and a
    # packaged build never ships a .git, so it stays closed there.
    STATE_ALLOW_DEV_ORIGIN: bool = _env(
        "STATE_ALLOW_DEV_ORIGIN",
        os.path.exists(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), ".git")))
    # REMOTE_STATE_CLIENT decides which dialect a MacPeer speaks to a paired
    # phone (remote-web-ui R1): on (the default, state/39's flip, taken), the
    # state protocol vori-web speaks over the localhost socket — have/hello,
    # patch, act, query, the binary shell frames — rides the peer connection
    # and the phone runs the real app; off, the older frame protocol the
    # terminal client in the vori-server repo speaks. Chosen once per
    # connection, never switched mid-session. Does nothing useful without
    # STATE_SERVER: the state server is what the peer's messages are handed to.
    # Flipped on by default after a live pairing attempt timed
    # out at 120s: vori-web only ever sends `have`, never `hello`, so a Mac
    # defaulting to the frame dialect never saw on_connected fire and the
    # phone sat connected-but-unclaimed until the timeout killed it. This
    # was not a coin flip between two live dialects — vori-web is the only
    # phone client that reaches production (vori-server's own deploy script,
    # `scripts/stage.sh`, now stages vori-web's build as the served client,
    # commit 7df21f6), and the old frame-protocol terminal client can no
    # longer even complete pairing against the current server (it sends no
    # device key and the device-bound rejoin schema 400s it) — so there is
    # no live frame-dialect phone left to default against. The frame
    # dialect itself is untouched and still selectable (REMOTE_STATE_CLIENT
    # off); the drivers and tests that exercise it now say so explicitly
    # rather than relying on this default.
    REMOTE_STATE_CLIENT: bool = _env("REMOTE_STATE_CLIENT", True)
    # VAULT boots the vault-backed memory system (vori/storage, vori/memory —
    # the design of record) and the Work section on top of it. Off means
    # no vault is opened and the work verbs answer "off". The vault is
    # vori's own git store under VORI_HOME, never the personal notes vault.
    VAULT: bool = _env("VAULT", True)
    # where `work` matches artifact remotes to local clones: the workdir,
    # its siblings, and these roots — one level deep, no network
    WORK_SCAN_ROOTS: str = _env("WORK_SCAN_ROOTS", "~/code")
    # Extensions triggers (design §3.4.1, TR-8): an `agent` condition spawns
    # a real model turn on every check, unlike `script`/`integration`, which
    # are free. Below this interval the cost warning fires — mechanically,
    # never a judgement call. 900s covers the design's own worked example
    # ("check my on-call every five minutes") as a case that should warn.
    TRIGGER_AGENT_WARN_S: int = _env("TRIGGER_AGENT_WARN_S", 900)
    # Artifact verification (vori/verify.py): is this thing real, and can
    # we reach it. Hard bound on every check — a probe that hangs must
    # never hold a verb, a UI push or a dreamer pass. Verification runs on
    # add, on edit, on an explicit retry, and on a dreamer pass; never on
    # a page load and never on a poll, because firing network requests at
    # the user's own repos every time a page opens is its own kind of rude.
    VERIFY: bool = _env("VERIFY", True)
    VERIFY_TIMEOUT_S: int = _env("VERIFY_TIMEOUT_S", 8)
    # How many checks run at once during a re-verify sweep. Small: this is
    # background housekeeping behind a conversation, not a crawler.
    VERIFY_CONCURRENCY: int = _env("VERIFY_CONCURRENCY", 4)
    # Consecutive dreamer runs an artifact must come back MISSING before it
    # reaches the attention panel. One blip must not become a notification:
    # after three false alarms the user stops reading the panel, and then the
    # real one is invisible too.
    VERIFY_STRIKES: int = _env("VERIFY_STRIKES", 2)
    # Where slice snapshots live: one JSON per slice, overwritten in place.
    STATE_DIR: str = _env("STATE_DIR", str(_paths.home() / "state"))
    # How long since the user's last turn a reopened conversation still counts as
    # "the same one" (six
    # hours, measured from last_user_turn_at, not from when vori was last
    # running). Past this, boot starts fresh instead of resuming.
    RESUME_WINDOW_S: int = _env("RESUME_WINDOW_S", 21600)
    # The name that ends named-only. Matched fuzzily and accept-biased (see
    # wake.py) because a false accept costs an "I'm here" and a false reject
    # costs you calling a machine's name at it twice.
    WAKE_WORD: str = _env("WAKE_WORD", _brand.WAKE_WORD)
    # Who to call you — the greeting and the label your own turns get in the
    # transcript. owner.py already answers "is this the owner's voice", but
    # that's a voiceprint centroid; it has no name to offer, so this is a
    # separate, textual notion of identity rather than a second attempt at
    # the same one. Only VORI_USER sets it; `$USER` is the macOS short name
    # and not a name anyone gave us, so it is not a fallback. Empty means
    # unset, and the profile's `call_me`/`name` is read instead (ui.py's
    # `_greeting_name`); failing that, every caller says "you".
    OWNER_NAME: str = _env("USER", "")
    # Auto-detected absence: when nudges have
    # gone unanswered to the point the outbound pacing stands down AND there
    # was speech in the room during that window, drop into named-only
    # silently. The condition needs the room to have been audible — a silent
    # room means you stepped away, and an open mic pointed at an empty room
    # mishears nobody.
    # OFF by default: a session that mutes itself leaves a
    # driver or a cook talking into a dead mic with no way to know. The
    # detector is kept, but Ginu never mutes without a manual action or an
    # explicit spoken request; see ABSENCE_ASK for what it does instead.
    ABSENCE: bool = _env("ABSENCE", False)
    # When the absence evidence says the user may have stepped away and ABSENCE
    # (the silent park) is off, ASK aloud once — "do you want me to go on
    # mute?" — and keep listening. A "yes" inside ABSENCE_ASK_WINDOW_S
    # mutes; anything else carries on as normal.
    # OFF by default, so Ginu does not say it unprompted. Set
    # VORI_ABSENCE_ASK=1 to bring
    # it back. The spoken "mute" commands in wake.py are unaffected.
    ABSENCE_ASK: bool = _env("ABSENCE_ASK", False)
    ABSENCE_ASK_WINDOW_S: float = _env("ABSENCE_ASK_WINDOW_S", 60.0)
    # The park above is a bet that the user left, and a bet that can never be
    # caught wrong isn't one: parking used to make the session deaf to the
    # one thing that would prove it wrong — the user talking (named-only drops
    # and ~31 of ~38 rows of genuinely lost addressed speech). This many seconds after
    # a park, real speech — not our own echo, not a stranger, and not
    # vetoed by ADDRESSING when it can judge — un-parks the session without
    # the wake word. Extended, not just spent, by every qualifying
    # utterance while it holds, so a conversation right after the park
    # doesn't get caught by the window closing mid-sentence.
    ABSENCE_GRACE_SECONDS: float = _env("ABSENCE_GRACE_SECONDS", 30.0)
    # How long a run of voiced sound has to last while the SYSTEM has the user
    # muted before the phone plays its one nudge ("I can't
    # hear you"). Three to five seconds — long enough that a cough
    # or a word to someone else does not count, short enough to catch them
    # before a whole paragraph goes nowhere. A run tolerates pauses up to
    # MUTED_SPEECH_GAP_S, the space between words, not between sentences.
    MUTED_SPEECH_NUDGE_S: float = _env("MUTED_SPEECH_NUDGE_S", 4.0)
    MUTED_SPEECH_GAP_S: float = _env("MUTED_SPEECH_GAP_S", 1.2)
    # A near-sounding wake ("hey buddy" for "hey vori") unmutes provisionally.
    # If nothing addressed to us follows within this many seconds, we go back
    # to mute without a word. See wake.match_ex / VoiceSession._soft_wake_begin.
    SOFT_WAKE_SECONDS: float = _env("SOFT_WAKE_SECONDS", 8.0)
    # How many lines of a diff hunk print inline before the rest is summarised.
    # File activity lives in the conversation now, so this is the whole defence
    # against a large edit burying the talking
    DIFF_LINES: int = _env("DIFF_LINES", 12)
    DEBUG: bool = _env("DEBUG", False)
    # Whether instrumentation is allowed into the conversation: how long the
    # clip was, what the transcription took, the per-turn stopwatch, why a
    # reply resumed. All true, all useful while tuning, and all wrong sitting
    # between two things somebody said out loud — the screen is a
    # conversation, and it should read as the user's turn, vori's turn, their turn.
    #
    # A separate axis from VERBOSITY rather than another level of it, because
    # the two ask different questions. The level asks how deep the reporting
    # goes; this asks whether measurements belong on a page of dialogue at
    # all. Someone tuning thresholds at `debug` wants the traces AND the
    # numbers; someone talking at `normal` wants neither, and folding them
    # together would have made "quieter" and "shallower" the same word.
    # Off costs nothing forensically: every diagnostic call site also writes
    # its own row to the transcript through `session._log`, which is where
    # the evidence has always actually lived.
    DIAGNOSTICS: bool = _env("DIAGNOSTICS", False)
    # How much reaches the screen. `quiet` is turns, tools, interruptions and
    # errors — what you want while actually using it. `normal` adds the
    # listening/thinking transitions and timings. `debug` adds the per-decision
    # barge-in and voice-id traces.
    #
    # Those traces are not noise for its own sake: they are the evidence
    # docs/lessons.md is written from, and every threshold in this file was
    # moved because of one. So the level governs the *screen* only — the
    # transcript keeps everything regardless, and a quiet screen costs nothing
    # forensically. That is the whole reason it was ever printed.
    VERBOSITY: str = _env("VERBOSITY", "debug" if _env("DEBUG", False) else "normal")

    def frames_for_ms(self, ms: int) -> int:
        return max(1, round(ms * self.SAMPLE_RATE / 1000 / self.VAD_FRAME))


class RemoteSecretError(Exception):
    """The bearer secret at REMOTE_SECRET_PATH is missing or unsafe to use."""


def load_remote_secret(path: str | None = None) -> str:
    """Read the Mac->server bearer secret (vori-server ADR 0006).

    Refuses a file readable or writable outside its owner rather than trust
    it — a secret that hands out remote control of the mic must never be
    legible to another account on this machine, same posture as the
    transcript roots in session.start(). Both failure modes (missing file,
    bad perms) come back as this one clear-line exception, never a bare
    traceback, so remote/5's client can turn it into a typed failure instead
    of letting it escape to a caller thread.
    """
    target = os.path.expanduser(path or CFG.REMOTE_SECRET_PATH)
    try:
        st = os.stat(target)
    except FileNotFoundError:
        raise RemoteSecretError(
            f"no remote secret at {target} — copy the one the server's "
            f"provisioning script generated (ADR 0006)"
        ) from None
    # Windows has no POSIX mode bits: os.stat reports 0o666 (0o444 if
    # read-only) for every file, so this check could only ever refuse. Access
    # there is governed by ACLs, and the secret sits under the user's profile,
    # which is ACL-restricted to the user by default — so the check is skipped
    # rather than guessed at.
    if (not sys.platform.startswith("win")
            and st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
        raise RemoteSecretError(
            f"{target} is readable outside its owner — chmod 600 it before "
            f"{_brand.NAME} will use it"
        )
    with open(target, encoding="utf-8") as fh:
        return fh.read().strip()


def resolve_device(spec: str, want_input: bool, *, fallback: bool = False):
    """Turn an index or a name fragment into a device index. '' = system default.

    A *name* that matches nothing raises SystemExit — the startup contract: a
    config naming a device that isn't connected is an error to report, not a
    device to silently substitute. `fallback=True` changes that to the
    mid-session contract: a device that was there at bind time and has since
    left falls back to the system default (`None`) and SAYS SO, instead of
    killing the session (SystemExit out of a daemon thread) or silently
    binding to a stale number.

    An index spec is always taken literally — the caller asked for a number,
    so it gets one. That literal binding is exactly what `devices.py`'s
    `stable_identity` / `resolve_by_identity` exist to remove: on the default
    and name paths the index is resolved fresh at every open, not held, so a
    rebuilt device table cannot leave a stale one behind.

    The `sounddevice` lookup itself lives in
    `platform/legacy_audio_index.py`, not here — this still returns a raw
    PortAudio index rather than a `DeviceId` (ADR 0035), carried for
    `coupling.py`'s sake until T2.8 re-points it (platform-independence
    project, T2.7).
    """
    from .platform import legacy_audio_index
    return legacy_audio_index.resolve_index(spec, want_input, fallback=fallback)


def device_name(spec: str, want_input: bool) -> str:
    """What we will actually open, resolved the same way the streams resolve it."""
    from .platform import legacy_audio_index
    return legacy_audio_index.device_display_name(spec, want_input)


def output_owned_input() -> str | None:
    """The microphone belonging to the speaker we're playing through, if it has one.

    Matched on name, which is reliable here in a way it isn't for guessing what
    *kind* of device something is. CoreAudio presents a headset as two entries
    sharing one name — 'AirPods Pro' for input and 'AirPods Pro' for output —
    because they are one piece of hardware. So this isn't inferring earphones
    from a string; it is asking whether the thing already playing our audio also
    happens to be able to hear, which is a question the name answers exactly.

    Returns None when the output has no input side, which is the ordinary case
    for built-in speakers, an HDMI display, or a dock — and correctly leaves the
    configured microphone alone.
    """
    from .platform import legacy_audio_index
    return legacy_audio_index.owned_input_name(CFG.OUTPUT_DEVICE)


CFG = Config()
