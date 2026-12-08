"""T1.6 — Warm-up timing and the ASR cadence adaptation (design §2.9, FR-9,
FR-10, NFR-2).

Two jobs, both about **measurement**, neither about selection or rendering:

1. `warm(selection)` runs every chosen backend once against
   `fixtures/warmup-3s.wav` — three seconds, committed to the repo, byte
   identical on every machine — and records how long each pass took against
   `roles.BUDGETS`. That is the number `report.py` (T1.9) will print and the
   number this module adapts on.

2. `compute_cadence(pass_s)` applies §2.9's adaptation rule to exactly three
   constants — `ASR_TAIL_MS`, `ASR_TAIL`, `ASR_CHUNK_MIN_MS` — and returns a
   `Cadence`, a small frozen record. **Nothing here writes back into `CFG`.**
   `CFG`'s own values are read once, as the floor the adaptation can only
   raise from ("today" in §2.9's table), and the result is the caller's alone to
   hand to whoever asked (`Ears.load()`) — never mutation of shared state.
   That is the whole point of the row: config mutation is what this project
   is unpicking everywhere else, and a version of this file that patched
   `CFG.ASR_TAIL_MS` at start-up would be exactly the bug T1.1 exists to
   stop.

The model-tier switch — dropping a CPU target to `small.en` when the turbo
pass misses 2.0 s — is also §2.9, but it needs the weights fetcher
(Phase 3) and is deliberately not built here.

This module imports the standard library, `numpy` (already a hard
dependency above the seam — `ears.py`, `session.py`, `turn_model.py` all
import it at module scope) and two sibling modules, `roles` and `select`,
for their types. No inference runtime: every backend it times has already
been imported and built by `select.choose()` before `warm()` ever sees it,
so this file never imports `torch`, `mlx`, `onnxruntime` or anything under
`backends/` (`scripts/check_seam_imports.py`).
"""
from __future__ import annotations

import os
import threading
import time
import wave
from dataclasses import dataclass
from typing import Callable

import numpy as np

from ..config import CFG
from . import roles
from . import select as select_mod

__all__ = [
    "FIXTURE_PATH", "PROBE_SPEECH_PATH", "PROBE_SPEECH_WORDS",
    "probe_speech_words", "probe_speech_edits",
    "Cadence", "Measurement", "WarmResult",
    "load_fixture_audio", "load_clip", "ClipUnavailable", "warm", "compute_cadence", "default_cadence",
]


# ---------------------------------------------------------------------------
# The fixture
# ---------------------------------------------------------------------------

#: Three seconds, 16 kHz, mono, 16-bit PCM — committed so every machine
#: warms up on the identical bytes (§2.9). Not real speech: a fixed mix of
#: tones plus a little noise, chosen so it has real spectral content across
#: the mel band rather than the trivially-fast-to-decode silence a warm-up
#: pass on an empty clip would time.
FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "warmup-3s.wav")


#: About two seconds of synthesised speech — Kokoro saying "Checking the
#: graphics card now." — for the accelerator probe's answer check (Windows GPU
#: build tasks W08, D2). The tones above cannot be pinned to a transcript;
#: this can. `scripts/make_probe_speech_fixture.py` made it and checks it.
PROBE_SPEECH_PATH = os.path.join(os.path.dirname(__file__), "fixtures",
                                 "probe-speech.wav")

#: What Whisper must hear in `PROBE_SPEECH_PATH`, as normalised words. Pinned
#: after mlx-whisper turbo and transformers small.en both transcribed the clip
#: to exactly these on the Mac. The plan's sentence began with
#: "Ginu", which Kokoro says as something turbo hears as "Jinwoo": one edit
#: before any GPU was involved, so it was replaced.
PROBE_SPEECH_WORDS: tuple[str, ...] = (
    "checking", "the", "graphics", "card", "now")


def probe_speech_words(text: str) -> list[str]:
    """Lower case, punctuation dropped, split on whitespace."""
    kept = "".join(c if c.isalnum() or c.isspace() else " "
                   for c in str(text).lower())
    return kept.split()


