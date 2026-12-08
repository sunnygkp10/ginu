"""Did that PAUSE sound finished? Asked of the waveform, not the words.

`endpoint.py` decides turn-end from the transcript, and its own docstring names
the case it cannot catch: a stretched final syllable, a level pitch held into
the silence — "still talking" written entirely in prosody, invisible to any
word list because the sentence genuinely is complete. This module is the model
that hears it: Smart Turn v3 (pipecat-ai, BSD-2), a Whisper-Tiny encoder with a
classification head, 8 MB of int8 ONNX, reading up to the last 8 seconds of
the utterance and returning one probability — "has this speaker finished?"
Measured on this machine (M-series, CPU): ~10 ms warm per
inference, ~12 ms cold. Cheap enough to ask on the listen thread.

Where it sits, and where it deliberately does not:

- **It is asked once per pause candidate** — at the moment the existing gate
  (adaptive floor + live text endpoint) would commit the turn. Never
  continuously: one inference per pause, fired by the silence crossing the
  floor, exactly the doorbell-then-judgement split the design doc asks for.
- **It can only VETO, never extend its own authority.** A "finished" verdict
  commits what was about to commit anyway. An "unfinished" verdict holds the
  turn open — bounded by the hard wall and the veto cap below, so a model
  stuck on "incomplete" can never hang the session. The text endpoint's
  dangling-hold is untouched: when the words themselves read unfinished the
  turn was never a candidate, and no prosody model is consulted about it.
- **It never sees non-speech.** The caller only asks once the utterance has
  cleared the minimum-voiced floor. That guard is load-bearing: fed silence,
  this model returns p≈0.99 "finished" — garbage in, confident garbage out —
  so a cough must never reach it (measured, same bench).

The model itself is no longer here. Since T1.3 (platform-independence design
§1.1, §2.4) the ONNX session is a backend —
`vori/inference/backends/turn_smartturn_onnx.py` — and the telemetry kill
that used to sit in `load()` moved with it, into `backends/_ort.py`, which
is the one door every ONNX backend now passes through (NFR-8). This module
keeps its name, its lock, its callers and everything that is not the
runtime: the feature pipeline below, the veto, the hard wall, the veto cap
and the log.

The feature pipeline reimplements transformers' WhisperFeatureExtractor
(zero-mean/unit-variance normalise, Whisper log-mel, 8 s window) in plain
numpy against the 80-bin mel filterbank vendored at `mel_filters_80.npz`
next to this file (MIT, copied from whisper's assets — byte-identical to
mlx_whisper's own copy) — verified to 7e-7 against the reference in
`scripts/test_turn_features.py`. Loading it is a local `np.load`, so this
module imports neither transformers nor mlx-whisper.
Every ask is logged — probability, threshold, outcome, latency — to
TURN_LOG_PATH as JSONL. That log is not decoration: it is the instrument the
eagerness threshold gets tuned with, and later the input to the bounded
adaptation loop. When the gate cuts the user off wrongly, the score it gave is how
the threshold moves from data instead of guesswork.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import TYPE_CHECKING

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

import numpy as np

from . import clock, ui
from .config import CFG
from .inference import roles, select

if TYPE_CHECKING:
    from .inference.budget import Cadence

_SR = 16_000
_N_SAMPLES = 8 * _SR          # the model's window: last 8 s of the utterance
_N_FFT, _HOP = 400, 160       # whisper's stft geometry
_N_MELS = 80

_MEL_FILTERS_PATH = os.path.join(os.path.dirname(__file__), "mel_filters_80.npz")


def _load_mel_filters(path: str = _MEL_FILTERS_PATH) -> np.ndarray:
    """Whisper's 80-bin log-mel filterbank, vendored in-package (MIT).

    Stored float64, not float32: the filterbank matmul in `_features` runs
    at this dtype (see there for why), so storing it pre-rounded to float32
    would throw away precision the multiply is actually able to use.

    Raises loudly and names the path: a missing vendored asset is a
    packaging bug, and the fallback this module used to have for that
    case was a network download — removed, so there is nothing left to
    fall back to but a clear error.
    """
    try:
        with np.load(path) as data:
            filters = np.array(data["mel_80"], dtype=np.float64)
    except FileNotFoundError:
        raise FileNotFoundError(
            f"vendored mel filterbank not found: {path} — "
            "mel_filters_80.npz must ship inside the Ginu package") from None
    if filters.shape[0] != _N_MELS:
        raise ValueError(
            f"vendored mel filterbank at {path} has {filters.shape[0]} "
            f"bins, not {_N_MELS} — wrong file packaged")
    return filters


class TurnModel:
    """One session-lifetime instance, owned by `Ears`. Thread-safe by lock,
    though in practice only the listen thread ever asks."""

    def __init__(self) -> None:
        self._backend = None
        self._filters: np.ndarray | None = None
        self._window: np.ndarray | None = None
        self._lock = threading.Lock()
        self._failed = False
        self._log_lock = threading.Lock()
        # T1.6, §2.9: the ASR cadence `Ears.load()` measured this session
        # into, set once via `set_cadence()` and read by nothing here but
        # `log()` — this class does not adapt on it, only reports it, so the
        # tuning data can be split by machine class later.
        self._cadence: "Cadence | None" = None

    def set_cadence(self, cadence: "Cadence") -> None:
        """Record the session's `budget.Cadence`, so every row `log()`
        writes from here on carries `"asr_budget"` (§2.9). Set once, from
        `Ears.load()`, after `budget.warm()` has measured the STT pass."""
        self._cadence = cadence

    @property
    def available(self) -> bool:
        """Whether the gate can be asked at all — read by `Ears` before
        every ask. It still means "the model opened", not "a backend was
        selected": `load()` only keeps the backend if its warm pass came
        back, so a selected-but-unloadable model leaves this False and the
        gate stands down exactly as it did before the seam existed."""
        return self._backend is not None

    # -- lifecycle -----------------------------------------------------------

    def load(self) -> None:
        """Choose the gate's backend and open it. Failure disables the gate,
        never the ears.

        The mel filterbank is vendored in-package and loaded straight off
        disk (`_load_mel_filters`) — no mlx-whisper import, no network. The
        ONNX weights are `weights.py`'s job to have already prefetched into
        the Hugging Face cache; the backend only resolves that cache entry
        (`local_files_only=True`) and never re-fetches it itself, so a cold
        cache is a load failure here, not a second, quieter download. Every
        failure path lands on `_failed`, and the caller's behaviour with the
        gate off is exactly the pre-Smart-Turn pipeline, so nothing here is
        allowed to cost a session.

        An absent backend is one more of those failures and not a special
        case: `VORI_BACKENDS=turn=none`, no candidate for this target, a
        runtime that is not installed — each arrives as an `Absent` with a
        sentence, which is the sentence the notice prints.

        The warm pass is made directly rather than through `predict`, and
        that is deliberate: `predict` swallows an exception into the
        permissive verdict, which is right on the turn path and wrong here.
        This is the one moment the ONNX session actually opens, so a failure
        to open has to reach `_failed` — otherwise `available` would answer
        True for a model that never loaded and the gate would be asked all
        session for an answer it cannot give.
        """
        if not CFG.SMART_TURN or self._backend is not None or self._failed:
            return
        t0 = clock.now()
        slot = select.use(roles.TURN)
        if roles.is_absent(slot):
            self._failed = True
            ui.event(ui.KIND_NOTICE,
                     f"[turn] smart-turn unavailable: {roles.reason_of(slot)}",
                     ui.DEBUG)
            return
        try:
            self._filters = _load_mel_filters()
            self._window = np.hanning(_N_FFT + 1)[:-1].astype(np.float32)
            # Warm pass, so the first real pause of the session isn't paying
            # for graph optimisation — and so the measured number lands in
            # the log where the spec asked for it: on this machine, not
            # theirs. Timed the way `predict` times it, feature extraction
            # included, so the two numbers stay comparable.
            t1 = clock.now()
            feats = self._features(np.zeros(_SR, dtype=np.float32))
            slot.p_finished(feats[None])
            secs = clock.now() - t1
            self._backend = slot
        except Exception as e:
            self._failed = True
            ui.event(ui.KIND_NOTICE, f"[turn] smart-turn unavailable: {e}", ui.DEBUG)
            return
        ui.event(
            "system",
            f"[turn] smart-turn ready in {clock.now() - t0:.2f}s "
            f"(inference {secs * 1000:.0f}ms)", ui.DEBUG)

    # -- inference -----------------------------------------------------------

    def _features(self, audio: np.ndarray) -> np.ndarray:
        """WhisperFeatureExtractor(chunk_length=8, do_normalize=True), by hand.

        Normalise over the samples actually given, THEN pad — the reference
        does the same, and doing it the other way round scales real speech by
        the padding's silence.
        """
        a = audio.astype(np.float32)
        a = (a - a.mean()) / np.sqrt(a.var() + 1e-7)
        if len(a) < _N_SAMPLES:
            a = np.pad(a, (0, _N_SAMPLES - len(a)))
        else:
            a = a[-_N_SAMPLES:]
        pad = _N_FFT // 2
        x = np.pad(a, (pad, pad), mode="reflect")
        n_frames = 1 + (len(x) - _N_FFT) // _HOP
        frames = np.lib.stride_tricks.as_strided(
            x, (n_frames, _N_FFT), (x.strides[0] * _HOP, x.strides[0]))
        stft = np.fft.rfft(frames * self._window, axis=1)
        # Whisper drops the final stft frame: 800 mel frames for 8 s, exactly.
        mag = (np.abs(stft) ** 2)[:-1]
        # The multiply against the filterbank, and the log after it, run at
        # float64 — mag was float32 up to here, but promoting it right before
        # this matmul (rather than storing it in float32 throughout) is what
        # lets a float64-stored filterbank (`_load_mel_filters`) actually be
        # used at that precision instead of being downcast back to float32
        # the moment it meets `mag`.
        mel = mag.astype(np.float64) @ self._filters.T
        log_spec = np.log10(np.maximum(mel, 1e-10))
        log_spec = np.maximum(log_spec, log_spec.max() - 8.0)
        log_spec = (log_spec + 4.0) / 4.0
        return log_spec.T.astype(np.float32)

    def predict(self, audio: np.ndarray) -> tuple[float, float]:
        """(p_finished, seconds_taken). The caller trims and gates; this only
        answers. Returns (1.0, 0.0) when unavailable — the permissive verdict,
        identical to the gate not existing."""
        if self._backend is None or not len(audio):
            return 1.0, 0.0
        t0 = clock.now()
        try:
            with self._lock:
                feats = self._features(audio)
                p = self._backend.p_finished(feats[None])
            return p, clock.now() - t0
        except Exception as e:
            ui.event(ui.KIND_NOTICE, f"[turn] inference failed: {e}", ui.DEBUG)
            return 1.0, clock.now() - t0

    # -- the tuning log -------------------------------------------------------

    def log(self, outcome: str, **fields) -> None:
        """One JSONL row per decision. Append-only, never fatal.
        `outcome` values worth knowing when reading the file:
          commit      — p cleared eagerness, turn ended at the gate
          veto        — p held the turn open past the gate. Up to two of these
                        can describe ONE pause: `early: true, reask: false` is
                        the ask on the clock the words shortened, and
                        `early: false, reask: true` is the second ask once the
                        silence reached the real floor.
          wall        — continued silence hit the hard ceiling; committed
          cap         — too many vetoes this utterance; gate stood down
          skip        — the model was never asked at all; `reason` names why
                        (currently only `policy`: INTERRUPT/ANSWERING turn off
                        the veto by design). Committed the same as `commit`,
                        just not by this model.
                        Never written for `state: continuing` (floor.py state
                        4): the rest of a sentence we talked over is asked
                        about like any LEADING pause, so it leaves a
                        commit/veto row rather than this one
          hold        — not a gate decision. A reply held for the user's open
                        utterance was released: `why` names the escape (the user
                        stopped, or which wedge test fired), `held_ms` how
                        long, `spoke_over_open` whether the capture was still
                        open when it went
          cutoff      — downstream learned the commit was wrong (they carried
                        on); written by the session, this is the false-positive
                        signal the adaptation loop will feed on
          eagerness   — not a decision. The §2.12.4 learner reporting on
                        itself: every step it took, and every counterfactual
                        replay that declined to take one, with the numbers
                        behind the verdict. Written through this same method
                        so the loop's own history sits in the file its
                        evidence came from

        **The learner reads this method's arguments, not the file.** Every
        row passes through `eagerness.learner().observe` before the guard
        below, which is deliberate on both counts: the seam is the ROW
        rather than the gate, so the live loop and the offline replay in
        `scripts/test_eagerness_replay.py` cannot drift apart about what a
        decision looked like; and it sits ahead of the INCOGNITO check, so
        what it learns still applies now and simply leaves
        nothing behind — `Rhythm` has adapted under incognito on that same
        reasoning since state/16.
        """
        if outcome != "eagerness":
            try:
                from . import eagerness
                eagerness.learner().observe(outcome, fields, log=self.log)
            except Exception:
                pass        # a learner that throws must not cost a turn
        if not CFG.TURN_LOG or CFG.INCOGNITO:
            return
        row = {"ts": round(time.time(), 3), "outcome": outcome}
        row.update({k: (round(v, 4) if isinstance(v, float) else v)
                    for k, v in fields.items()})
        # §2.9: every row carries the cadence this session was adapted to,
        # so the tuning data can be split by machine class. Added here,
        # after the learner has already seen `fields` above, because this
        # is reporting on the session's measurement, not a decision input —
        # the learner's contract is with what a caller passed, not with
        # what `log()` appends on its own.
        if self._cadence is not None:
            row["asr_budget"] = self._cadence.log_fields()
        try:
            path = os.path.expanduser(CFG.TURN_LOG_PATH)
            with self._log_lock:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row) + "\n")
        except Exception:
            pass                # a log that can't be written is not a fault
