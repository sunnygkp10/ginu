"""The inference seam: seven roles, what each promises, and what each costs.

platform-independence design §2.1–§2.6, FR-1 through FR-10. This module is
the contract every model backend is held to and the only inference-layer
module the code above the seam is allowed to import. It has no behaviour:
no selection (that is `select.py`), no timing (that is `budget.py`), no
rendering (that is `report.py`), and above all no backend — `backends/`
holds those and nothing here imports them.

**This module imports the standard library, plus exactly one relative
import: `vori.capability`, the vocabulary this seam shares with
`vori/platform/`.** Not numpy either: `numpy` appears only under
`TYPE_CHECKING`, so the annotations read correctly and the import cost is
zero. `vori.capability` costs nothing either — it is itself stdlib-only —
so the done-condition for this file still holds: `python -c "import
vori.inference.roles"` succeeds in an interpreter with torch, mlx and
onnxruntime uninstalled, and the packaging scripts, the release manifest
and the offline test suite can all read the contract without pulling 2 GB
of wheels behind it.

## The two rules this file exists to hold

**1. Absence is a value, never a lie and never an exception.** A machine
with no addressing classifier, no GPU, no local weights is a *supported*
machine (FR-2, FR-8). It gets `Absent(role, reason)` — a record that says
which role and why — in the slot where a backend would have gone. Nothing
substitutes a weaker backend, nothing returns a bare `None`, nothing
raises at start-up because a role is missing, and nothing reports a role
as "on" when it has no implementation behind it.

`scripts/measure_reference.py` (FR-21) already lives by this: a machine
without the classifier writes the literal string `"absent"` into its
measurement fragment rather than a fabricated number or a crash. That
literal is `ABSENT` here, and `Absent.as_report()` produces §2.10's
`{"absent": "<reason>"}` shape, so the measurement script, the start-up
report and the Settings row all say the same word about the same fact.

Three things in this file are *not* absence and must not be confused with
it, because each has its own meaning at its own call site:

  - `Fingerprint.embed()` returning `None` is **abstain**: the backend is
    present and working and this particular clip cannot be trusted
    (`owner.py:169-175`). The owner check treats it as "no opinion", never
    as "not the owner".
  - `Synthesis.words` being `None` is **no word clock** (FR-5): the
    backend is present and synthesising, and the karaoke highlight drops
    to sentence granularity (`mouth.py:989-1001`).
  - `Availability(ok=False, …)` is **not selectable here, now**: the
    implementation exists in the tree but this machine cannot run it. The
    selector moves to the next candidate; only an exhausted candidate list
    becomes `Absent`.
**2. An id that does not resolve refuses; it never widens.** ADR 0035. The role names
are minted once, here, in `ROLES`. `check_role()` is the door: an
unrecognised role name raises `UnknownRole` naming what it got and what
exists. It does not fall through to a default role, and `budget_for()`
does not quietly return "no budget" for a name it has never heard of —
"this role has no budget" and "this is not a role" are different answers
and the second one is a bug in the caller.

The same rule governs the slot itself. A role slot holds a backend or an
`Absent`, **never `None`**: `None` is indistinguishable from "not asked
yet", and `backend or something_else` on a `None` is precisely the
default-to-something-wider that ADR 0035 forbids. `Absent` is deliberately
truthy for the same reason — `if slot:` must not silently skip a declared
absence. Test it with `is_absent()`, or demand it with `require()` at a
door that genuinely cannot degrade.

## What a backend is, in two pieces

`Backend` is a *constructed* role object: it has an `id`, it says which
`device` it ended up on, and it has that role's one or two methods.

`Implementation` is the *module* under `backends/` that can answer "could
this machine run me?" without being constructed — which matters, because
constructing the mlx backend on Windows is an ImportError and the whole
point of `available()` is to find that out without one. §2.8's
`Backend.available(hardware)` is this module's `available()`;
`select.choose(role)` imports the module named in its candidate table,
asks `available()`, and calls `build()` on the first one that says yes.

## What this file deliberately does not contain

`Selection`, `CANDIDATES`, `probe()` and the `VORI_BACKENDS` override are
`select.py`'s (T1.4). `warm()` and the adaptation rule are `budget.py`'s
(T1.6). `Report` is `report.py`'s (T1.9). The platform seam's eight
services — audio among them — are `vori/platform/services.py`'s (Phase 2)
and are a different seam with a different table.

`Hardware` and `Availability` are here rather than in `select.py` only
because `Implementation.available()` is part of the contract a backend
satisfies, and a backend cannot import the selector that imports it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterator, Protocol, runtime_checkable

from ..capability import (
    ABSENT,
    Absent,
    CapabilityAbsent as RoleAbsent,
    DISABLED_BY_OVERRIDE,
    WEIGHTS_NOT_FETCHED,
    is_absent,
    no_implementation,
    reason_of,
    require,
)

if TYPE_CHECKING:                       # never imported at runtime — see above
    import numpy as np

__all__ = [
    # role identity
    "STT", "TTS", "VAD", "TURN", "ADDRESSING", "FINGERPRINT", "EMBEDDING",
    "ROLES", "UnknownRole", "check_role",
    # absence
    "ABSENT", "Absent", "RoleAbsent", "is_absent", "reason_of", "require",
    "no_implementation", "WEIGHTS_NOT_FETCHED", "DISABLED_BY_OVERRIDE",
    # the machine, and whether an implementation can run on it
    "GPU_NONE", "GPU_APPLE", "GPU_CUDA", "GPU_DML", "Hardware", "Availability",
    # an accelerated backend that stopped working, and how long it may take
    "AcceleratorFailed", "ACCELERATED_DEVICES", "is_accelerated",
    "ACCEL_PROBE_FIRST_TIMEOUT_S", "ACCEL_PROBE_TIMEOUT_S",
    "ACCEL_WARM_DEADLINE_S", "ACCEL_PASS_DEADLINE_S",
    "CUDA_DRIVER_PROBE_TIMEOUT_S", "CUDA_MIN_VRAM_MB", "ACCEL_RETRY_AFTER_S",
    # what a backend is
    "Backend", "Implementation",
    # the seven roles and their result types
    "DecodeContract", "SpeechToText",
    "WordTiming", "Synthesis", "TextToSpeech",
    "VoiceActivity", "EndOfTurn", "Addressing", "Fingerprint", "Embedding",
    # the numbers
    "Budget", "BUDGETS", "budget_for", "ASR_PASS_CEILING_S",
]


# ---------------------------------------------------------------------------
# Role identity — minted once, here (ADR 0035 step 1)
# ---------------------------------------------------------------------------

STT = "stt"
TTS = "tts"
VAD = "vad"
TURN = "turn"
ADDRESSING = "addressing"
FINGERPRINT = "fingerprint"
EMBEDDING = "embedding"

#: Every inference role, in the order the start-up report prints them
#: (§2.10). This tuple is the vocabulary: the candidate table's keys, the
#: `VORI_BACKENDS` override's left-hand sides, the report's `roles` block
#: and `MachineSlice.roles` all key on exactly these strings. Adding an
#: eighth role is a change here first and everywhere else second.
ROLES: tuple[str, ...] = (
    STT, TTS, VAD, TURN, ADDRESSING, FINGERPRINT, EMBEDDING,
)


class UnknownRole(LookupError):
    """A role name that is not one of `ROLES`.

    Raised at the door, never swallowed into a default. A typo in a
    `VORI_BACKENDS` override, a candidate table row for a role that does
    not exist, a report asked for a role nothing mints — all of them are
    this, and all of them are the caller's bug rather than a machine
    that happens to be missing something.
    """


def check_role(name: str) -> str:
    """Return `name` if it is a role, else refuse (ADR 0035's fail-closed rule).

    The door every role name passes through. Returns the name so it can be
    used inline: `self.role = check_role(role)`.
    """
    if name not in ROLES:
        raise UnknownRole(
            f"{name!r} is not an inference role; known roles are "
            f"{', '.join(ROLES)}"
        )
    return name


# ---------------------------------------------------------------------------
# Absence — shared with the platform seam; see `vori/capability.py`
# ---------------------------------------------------------------------------

# `ABSENT`, `Absent`, `RoleAbsent`, `is_absent`, `reason_of`, `require`,
# `no_implementation`, `WEIGHTS_NOT_FETCHED` and `DISABLED_BY_OVERRIDE` are
# imported above, from `..capability`. This seam used to mint its own copy
# of each — `Absent(role, reason)` and the platform seam's
# `Absent(service, reason)` are now the same class, so an `isinstance`
# written against one sees an absence produced by the other. `Absent.role`
# is `capability.Absent`'s alias for `.capability`, kept for call sites
# already written against this seam; `RoleAbsent` is `CapabilityAbsent`
# under its old name, for the same reason.

# ---------------------------------------------------------------------------
# The machine, and whether an implementation can run on it
# ---------------------------------------------------------------------------

GPU_NONE = "none"
GPU_APPLE = "apple"
GPU_CUDA = "cuda"
GPU_DML = "dml"


@dataclass(frozen=True)
class Hardware:
    """What `select.probe()` found (§2.8). A record, not a probe — the
    probing lives in `select.py` and in the backends that need to ask
    their own runtime.

    `gpu` is `GPU_CUDA` only when the accelerated component is installed
    **and** its own probe agrees (`ctranslate2.get_cuda_device_count() > 0`,
    `torch.cuda.is_available()`); `GPU_DML` only when a DirectX 12 adapter
    has passed the out-of-process decode probe and that verdict is cached
    for this machine's current driver and runtime (`backends/_accel.py`);
    `GPU_APPLE` on Darwin arm64; `GPU_NONE` otherwise. It is a promise about what can be used, not a description
    of what is plugged in — an NVIDIA card with no accelerated component
    in the bundle is `GPU_NONE`, because that is the truthful answer to
    the only question a backend asks it.

    `arch` is normalised — `x64`, not `x86_64` or `AMD64` — because
    `target` is the candidate table's key and a table cannot hold three
    spellings of one machine. The normalisation is `probe()`'s.
    """

    os: str                 # "darwin" | "windows" | "linux"
    arch: str               # "arm64" | "x64"
    cpu_cores: int          # physical cores
    gpu: str                # GPU_NONE | GPU_APPLE | GPU_CUDA | GPU_DML

    @property
    def target(self) -> str:
        """`f"{os}-{arch}"` — the candidate table's key (§2.8). A target
        the tables have never heard of is a new row, not a fallback."""
        return f"{self.os}-{self.arch}"


class AcceleratorFailed(RuntimeError):
    """An accelerated backend stopped working, and the caller should demote.

    Raised by a backend whose `device` is not `"cpu"` — at load, at warm-up,
    in the middle of a session — and by the deadlines that wrap such a
    backend's passes (`budget.warm`, `Ears._transcribe_locked`). It names no
    provider on purpose: DirectML on Windows and CUDA on Linux fail into the
    same sentence, and the code that catches it (`select.demote`, `Ears`)
    must not need to know which one it was holding.

    It is deliberately not `OSError` or `ImportError`, even when that is what
    the runtime raised underneath. Those two are re-raised by `Ears._warm`
    for the CPU candidate (a DLL that will not load is a broken install); on
    an accelerated candidate the same error means "use the CPU", and only a
    distinct type lets the two be told apart.

    `verdict_reason` is the short sentence the report and the one notice
    line print, and what a failed probe verdict records.
    """

    def __init__(self, verdict_reason: str) -> None:
        reason = str(verdict_reason).strip() or "accelerator failed"
        super().__init__(reason)
        self.verdict_reason = reason


@dataclass(frozen=True)
class Availability:
    """Can this implementation run here, and if not, why not.

    §2.8 writes this as `bool | str` — `True`, or the reason it is not.
    It is a record here for two reasons. Seven call sites would otherwise
    each have to write `r is True` and then narrow a `str`, and a bare
    `False` — which that shape permits — is an unavailable implementation
    with no reason, which is the same unreportable hole `Absent` refuses.
    `ok=False` with an empty reason raises.

    The shape matches the platform seam's `Terminal.available()`
    (§1.2, `Availability(ok, reason, hint)`) so the two seams read alike.

    `hint` is the remedy when there is one — "run the weights fetch",
    "install the accelerated component" — and is separate from `reason`
    because the report prints the reason and the Settings row offers the
    hint.
    """

    ok: bool
    reason: str = ""
    hint: str = ""

    def __post_init__(self) -> None:
        if not self.ok and not self.reason.strip():
            raise ValueError(
                "an unavailable implementation must say why — a bare "
                "False is not reportable (FR-8)"
            )

    @classmethod
    def yes(cls, hint: str = "") -> "Availability":
        return cls(True, "", hint)

    @classmethod
    def no(cls, reason: str, hint: str = "") -> "Availability":
        return cls(False, reason, hint)

    def __bool__(self) -> bool:
        return self.ok


# ---------------------------------------------------------------------------
# What a backend is
# ---------------------------------------------------------------------------

@runtime_checkable
class Backend(Protocol):
    """Common to all seven constructed role objects.

    `id` is the implementation's immutable name — `"mlx_whisper"`,
    `"kokoro_torch"`, `"fixture"` — minted in the backend module and
    matching the string the candidate table and `VORI_BACKENDS` use for
    it. It is what the report prints, what the phrase cache is keyed by
    (§2.7, FR-6) and what a bug report carries; it is never a display
    name and never changes for a given implementation.

    `device` is where the work actually happened: `"cpu"`, `"cuda"`,
    `"mps"`, `"apple"`. The report prints it (§2.10) and it is the
    evidence for the claims the design makes about a backend — Kokoro
    pinned to `device="cpu"` on the Mac (§2.2, FR-2) is a promise that a
    report reading `device: cpu` keeps and a report reading anything else
    breaks.
    """

    id: str
    device: str


@runtime_checkable
class Implementation(Protocol):
    """The module contract under `backends/` — §2.8's `Backend.available()`.

    A candidate in the table is a module name; `select.choose()` imports
    that module and finds these four names on it. `available()` is
    module-level and takes no constructed object on purpose: asking
    "could this machine run mlx-whisper?" must not require importing mlx,
    and `build()` is the only thing allowed to touch the runtime.

    `role` is the module's own claim about which role it fills, checked
    against the candidate table's row so a module filed under the wrong
    key is a loud mismatch rather than a silently unreachable backend.
    `id` is the same string the constructed `Backend` carries, so the two
    can be compared; at module scope it shadows the builtin `id()` inside
    that one file, which no backend has any reason to call.

    `build()` takes no arguments: a backend reads whatever it needs from
    `CFG` (the model size, the voice, the language), the same way today's
    `Ears.load()` and `Mouth.load()` do. Phase 3's model-tier switch
    (§2.9) persists its choice in `~/.vori/local.json`, which the STT
    backend reads for itself — it does not become a parameter here.

    **One module fills one role, with one exception.** A module may
    declare `role` as a *tuple* of roles, and must then take the role in
    `build(role)` — it has no other way to know which one it is being
    built for. That exists for `backends/fixture.py`, which is one
    deterministic double for all seven (T1.2): seven copies of it would be
    seven things to keep in step. `select._claims` is where the selector
    reads either form, and a multi-role module whose `build()` takes no
    argument is refused there rather than silently building the wrong
    thing. No real backend uses it.
    """

    id: str
    role: str

    @staticmethod
    def available(hardware: Hardware) -> Availability: ...

    @staticmethod
    def build() -> Backend: ...


# ---------------------------------------------------------------------------
# §2.1 — Speech to text
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DecodeContract:
    """FR-4 — the decoding numbers the conversation depends on.

    Data on the backend so the report can print it and the eval can
    assert it. Two backends given the same audio and the same prompt are
    only comparable if they decoded it the same way; a CT2 backend built
    with `beam_size=5` is then a difference the report shows rather than a
    difference somebody notices six weeks later in the transcripts.

    `prompt_keep="tail"` is the truncation rule, not a preference:
    mlx-whisper and faster-whisper both keep the LAST `n_ctx // 2 - 1`
    tokens of the initial prompt, which is what makes
    `scripts/measure_whisper_prompt_position.py`'s conclusion about
    vocabulary position transfer from one backend to the other.
    """

    language: str = "en"
    greedy: bool = True                     # beam_size=1, best_of=1
    temperature: float = 0.0                # greedy first pass
    # One re-decode at this temperature, only when the greedy pass trips the
    # compression-ratio (repetition) check. None = the backend has no fallback.
    fallback_temperature: float | None = 0.2
    condition_on_previous_text: bool = False
    prompt_keep: str = "tail"               # keep the LAST n_ctx//2-1 tokens
    prompt_max_tokens: int = 223            # config.py:54-56, measured
    min_clip_s: float = 0.2                 # ears.py:2054 — never send less


@runtime_checkable
class SpeechToText(Protocol):
    """One utterance of audio in, its text out.

    `audio` is float32 mono at `CFG.SAMPLE_RATE` (16 kHz) — the rate the
    capture side already delivers and the only rate any Whisper family
    model accepts. `prompt` is the *rendered* initial prompt:
    `Ears._initial_prompt()` (`ears.py:2075`) and the whole vocabulary
    layer stay above the seam, so an `ext vocab add` reaches every backend
    without any of them knowing what a vocabulary is.

    The returned text is stripped and may be empty — an empty string is a
    real answer ("nothing intelligible in this clip"), not a failure.
    Timing is the caller's: `Ears.transcribe` brackets the call
    (`ears.py:2056-2059`) and the budget is measured there.

    `tier` is `"turbo"` or `"small"` (§2.9's model-tier switch, Phase 3);
    a backend with one model says which one it is anyway, because the
    report prints it and "turbo" and "small" do not produce the same
    transcripts.

    Budget: `BUDGETS["stt"]` — 0.70 s for one pass.
    """

    id: str
    device: str
    tier: str                               # "turbo" | "small"
    contract: DecodeContract

    def transcribe(self, audio: "np.ndarray", prompt: str | None) -> str: ...


# ---------------------------------------------------------------------------
# §2.2 — Text to speech
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class WordTiming:
    """One word and when it is said, **relative to the start of the chunk
    that carries it** — not to the start of the utterance.

    `mouth.py:_synth` accumulates the offset across chunks as it
    concatenates them (`offset += len(arr) / CFG.TTS_SAMPLE_RATE`), and
    it must keep doing so: a backend that returned utterance-absolute
    times would double-count for every chunk after the first, and the
    karaoke highlight would run away from the voice. Chunk-relative is
    also the only thing a streaming backend can honestly know.

    `end_s` is `None` when the backend timed the word's start but not its
    end — Kokoro's `token.end_ts` is nullable and `mouth.py` already
    falls back to the start (`:955`).
    """

    text: str
    start_s: float
    end_s: float | None


@dataclass
class Synthesis:
    """One chunk of synthesised audio and, if the backend has one, its
    word clock.

    `sample_rate` is stated, never assumed. `CFG.TTS_SAMPLE_RATE` (24 kHz,
    Kokoro's native rate) stays the constant the sinks cut frames at, and
    a backend whose rate differs is refused at selection rather than
    resampled — there is exactly one playback rate in this design and
    inventing a second one would reach every sink (§2.2). The field exists
    so that the refusal can be made on the backend's own statement instead
    of on a guess.

    `words`:
      - `None` — this backend has no word clock at all. `has_word_timing`
        is `False` and every chunk it yields has `words=None`. FR-5's
        degrade: `mouth.py:989-1001` returns no cues and the renderer
        lights the whole line at once, explicitly, rather than crashing.
      - `[]` — this backend *does* have a word clock and this particular
        chunk produced no usable timings (all its tokens normalised past
        recognition, say). Different fact, same local behaviour, and
        keeping them distinct is what stops "this machine has no karaoke"
        and "this sentence had no anchors" reading identically in a log.

    Not frozen, per §2.2: `audio` is a mutable buffer and freezing the
    record around it would promise more than it delivers.
    """

    audio: "np.ndarray"                     # float32 mono at sample_rate
    sample_rate: int
    words: list[WordTiming] | None


@runtime_checkable
class TextToSpeech(Protocol):
    """Text in, a stream of audio chunks out.

    `synthesise` is an iterator because that is what "first chunk" means:
    the budget is time-to-first-yield, not time-to-complete, and a
    backend that can only produce the whole utterance yields exactly once.

    `voice` is an id from `voices`, not a display name; `speed` is
    `CFG.SPEECH_SPEED`'s multiplier. Both are passed rather than read from
    `CFG` by the backend because `Mouth` already varies them per call
    (voice sampling, speed adjustment) and a backend reading the config
    itself would miss it.

    `has_word_timing` is FR-5's declaration and is what the report prints.
    It is a property of the implementation, not of a sentence: a backend
    that declares `True` and then yields `words=None` has lied, and the
    highlight will stand still with nothing in the log to say why.

    Budget: `BUDGETS["tts"]` — 1.2 s to the first chunk.
    """

    id: str
    device: str
    has_word_timing: bool
    voices: tuple[str, ...]

    def synthesise(
        self, text: str, voice: str, speed: float
    ) -> Iterator[Synthesis]: ...


# ---------------------------------------------------------------------------
# §2.3 — Voice activity
# ---------------------------------------------------------------------------

@runtime_checkable
class VoiceActivity(Protocol):
    """Is there speech in this frame.

    `frame` is 512 samples at 16 kHz — `config.py:71`'s `VAD_FRAME`,
    restated here as the contract rather than read from `CFG`, because
    Silero v5 *requires* exactly 512 and a backend that accepted anything
    else would be a different model. The duplication is deliberate: `CFG`
    is a settings layer the user can move, and this number is not a
    setting. The pad-or-truncate that makes a short frame fit
    (`ears.py:677-678`) stays above the seam.

    `probability` returns [0, 1]. It is called on the listen thread for
    every frame of every session — roughly 31 times a second, forever —
    which is why its budget is a third of a frame and why nothing in this
    method is allowed to allocate a model.

    `reset()` clears the model's recurrent state at an utterance boundary;
    a stateless implementation makes it a no-op rather than omitting it.

    Budget: `BUDGETS["vad"]` — 10 ms per 32 ms frame, over 100 frames.
    """

    id: str
    device: str
    frame: int                              # 512 — see above

    def probability(self, frame: "np.ndarray") -> float: ...

    def reset(self) -> None: ...


# ---------------------------------------------------------------------------
# §2.4 — End of turn
# ---------------------------------------------------------------------------

@runtime_checkable
class EndOfTurn(Protocol):
    """Did that pause sound finished.

    `features` is `(1, 80, 800)` float32 — Whisper log-mel over the last
    8 s, built by `turn_model._features` (`turn_model.py:137-162`), which
    stays above the seam by design: it is plain numpy against a filterbank
    this package now ships itself (`mel_filters_80.npz`, T1.7), and moving
    it below the seam would put a numpy pipeline in a backend for no
    reason and re-attach the gate to mlx-whisper (FR-7).

    Returns p(finished) in [0, 1]. The veto logic, the hard wall, the veto
    cap and the JSONL log all stay in `turn_model.py`; this answers and
    nothing else. Note what the caller guarantees and this must be able to
    rely on: it is only ever asked about audio that has cleared the
    minimum-voiced floor. Fed silence, the model returns a confident
    p≈0.99 (`turn_model.py:26-29`).

    An absent gate is `Absent`, and `turn_model.predict` already has the
    degrade: `(1.0, 0.0)`, the permissive verdict, identical to the gate
    not existing.

    Budget: `BUDGETS["turn"]` — 50 ms.
    """

    id: str
    device: str

    def p_finished(self, features: "np.ndarray") -> float: ...


# ---------------------------------------------------------------------------
# §2.5 — Addressing
# ---------------------------------------------------------------------------

@runtime_checkable
class Addressing(Protocol):
    """Two strings in, the model's raw reply out.

    The backend turns a system prompt and a user message into text. It
    does not know what a verdict is. `_INSTRUCTION`, `_parse`,
    `RollingWindow`, `log_verdict` and the abstain-accepts policy all stay
    in `addressing.py` (§2.5), so the classification *policy* is one
    implementation on every platform and only the generation is swapped.
    Applying the chat template is the backend's, because the template
    belongs to the tokenizer it loaded.

    (§1.1's inventory table sketches this as
    `verdict(window_lines, text, name)`. That shape cannot hold: building
    the messages requires `_INSTRUCTION`, which the same table and §2.5
    both keep above the seam. §2.5's two-string form is the one
    implemented here.)

    A backend that cannot answer **raises**. That is not absence — absence
    is `Absent` and is decided once at selection — it is a present backend
    failing a call, and `addressing.py:221-222`'s existing
    `except Exception: return None` turns it into the abstain that the
    caller already accepts. Keeping that policy above the seam is the
    point: one place decides what a failed verdict means.

    Off Apple silicon this role is `Absent` in the first release (§4.2):
    the research's only non-Apple data point is an order of magnitude over
    budget, and this sits on the input path of every utterance.

    Budget: `BUDGETS["addressing"]` — 250 ms per verdict.
    """

    id: str
    device: str

    def reply(self, system: str, user: str, max_tokens: int) -> str: ...


# ---------------------------------------------------------------------------
# §2.6 — Voice fingerprint and memory embedding
# ---------------------------------------------------------------------------

@runtime_checkable
class Fingerprint(Protocol):
    """A speaker embedding for one clip, or `None` to abstain.

    `None` is **abstain, not absence**: too little audio, a sample rate
    this pipeline never produces, an embedding whose norm says it means
    nothing. Every caller treats it as "no opinion" and never as "reject",
    because a verdict drawn from too little signal is exactly how a real
    turn gets thrown away (`owner.py:169-175`). An absent *backend* is
    `Absent` and is a different sentence in the report.

    The returned vector is 256-d and L2-normalised; `owner.similarity`
    takes the cosine of two of them and assumes both.

    Budget: `BUDGETS["fingerprint"]` — 150 ms per embed.
    """

    id: str
    device: str

    def embed(self, audio: "np.ndarray", sr: int) -> "np.ndarray | None": ...


@runtime_checkable
class Embedding(Protocol):
    """Sentence embeddings for memory search.

    `memory/embeddings.py`'s `Encoder` Protocol already has this shape and
    is renamed to this, not redesigned (§2.6). The returned array is
    `(len(texts), dim)`, L2-normalised — `_cosine` (`embeddings.py:71`)
    divides by the norms anyway, but the vector store's brute-force scan
    assumes normalised rows.

    `model` is the weights' name, separate from `id`: the vector cache
    directory is per model name (`cache/embeddings/<model>/`) so that two
    models' vectors can never mix, and a backend change that keeps the
    same weights must not orphan a built index.

    `status` is `"loading"`, `"model_downloading"`, `"ready"` or
    `"unavailable"` — read by memory-meta (`memory/handlers.py:160`) and
    the reason this role needs no budget: while the weights download, the
    status says so and the retrieval layers fall back to lexical
    (`memory/retrieve.py:100`) without anything waiting on a turn.

    Budget: none. `BUDGETS["embedding"].seconds` is `None` and says why —
    this role is off the voice path, and a budget it could never miss
    would be a number with no meaning in the report.
    """

    id: str
    device: str
    model: str                              # "all-MiniLM-L6-v2"
    status: str

    def encode(self, texts: list[str]) -> "np.ndarray": ...


# ---------------------------------------------------------------------------
# The numbers (FR-9)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Budget:
    """What a role's implementation must manage, and where the number came
    from.

    Module data, not magic numbers at call sites (T1.1): `budget.py` times
    each chosen backend against these at warm-up, `report.py` prints
    measured-against-budget, and §2.9's adaptation rule fires off the STT
    row. Nothing re-types a threshold at the point it is compared.

    Every number here is a measurement of this Mac, not an aspiration —
    `source` says which measurement — so "met" means "as fast as the
    machine the turn-taking was tuned on", which is the only claim the
    budget is entitled to make.

    `seconds` is `None` for a role that is not on a latency path. That is
    not "unlimited" and not "always met": `met()` answers `None`, and the
    report omits the field rather than printing a vacuous tick.
    """

    role: str
    seconds: float | None
    measures: str                           # what one sample is
    samples: int = 1                        # how many to take at warm-up
    source: str = ""                        # the measurement it came from
    why_unbudgeted: str = ""                # only when seconds is None

    def __post_init__(self) -> None:
        check_role(self.role)
        if self.seconds is None and not self.why_unbudgeted.strip():
            raise ValueError(
                f"{self.role} has no budget and does not say why; an "
                "unexplained absence of a number is not reportable"
            )
        if self.seconds is not None and self.seconds <= 0:
            raise ValueError(f"{self.role}: a budget must be positive")

    def met(self, measured_s: float) -> bool | None:
        """Did this measurement meet the budget. `None` when there is no
        budget to meet — never a vacuous `True`."""
        if self.seconds is None:
            return None
        return measured_s <= self.seconds

    def ratio(self, measured_s: float) -> float | None:
        """`measured / budget` — the `MISSED x1.9` in §2.9's warm-up line.
        `None` when there is no budget."""
        if self.seconds is None:
            return None
        return measured_s / self.seconds


#: The ASR pass time above which the live partial transcript stops being
#: worth running (§2.9, NFR-2) **and** at which a CPU target drops to the
#: `small` model tier (§2.9, Phase 3). One constant because the design
#: gives both the same number and for the same reason: past two seconds
#: the tail is no longer tracking speech, it is replaying it.
ASR_PASS_CEILING_S = 2.0

#: The `device` values of a backend that runs on an accelerator with a CPU
#: candidate behind it: `"gpu"` (DirectML, `stt_whisper_dml`) and `"cuda"`
#: (Linux, `stt_ct2_cuda`). Such a backend's warm-up and passes run under a
#: deadline, its failure demotes, and its timings never become the CPU tier
#: record. `"apple"` is deliberately not here: `mlx_whisper` is the Mac's only
#: STT candidate, there is nothing to demote it to, and the Mac path does not
#: change (Windows GPU build tasks §7).
ACCELERATED_DEVICES: frozenset[str] = frozenset({"gpu", "cuda"})


def is_accelerated(backend: object) -> bool:
    """Whether `backend` (a role object, or anything carrying `device`, such
    as a report row) is one of `ACCELERATED_DEVICES`."""
    return getattr(backend, "device", "") in ACCELERATED_DEVICES


#: How long the out-of-process accelerator probe may take the first time it
#: runs for a cache key: a new driver, runtime or model. The first session on
#: a GPU compiles its kernels, the slow part (an estimate, not yet measured
#: on hardware). Source: windows-gpu-speech-design §5.4; build tasks D7.
ACCEL_PROBE_FIRST_TIMEOUT_S = 60.0

#: The same probe for a key it has seen before: the shader cache is warm.
#: Source: windows-gpu-speech-design §5.4; build tasks D7.
ACCEL_PROBE_TIMEOUT_S = 20.0

#: One warm-up pass on an accelerated backend. Past this the backend is
#: demoted rather than waited for; five times the 2.0 s pass ceiling, so only
#: a wedged or pathologically slow device reaches it. Source: build tasks D3,
#: D7.
ACCEL_WARM_DEADLINE_S = 10.0

#: One transcription pass in a session on an accelerated backend. Expiry is a
#: demotion and one retry on the CPU, so a hung GPU call costs one utterance's
#: delay, never the ears. Source: build tasks D4, D7.
ACCEL_PASS_DEADLINE_S = 10.0

#: The CUDA driver check (Linux stage A): load `libcuda.so.1`, initialise
#: it, list the cards. No weights, no runtime; a healthy driver answers in
#: well under a second, so five covers a cold module load. Source: Linux
#: plan L28, §7.
CUDA_DRIVER_PROBE_TIMEOUT_S = 5.0

#: The least video memory GPU speech will try a card with. Turbo's weights
#: are about 1.6 GB in float16; this leaves roughly as much again for the
#: activations, the KV cache and a desktop already on the card, and still
#: admits a 4 GB card (which reports about 3.9 GiB). An estimate, not a
#: measurement: Linux plan A16 measures the real peak (L36).
CUDA_MIN_VRAM_MB = 3500

#: How long a transient accelerator failure (out of video memory: a game
#: holding the card) is believed before the probe runs again. Every other
#: failed verdict stands until its cache key changes. Source: Linux plan D17.
ACCEL_RETRY_AFTER_S = 24 * 3600.0


#: One row per role — all seven, including the one with no number, so the
#: report can print a line for every role and an unbudgeted role says why
#: rather than going missing.
BUDGETS: dict[str, Budget] = {
    STT: Budget(
        role=STT,
        seconds=0.70,
        measures="one transcription pass over fixtures/warmup-3s.wav",
        source="Mac p90 0.66 s — docs/turn-latency-2026-09-06.md §2 row 3. "
               "This is the adaptation threshold (§2.9); NFR-1's 0.6 s "
               "median on NVIDIA is a separate, stricter advertising gate "
               "and is not what the session adapts on.",
    ),
    TTS: Budget(
        role=TTS,
        seconds=1.20,
        measures="time to the first Synthesis chunk yielded",
        source="Mac p90 1.16 s — docs/turn-latency-2026-09-06.md §2 row 9",
    ),
    VAD: Budget(
        role=VAD,
        seconds=0.010,
        measures="one 512-sample (32 ms) frame at 16 kHz",
        samples=100,
        source="design §2.3 — a third of a frame, on the listen thread for "
               "every frame of every session",
    ),
    TURN: Budget(
        role=TURN,
        seconds=0.050,
        measures="one p_finished() call on a (1, 80, 800) feature block",
        source="10 ms warm, 12 ms cold on this Mac — turn_model.py:11-12",
    ),
    ADDRESSING: Budget(
        role=ADDRESSING,
        seconds=0.250,
        measures="one reply() at the classifier's max_tokens",
        source="Mac p90 0.24 s — docs/turn-latency-2026-09-06.md §2 row 2",
    ),
    FINGERPRINT: Budget(
        role=FINGERPRINT,
        seconds=0.150,
        measures="one embed() of a clip at the minimum trusted length",
        source="measured 18-140 ms on this Mac — ears.py:2002",
    ),
    EMBEDDING: Budget(
        role=EMBEDDING,
        seconds=None,
        measures="one encode() of a batch of note texts",
        why_unbudgeted="off the voice path — memory search, not a turn. Its "
                       "own status reports model_downloading while the "
                       "weights arrive (memory/embeddings.py:14-15) and the "
                       "retrieval layers fall back to lexical meanwhile.",
    ),
}


def budget_for(role: str) -> Budget:
    """The budget for a role. An unknown role name refuses (`UnknownRole`)
    rather than returning "no budget" — "this role has no budget" and
    "this is not a role" are different answers, and conflating them lets a
    typo in a candidate table read as a role that costs nothing."""
    return BUDGETS[check_role(role)]