def probe_speech_edits(text: str,
                       want: "tuple[str, ...]" = PROBE_SPEECH_WORDS) -> int:
    """Word-level edit distance between `text` and the pinned words. The
    probe accepts at most one (D2): fp16 kernels on two vendors may differ
    by a word, a broken decoder differs by most of them."""
    got = probe_speech_words(text)
    prev = list(range(len(want) + 1))
    for i, g in enumerate(got, 1):
        cur = [i]
        for j, w in enumerate(want, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (g != w)))
        prev = cur
    return prev[-1]


def load_fixture_audio(path: str = FIXTURE_PATH) -> tuple[np.ndarray, int]:
    """`(audio, sample_rate)` — float32 mono in [-1, 1], read straight off
    disk with the standard library `wave` module (no audio dependency).

    Raises loudly and names the path on a missing file, the same policy
    `turn_model._load_mel_filters` uses for its vendored asset: a missing
    fixture is a packaging bug, not something to warm up on silence
    instead and stay quiet about.
    """
    try:
        with wave.open(path, "rb") as f:
            sr = f.getframerate()
            n = f.getnframes()
            raw = f.readframes(n)
            width = f.getsampwidth()
    except FileNotFoundError:
        raise FileNotFoundError(
            f"audio fixture not found: {path} — "
            f"fixtures/{os.path.basename(path)} must ship inside the Ginu package") from None
    if width != 2:
        raise ValueError(f"{path}: expected 16-bit PCM, got {width * 8}-bit")
    pcm = np.frombuffer(raw, dtype=np.int16)
    audio = (pcm.astype(np.float32) / 32768.0)
    return audio, sr


class ClipUnavailable(Exception):
    """A shipped audio clip (the warm-up clip, the probe's speech clip) is
    missing or unreadable. Deliberately not an `OSError`: `Ears._warm`
    re-raises `ImportError`/`OSError` because those mean the STT backend
    itself failed to load, and a packaging fault in a clip is not that. It
    is skipped with a warning instead (0.4.0 shipped without the clips and
    the session went deaf at startup)."""


def load_clip(path: str = FIXTURE_PATH) -> tuple[np.ndarray, int]:
    """`load_fixture_audio`, with every way the file can be missing,
    truncated or the wrong format raised as `ClipUnavailable`."""
    try:
        return load_fixture_audio(path)
    except (OSError, EOFError, ValueError, wave.Error) as e:
        raise ClipUnavailable(str(e) or f"{type(e).__name__}: {path}") from e


# ---------------------------------------------------------------------------
# Timing one backend
# ---------------------------------------------------------------------------

def _warm_stt(backend, audio: np.ndarray, sr: int) -> None:
    backend.transcribe(audio, None)


def _warm_tts(backend, audio: np.ndarray, sr: int) -> None:
    # Time to first chunk, per §2.2's budget — not time to complete.
    for _ in backend.synthesise("Warming up.", backend.voices[0], 1.0):
        break


def _warm_vad(backend, audio: np.ndarray, sr: int) -> None:
    frame = audio[:512]
    if len(frame) < 512:
        frame = np.pad(frame, (0, 512 - len(frame)))
    backend.probability(frame)


def _warm_turn(backend, audio: np.ndarray, sr: int) -> None:
    # The (1, 80, 800) log-mel feature pipeline is `turn_model.py`'s and
    # stays above the seam (FR-7) — this file does not reimplement it.
    # A zero block is the right input for a TIMING pass: it has the
    # contract's shape and dtype, and nothing here reads the verdict.
    features = np.zeros((1, 80, 800), dtype=np.float32)
    backend.p_finished(features)


def _warm_addressing(backend, audio: np.ndarray, sr: int) -> None:
    backend.reply("You are warming up.", "Hello.", 8)


def _warm_fingerprint(backend, audio: np.ndarray, sr: int) -> None:
    backend.embed(audio, sr)


def _warm_embedding(backend, audio: np.ndarray, sr: int) -> None:
    backend.encode(["warm-up"])


_WARMERS: dict[str, Callable[[object, np.ndarray, int], None]] = {
    roles.STT: _warm_stt,
    roles.TTS: _warm_tts,
    roles.VAD: _warm_vad,
    roles.TURN: _warm_turn,
    roles.ADDRESSING: _warm_addressing,
    roles.FINGERPRINT: _warm_fingerprint,
    roles.EMBEDDING: _warm_embedding,
}


