"""The bundled echo canceller, wrapped once for the two targets that need it.

Design §2.11.9's last paragraph: *"`vori/platform/_apm/` is one wrapper
around one bundled library, used by `windows/audio.py` and
`linux/audio.py`."* This is that wrapper, and nothing else — it owns
loading the component, stating its licence, and adapting its call shape to
the float32 mono blocks the duplex units already hold. It owns no stream,
no device and no policy about when cancellation is on.

**Why a wrapper and not two call sites.** `wasapi_apm` and `pipewire_apm`
run the same algorithm (AEC3) fed the same way — the render block as the
far-end reference, the capture block as the near end, both at the same
rate, in 10 ms chunks. Two call sites would be two places to get the
reference ordering and the stream delay wrong, and the one thing an AEC
gets silently wrong is exactly those two. It is also the module the Linux
implementer imports rather than re-derives: `open()`, `Processor` and
`available()` below are the whole contract between the two targets, and
FR-17's per-target exclusivity is unharmed because it is a property of what
is *installed*, not of what is written (amendment §5.7).

**Nothing here compiles anything, and nothing here downloads anything**
(FR-34, NFR-7). The component arrives prebuilt in the bundle, exactly as
the Mac's Swift helper does; `available()` is where its absence becomes
FR-13's sentence rather than a traceback at the first callback. On a source
checkout with no component present — which is every machine this file is
unit-tested on — `available()` says no with the reason, `wasapi_apm` is
therefore unavailable, and the selector moves on. That is the honest
answer, and it is why this module imports cleanly with no native library
anywhere on the machine.

**Licensing is checked here, at load, not at review time** (FR-36, NFR-6).
`_BINDINGS` names each loadable component with its SPDX identifier, and
`_PERMISSIVE` is the allow-list. A binding whose licence is not on that
list is refused with its name and its licence in the sentence — never
loaded and then mentioned in a manifest afterwards. The repo's standing
rule is that a GPL-family dependency does not ship; this is fail-closed
against that rule rather than a list of things to avoid, so a component
added later without a licence declaration is refused for want of one
instead of admitted for want of a check.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np

from ...capability import Availability

__all__ = ["APMUnavailable", "Binding", "Processor", "BINDINGS",
           "available", "open", "licence_of", "CHUNK_MS", "SUPPORTED_RATES"]


class APMUnavailable(RuntimeError):
    """No usable bundled canceller. Carries the reason a person can act on;
    `available()` is the same answer in `Availability`'s shape, and callers
    above the seam should prefer that one."""


#: AEC3 processes in 10 ms chunks and nothing else — every block handed to
#: `Processor.process_render`/`process_capture` is exactly this long. The
#: duplex units pick their device block size to match rather than buffering
#: around it (`windows/audio.py`'s `_ENGINE_BLOCK`), because a re-chunking
#: layer between the stream and the canceller is one more place for the
#: render reference to drift out of alignment with the capture it has to be
#: subtracted from.
CHUNK_MS = 10

#: The rates the algorithm accepts. Not a preference — a component handed
#: 44.1 kHz refuses, so the caller's engine rate has to be one of these.
SUPPORTED_RATES: tuple[int, ...] = (8_000, 16_000, 32_000, 48_000)

#: SPDX identifiers that may ship inside the installer (NFR-6).
#: The GPL family is absent deliberately and so is the LGPL: "dynamic
#: linking makes LGPL fine" is an argument, and an allow-list is not the
#: place to have one.
_PERMISSIVE: frozenset[str] = frozenset({
    "BSD-3-Clause", "BSD-2-Clause", "Apache-2.0", "MIT", "ISC",
})


@dataclass(frozen=True)
class Binding:
    """One loadable component: the module that holds it, its licence, and
    what it is, in the sentence a refusal prints.

    `spdx` is stated here rather than read from the installed package's
    metadata on purpose. A component that arrives as a bundled artefact has
    no wheel metadata to read at runtime, and a licence gate that only
    works for things installed by `uv` would pass the exact case FR-36
    exists for.
    """

    module: str
    spdx: str
    what: str

    @property
    def permissive(self) -> bool:
        return self.spdx in _PERMISSIVE


#: Tried in order. The first entry is where the release step drops the
#: bundled component (§6.2 builds it; FR-34 forbids building it here), so a
#: shipped installer never falls through to whatever a developer happened
#: to `pip install`. The second is the source-checkout convenience, and it
#: is the one this repo's own machines will ever hit.
BINDINGS: tuple[Binding, ...] = (
    Binding("vori.platform._apm._bundled", "BSD-3-Clause",
            "the AEC3 component built into this bundle at release time"),
    Binding("webrtc_audio_processing", "BSD-3-Clause",
            "the webrtc-audio-processing bindings, if a checkout installed them"),
)


@runtime_checkable
class Processor(Protocol):
    """One open canceller, holding the adaptive filter's state.

    The two calls are ordered and the order is the contract: the far-end
    reference goes in through `process_render` *before* the near-end block
    that may contain its echo goes through `process_capture`. Handing them
    over in the other order, or skipping a render block because playback
    was silent, is what makes an AEC quietly stop cancelling — silence is a
    reference like any other, and the filter needs the timeline unbroken.

    Every block is float32 mono, exactly `rate * CHUNK_MS / 1000` samples.
    """

    rate: int
    frame: int

    def process_render(self, block: np.ndarray) -> None: ...

    def process_capture(self, block: np.ndarray) -> np.ndarray: ...

    def set_stream_delay_ms(self, ms: int) -> None: ...

    def erle_db(self) -> float | None: ...

    def close(self) -> None: ...


def licence_of(module: str) -> str:
    """The declared SPDX for a binding module, or `""`. What the manifest's
    licence list reads (FR-36) — one function, so the gate and the loader
    cannot disagree about what is shipping."""
    for b in BINDINGS:
        if b.module == module:
            return b.spdx
    return ""


def available() -> Availability:
    """Is a permissively licensed canceller loadable on this machine?

    Answers without opening one: `open()` needs a rate and a frame size,
    and the selector asks this question before it has either. A refusal
    names every binding it tried and why each one was not it, because "the
    APM is missing" and "the APM is present under a licence we will not
    ship" are different problems with different owners.
    """
    why: list[str] = []
    for b in BINDINGS:
        if not b.permissive:
            why.append(f"{b.module} is {b.spdx}, which is not on the "
                       f"permissive allow-list and cannot ship")
            continue
        try:
            importlib.import_module(b.module)
        except Exception as e:
            # Not just `ImportError` (graceful-failure audit G8, "the
            # narrow gap"): a compiled binding whose shared library fails
            # to load raises whatever the platform loader raises —
            # `OSError` for a missing or wrong-architecture DLL is the
            # common one — and that used to escape this function (and, from
            # here, `_start_aec`) instead of being named as just another
            # binding that isn't usable here.
            why.append(f"{b.module} is not present ({e.msg if hasattr(e, 'msg') else e})")
            continue
        return Availability.yes()
    return Availability.no(
        "no bundled echo canceller: " + "; ".join(why),
        hint="the AEC3 component is built into the bundle at release time "
             "and is never compiled or downloaded at run time (FR-34)")


#: The one suppression strength this wrapper will ask for. The bundled
#: component exposes `enable_ns` as a boolean only, so the level is not a
#: Python-side argument: `native/aec3/vori_aec3.cc` pins
#: `noise_suppression.level` to `kModerate` when it is on. High and very
#: high are refused on purpose — they start eating the quiet ends of
#: words, which is the signal the VAD and turn-taking read.
NS_LEVEL = "moderate"


def open(rate: int, frame: int, noise_suppression: bool = False) -> Processor:
    """Load the component and open one canceller, or refuse with the reason.

    `frame` is passed rather than derived so the caller's own block size is
    the thing that gets checked: a duplex unit whose device block is not a
    10 ms chunk at `rate` is a unit that would have to re-chunk around the
    canceller, and that is refused here rather than papered over with a
    buffer whose delay nobody accounted for.

    `noise_suppression` asks for AEC3's suppressor at `NS_LEVEL`. It is a
    request, not a requirement: if the component refuses to build with it,
    that is logged and the canceller opens without it (never a crash, never
    a lost canceller over a nicety). The Windows target asks; the Linux one
    does not, because nothing has measured it there.
    """
    if rate not in SUPPORTED_RATES:
        raise APMUnavailable(
            f"AEC3 runs at {', '.join(str(r) for r in SUPPORTED_RATES)} Hz; "
            f"{rate} Hz was asked for")
    expected = rate * CHUNK_MS // 1000
    if frame != expected:
        raise APMUnavailable(
            f"AEC3 processes {CHUNK_MS} ms chunks — {expected} samples at "
            f"{rate} Hz, not {frame}")

    ok = available()
    if not ok:
        raise APMUnavailable(ok.reason)
    for b in BINDINGS:
        if not b.permissive:
            continue
        try:
            module = importlib.import_module(b.module)
        except ImportError:
            continue
        if noise_suppression:
            try:
                return _Adapter(module, rate, frame, noise_suppression=True)
            except Exception as e:
                from ... import ui
                ui.event(ui.KIND_NOTICE,
                         f"  [apm] noise suppression ({NS_LEVEL}) did not "
                         f"initialise ({type(e).__name__}: {e}); running AEC3 "
                         f"without it", ui.DEBUG)
        return _Adapter(module, rate, frame)
    raise APMUnavailable(available().reason)


class _Adapter:
    """float32 blocks in, float32 blocks out, over a binding that speaks
    int16 bytes.

    The WebRTC APM's public shape is `process_reverse_stream(bytes) ->
    bytes` on interleaved int16 — that is what the algorithm was written
    against and what every binding of it exposes. Everything above this
    seam is float32 mono (`vori/transport.py`'s frame contract), so the
    conversion happens here, once, rather than in each target's callback.

    The round trip is lossy by exactly one quantisation step and that is
    accepted: the alternative is a float API no binding offers, and a
    16-bit floor sits far below a room's own noise floor — the same
    argument `self_check`'s `1e-6` silence threshold already rests on.
    """

    def __init__(self, module, rate: int, frame: int,
                 noise_suppression: bool = False):
        self.rate = rate
        self.frame = frame
        self._module = module
        # `aec_type=3` is AEC3, the algorithm §2.11.9 names. AGC stays off:
        # the capture path has its own gain stage. Noise suppression is
        # opt-in per target (`noise_suppression`, moderate — see
        # `NS_LEVEL`). The Mac's VoiceProcessingIO suppresses noise in
        # hardware, so the signal the VAD and `rhythm.py` were tuned on is
        # already a *suppressed* one; Windows with NS off feeds them a
        # noisier signal than they ever saw. Moderate brings it back
        # toward the Mac's without the speech damage of the stronger levels.
        self.noise_suppression = noise_suppression
        self._apm = module.AudioProcessingModule(aec_type=3,
                                                 enable_ns=noise_suppression,
                                                 enable_agc=False, enable_vad=False)
        self._apm.set_stream_format(rate, 1, rate, 1)
        self._apm.set_reverse_stream_format(rate, 1)
        self._delay_ms = 0
        self._render_rms = 0.0
        self._capture_rms = 0.0

    def process_render(self, block: np.ndarray) -> None:
        self._render_rms = _rms(block)
        self._apm.process_reverse_stream(_to_bytes(block, self.frame))

    def process_capture(self, block: np.ndarray) -> np.ndarray:
        self._apm.set_stream_delay_ms(self._delay_ms)
        out = self._apm.process_stream(_to_bytes(block, self.frame))
        cleaned = np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0
        self._capture_rms = _rms(cleaned)
        return cleaned

    def set_stream_delay_ms(self, ms: int) -> None:
        # Clamped, not trusted. PortAudio reports a latency that on some
        # WASAPI drivers is a stated capability rather than a measurement,
        # and AEC3 handed a wildly wrong delay searches for the echo in the
        # wrong place and converges on nothing. The band is AEC3's own
        # working range; a number outside it is more likely a bad reading
        # than a real 2-second device.
        self._delay_ms = int(max(0, min(500, ms)))

    def erle_db(self) -> float | None:
        """What the last chunk pair says about the filter, or None.

        Deliberately the *wrapper's* own ratio rather than the APM's
        internal `echo_return_loss_enhancement` statistic: bindings differ
        in whether they expose it at all, and a number that is present on
        one component and absent on another would make
        `Cancellation.erle_db` mean two things. This one means the same
        thing on every binding — how far the cleaned capture sits below the
        reference that was played into it — and it is only ever read
        alongside `self_check`'s own measurement, which is the one that
        decides.
        """
        if self._render_rms <= 1e-6:
            return None
        return float(-20.0 * np.log10(max(self._capture_rms, 1e-9)
                                      / self._render_rms))

    def close(self) -> None:
        self._apm = None


def _to_bytes(block: np.ndarray, frame: int) -> bytes:
    if len(block) != frame:
        raise APMUnavailable(
            f"AEC3 was handed {len(block)} samples where its chunk is {frame}")
    clipped = np.clip(block, -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16).tobytes()


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x.astype(np.float64))))) if len(x) else 0.0