@dataclass(frozen=True)
class Measurement:
    """One role's warm-up pass: what ran, how long, against what budget."""

    role: str
    backend_id: str
    measured_s: float
    budget_s: float | None
    met: bool | None


def _timed(warmer, backend, audio: np.ndarray, sr: int) -> float:
    """One warm-up pass, timed. Seconds.

    A CPU backend (and the Mac's `apple` one) is called directly, exactly as
    it always was: no thread, no deadline. An accelerated backend
    (`roles.is_accelerated`: a GPU with a CPU candidate behind it) runs in a
    daemon thread under `roles.ACCEL_WARM_DEADLINE_S` (build tasks D3,
    W12), so every caller of `warm()` — `Ears`, `report.build`,
    Settings › Re-measure — inherits the same limit. Expiry, or any error
    the pass raised, is `roles.AcceleratorFailed`, which `warm()` lets
    through for the caller to demote on. A pass that never returns leaves
    behind a daemon thread holding only that backend.
    """
    if not roles.is_accelerated(backend):
        t0 = time.perf_counter()
        warmer(backend, audio, sr)
        return time.perf_counter() - t0

    deadline = roles.ACCEL_WARM_DEADLINE_S
    box: dict = {}

    def go() -> None:
        try:
            t0 = time.perf_counter()
            warmer(backend, audio, sr)
            box["s"] = time.perf_counter() - t0
        except BaseException as e:                      # noqa: BLE001
            box["e"] = e

    th = threading.Thread(target=go, name="accel-warm", daemon=True)
    th.start()
    th.join(deadline)
    if th.is_alive():
        raise roles.AcceleratorFailed(f"warm-up timed out after {deadline:g} s")
    err = box.get("e")
    if isinstance(err, roles.AcceleratorFailed):
        raise err
    if err is not None:
        raise roles.AcceleratorFailed(
            f"warm-up failed: {type(err).__name__}: {err}") from err
    return box["s"]


def _measure(role: str, sel: "select_mod.Selection",
             audio: np.ndarray, sr: int) -> Measurement | None:
    """Time one selected backend's warm-up pass, or `None` if the role is
    absent — an absent role has nothing to warm and nothing to measure."""
    if sel.absent:
        return None
    warmer = _WARMERS[role]
    backend = sel.backend
    measured_s = _timed(warmer, backend, audio, sr)
    if role == roles.VAD:
        # A timing pass has to leave the model the way it found it. Silero is
        # recurrent, so the fixture frame just pushed through it is still in
        # the hidden state, and whoever listens next — the session `Ears.load()`
        # is opening, a live one T1.9's `report.py` re-warms — would judge its
        # first real frames against warm-up audio rather than against silence.
        # Deliberately outside the timed window: this is cleanup, not part of
        # the pass being measured. `reset()` is on the `VoiceActivity`
        # protocol and is a documented no-op for a stateless backend (§2.3).
        backend.reset()
    budget = roles.budget_for(role)
    return Measurement(
        role=role, backend_id=sel.id, measured_s=measured_s,
        budget_s=budget.seconds, met=budget.met(measured_s),
    )


# ---------------------------------------------------------------------------
# The adapted cadence — §2.9's three knobs, and only these three
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Cadence:
    """The three ASR-dependent constants, adapted for this machine's
    measured STT pass — handed to `Ears` at start, never written into `CFG`.

    `tail_ms` / `tail_on` / `chunk_min_ms` are what `Ears._listen_loop`
    reads instead of `CFG.ASR_TAIL_MS` / `CFG.ASR_TAIL` /
    `CFG.ASR_CHUNK_MIN_MS`. `pass_s` is the measurement the adaptation was
    made from — `None` when STT was absent or never measured — kept on the
    record because the turn-log row needs it (§2.9's `"asr_budget":
    {"pass_s": …, "tail_ms": …}`).
    """

    tail_ms: int
    tail_on: bool
    chunk_min_ms: int
    pass_s: float | None

    def log_fields(self) -> dict[str, float | int | None]:
        """The `"asr_budget"` value every turn-log row carries (§2.9)."""
        return {"pass_s": self.pass_s, "tail_ms": self.tail_ms}


def default_cadence() -> Cadence:
    """`CFG`'s own values, unmeasured — what a role with no STT measurement
    (absent backend, or `warm()` never run) leaves `Ears` with. Reads `CFG`
    live rather than caching a snapshot, so a caller that flips `CFG.ASR_TAIL`
    before `Ears.load()` runs still gets what it set — the same timing every
    call site had before this module existed."""
    return Cadence(
        tail_ms=CFG.ASR_TAIL_MS, tail_on=CFG.ASR_TAIL,
        chunk_min_ms=CFG.ASR_CHUNK_MIN_MS, pass_s=None,
    )


def compute_cadence(pass_s: float | None) -> Cadence:
    """§2.9's adaptation table, applied to one measured STT pass.

    `CFG.ASR_TAIL_MS` / `CFG.ASR_TAIL` / `CFG.ASR_CHUNK_MIN_MS` are read
    once, here, as the floor ("today" in the design table) — never written
    to. `pass_s=None` (STT absent, or not measured) returns exactly that
    floor: there is nothing to adapt on.
    """
    base_tail_ms = CFG.ASR_TAIL_MS
    base_tail_on = CFG.ASR_TAIL
    base_chunk_min_ms = CFG.ASR_CHUNK_MIN_MS

    if pass_s is None:
        return Cadence(tail_ms=base_tail_ms, tail_on=base_tail_on,
                       chunk_min_ms=base_chunk_min_ms, pass_s=None)

    budget = roles.budget_for(roles.STT)
    pass_ms = pass_s * 1000.0
    missed = budget.seconds is not None and pass_s > budget.seconds
    if missed:
        # "the tail only ever tries the lock, so this stops it queueing
        # rather than makes it faster" — §2.9's ASR_TAIL_MS row.
        tail_ms = max(base_tail_ms, round(1.25 * pass_ms))
        # "keeps the chunk pool's queue behind _whisper_lock bounded at
        # one in flight" — §2.9's ASR_CHUNK_MIN_MS row.
        chunk_min_ms = max(base_chunk_min_ms, round(3 * pass_ms))
    else:
        tail_ms = base_tail_ms
        chunk_min_ms = base_chunk_min_ms

    # "off when pass > 2.0 s" — §2.9's ASR_TAIL row, NFR-2's line. A tail
    # that was already off (an operator's own override) stays off; this
    # only ever turns it off, never back on.
    tail_on = base_tail_on and not (pass_s > roles.ASR_PASS_CEILING_S)

    return Cadence(tail_ms=tail_ms, tail_on=tail_on,
                   chunk_min_ms=chunk_min_ms, pass_s=pass_s)


# ---------------------------------------------------------------------------
# warm() — the entry point
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class WarmResult:
    """Every role's warm-up measurement (absent roles omitted) plus the
    `Cadence` derived from the STT one."""

    measurements: dict[str, Measurement]
    cadence: Cadence


def warm(selection: dict[str, "select_mod.Selection"],
         *, audio_path: str = FIXTURE_PATH) -> WarmResult:
    """Time every backend in `selection` once against the warm-up fixture,
    and derive the ASR `Cadence` from the STT measurement (§2.9, FR-9,
    FR-10).

    `selection` is a mapping of role name to `select.Selection` — the same
    shape `select.choose_all()` returns, or a smaller hand-built one (only
    the roles a caller actually selected need to be warmed; `Ears.load()`
    only ever has `stt` and `vad`). A role missing from the mapping is
    simply not warmed, same as one present but absent.

    Raises `roles.AcceleratorFailed` when an accelerated backend's pass
    fails or misses `roles.ACCEL_WARM_DEADLINE_S`; the caller demotes.
    Raises `ClipUnavailable` when the warm-up clip is missing or unreadable;
    the caller skips the warm-up and carries on.
    """
    audio, sr = load_clip(audio_path)
    measurements: dict[str, Measurement] = {}
    for role, sel in selection.items():
        m = _measure(role, sel, audio, sr)
        if m is not None:
            measurements[role] = m

    stt_measurement = measurements.get(roles.STT)
    pass_s = stt_measurement.measured_s if stt_measurement is not None else None
    cadence = compute_cadence(pass_s)
    return WarmResult(measurements=measurements, cadence=cadence)
