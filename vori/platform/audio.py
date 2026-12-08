"""The eighth service's Protocol: one duplex audio unit, capture and
playback and echo cancellation together.

Design §2.11.1, T2.5. This is not declared in `services.py` alongside the
other seven — `services.py:18-25` says why: it is the only service on the
conversation's hot path, it carries six types rather than one, and its
frame contract is inherited verbatim from `vori/transport.py` rather than
invented here. It is still a service like the rest — `AUDIO` has a row in
`services.SERVICES`, `select.py` chooses an implementation for it the same
way, and it is reported the same way.

**Why one duplex unit and not "a canceller" (FR-24).** A canceller
subtracts the echo by referencing what it is itself rendering
(`vori/platform/darwin/audio.py`), so a capture-only interface fed from
a separate
playback path has nothing to subtract against. One duplex unit is the only
shape all three targets — `coreaudio_vpio`, `wasapi_comms`/`wasapi_apm`,
`pipewire_echocancel`/`pipewire_apm` — can implement. It is also the shape
`darwin/audio.py`'s `coreaudio_vpio` already has: its own docstring calls it "a
drop-in replacement for the sounddevice input stream + output stream
pair."

**`AudioDevice` is `FrameSource` and `PlaybackSink`, structurally, and
something more.** `on_audio`/`stop()` and `play()`/`flush()` are exactly
`vori/transport.py`'s two protocols — an `AudioDevice` is a transport,
which is what lets `VoiceSession.adopt_transport` read `t.source is None`
as "use the selected `AudioDevice`" without `Ears`/`Mouth` ever knowing
which implementation that is (§2.11.2). The frame contract that binds both
is `transport.py:26-46`/`:49-70`'s, restated at §2.11.3 only because three
native implementations are now held to it for the first time: capture is
16 kHz float32 mono, exactly `CFG.VAD_FRAME` (512) samples per callback,
silence as zeros and never a gap; playback is float32 mono at
`CFG.TTS_SAMPLE_RATE`, a ~100 ms chunk accepted without blocking longer
than that chunk lasts.

**`CFG.TTS_SAMPLE_RATE`'s contract citation lives here now (§2.2, moved
from `vori/browser_audio.py:37`).** `AudioCapabilities.playback_rate`
below is where it is stated: this is the constant every sink cuts frames
at, a backend whose native rate differs is refused at selection rather
than resampled, and there is no second rate anywhere in this design. A
second copy of that sentence elsewhere would be a second contract waiting
to drift from this one.

The rest of the interface is what a duplex unit is that a plain
`FrameSource`/`PlaybackSink` is not: `start`/`opened` name the device pair
without resolving it (`DeviceChanges` owns resolution, §2.11.7);
`cancellation` reports the live verdict, including `inactive (remote sink
adopted)` once a transport has taken the sink (§2.11.2); `self_check`
answers §2.11.5's three states — frames arriving, not digital silence,
actually cancelling — the same three the Mac's `self_check` already
catches; `bypassed()` is the context manager the coupling probe runs
inside, because a working canceller's job is to make a coupled room read
as uncoupled (§2.11.8); `latency` reports capture and playback-queue
latency for §2.12.

No implementation here. `coreaudio_vpio` (`darwin/audio.py`, T2.6), `wasapi_comms`/
`wasapi_apm` and `pipewire_echocancel`/`pipewire_apm` (§2.11.9) each land
in their own target's `vori/platform/<os>/audio.py`.

Imports nothing from `vori` beyond the standard library, and nothing
OS-specific — same rule as `vori/capability.py` and
`vori/platform/services.py`, for the same reason: this module must stay
importable on a machine with no audio stack built yet.
"""
from __future__ import annotations

import contextlib
import threading
import time
from dataclasses import dataclass
from typing import Callable, ContextManager, Iterator, Protocol, runtime_checkable

import numpy as np

__all__ = [
    "DeviceId", "Cancellation", "AudioCapabilities", "AudioLatency",
    "AudioDevice", "FALLBACK_MESSAGE", "NO_LOCAL_AUDIO_REASON",
    "STARTUP_DEADLINE_S", "deadline", "time_left",
]

#: One budget for the whole "testing the speakers" stage. Every wait inside it
#: was bounded, and the bounds multiplied: 2 builds × 3 helper launches × a 15
#: s wait came to 124 s. A healthy built-in start takes 3–4 s; this leaves
#: room for one dead Bluetooth graph, the fallback to the built-in output,
#: and its self-check.
STARTUP_DEADLINE_S = 20.0

_deadline = threading.local()


@contextlib.contextmanager
def deadline(seconds: float) -> Iterator[None]:
    """Bound every audio wait on this thread for the duration.

    Per thread, because the stage runs on the session's start thread and a
    mid-session device change on another thread must not inherit a budget
    that was never meant for it. Nested calls keep the earlier expiry.
    Implementations read it through `time_left()`.
    """
    previous = getattr(_deadline, "at", None)
    at = time.monotonic() + seconds
    _deadline.at = at if previous is None else min(previous, at)
    try:
        yield
    finally:
        _deadline.at = previous


def time_left() -> float | None:
    """Seconds left on this thread's `deadline()`, or None outside one.
    May be negative: the budget is spent."""
    at = getattr(_deadline, "at", None)
    return None if at is None else at - time.monotonic()

#: §2.11.5's declared fallback (FR-29, FR-30, NFR-8, T2.9) — the one
#: sentence every caller uses when no candidate could be verified, so the
#: startup report, `MachineSlice.audio_health` and the Settings row all
#: say the same thing rather than three paraphrases drifting apart. Named
#: here, once, because `session._start_aec` is not the only caller a
#: future implementation (§2.11.9's Windows/Linux candidates) will need
#: it from.
FALLBACK_MESSAGE = (
    "speaker mode unavailable — echo cancellation could not be verified "
    "on this machine; use earphones, or open Settings › Audio for what "
    "was tried"
)

#: `CFG.LOCAL_AUDIO = False`'s declared reason — a fact about how this machine
#: was provisioned, not a failed candidate. Deliberately a different sentence
#: from `FALLBACK_MESSAGE`: that one is a remedy for a laptop whose AEC
#: candidate lost ("use earphones"), which is Mac-shaped advice with no meaning
#: on a box that was never going to have audio hardware.
#: `platform.select.choose("audio")`, `session._start_aec` and the startup
#: report all read this same sentence rather than each paraphrasing "there is
#: no local audio here" on their own.
NO_LOCAL_AUDIO_REASON = (
    "no local audio on this machine (VORI_LOCAL_AUDIO=0) — audio arrives "
    "from a paired browser or phone"
)

#: Opaque, from `DeviceChanges` — never a PortAudio index (ADR 0035). An id
#: that fails to resolve refuses rather than defaulting to whatever holds
#: the slot next (§2.11.7's AirPods-left incident is what a name instead of
#: an id costs).
DeviceId = str


@dataclass(frozen=True)
class Cancellation:
    """The live verdict from `AudioDevice.cancellation()`.

    `state` is one of `"active"`, `"inactive"`, `"unverified"`, `"absent"`.
    `reason` is populated whenever `state` is not `"active"` — including the
    §2.11.2 case where a transport has taken the sink and the local unit's
    verdict about what the microphone hears is no longer meaningful
    (`"inactive (remote sink adopted)"`). `erle_db` is the echo return loss
    enhancement measured at the last `self_check`, when the implementation
    can measure one; `None` where it can only say active/inactive without a
    number.
    """

    state: str
    reason: str = ""
    erle_db: float | None = None

    def __str__(self) -> str:
        """The four states as one line (T2.9): `active`, `inactive
        (<reason>)`, `unverified`, `absent: <reason>` — the last in
        `capability.Absent.__str__`'s own format, because it is the same
        shape of fact. This is the string `machinepen.note_audio_health`,
        the startup report and the Settings row all write and show; never
        a boolean, and never a bare state a reader has to go pair with
        `.reason` themselves."""
        if self.state == "absent":
            return f"{self.state}: {self.reason}" if self.reason else self.state
        if self.reason:
            return f"{self.state} ({self.reason})"
        return self.state


@dataclass(frozen=True)
class AudioCapabilities:
    """What this duplex unit can and cannot do — declared, not discovered
    at the call site (FR-26).

    `duplex` is here to be explicit even though a non-duplex candidate is
    refused at selection (§2.11.1's own note). `cancels`/`can_bypass` gate
    whether `bypassed()`'s coupling probe can run at all (§2.11.8): an
    implementation that cannot turn its canceller off sets `can_bypass =
    False` and the probe refuses with a stated reason rather than measuring
    a wrong answer with confidence.

    **`captures_while_bypassed` is the half `can_bypass` never said**, and
    every `0.0000 → 0.0000` line in `~/.vori/coupling.json` is what its
    absence cost. `coreaudio_vpio.bypassed()` implements the bypass by
    stopping the helper process — which is honestly a bypass, so
    `can_bypass` was true — and that process is the unit's only route in
    *both* directions, so inside the bypass there is no playback and no
    capture. The probe made no sound, heard no room, and wrote down a
    confident verdict about it, every launch, from the day the seam landed.
    `coupling.measure()` reads this and takes its own route — plain OS
    streams, with the canceller demonstrably not in the path because the
    unit holding it is stopped — rather than measuring through a unit that
    has just told it it is deaf. False is not a defect to fix in the
    implementation; it is a fact about how a bypass that stops a process
    works, declared where the one caller that cares can read it (FR-26:
    declared, not discovered at the call site).

    `half_duplex_while_rendering` tells the
    watchdog whether capture is expected to stop during playback, so a
    half-duplex unit doesn't get its capture path torn down and rebuilt
    every time vori speaks (§2.11.4) — no implementation in this design
    declares it true yet, but the field exists so a driver path that does
    is a declared fact rather than a watchdog false alarm found in the
    field.

    `capture_rate`/`capture_frame` and `playback_rate` are the two halves
    of the frame contract inherited from `vori/transport.py` (§2.11.3).
    **`playback_rate`'s default is `CFG.TTS_SAMPLE_RATE`'s contract
    citation, moved here from `vori/browser_audio.py:37` (§2.2) and not
    duplicated anywhere else**: this is the constant every sink — this one
    and `BrowserSink` alike — cuts frames at, a backend whose native rate
    differs is refused at selection rather than resampled, and there is no
    second rate anywhere in this design.
    """

    duplex: bool
    cancels: bool
    can_bypass: bool
    half_duplex_while_rendering: bool
    #: Default True because it is what an implementation whose bypass only
    #: switches the canceller off would report, and that is the shape the
    #: interface describes. `coreaudio_vpio` sets it False and says why.
    captures_while_bypassed: bool = True
    capture_rate: int = 16_000
    capture_frame: int = 512        # CFG.VAD_FRAME
    playback_rate: int = 24_000     # CFG.TTS_SAMPLE_RATE — see docstring above


@dataclass(frozen=True)
class AudioLatency:
    """What `AudioDevice.latency()` reports for §2.12's budget.

    `capture_ms` is the delay between a sound at the microphone and its
    frame reaching `on_audio`; `playback_queue_ms` is how much queued audio
    `flush()` has to discard to go silent immediately — the number
    barge-in's kill time is measured against (`transport.py`'s
    `PlaybackSink` docstring).
    """

    capture_ms: float
    playback_queue_ms: float


@runtime_checkable
class AudioDevice(Protocol):
    """One duplex unit: capture, playback, echo cancellation, self-checked.

    §2.11.1, verbatim. The first two pairs of members are `FrameSource` and
    `PlaybackSink` (`vori/transport.py`) structurally — asserted by
    `scripts/test_transport_seam.py`, the same way `coreaudio_vpio` already is
    (`transport.py:60-66`) — and every `AudioDevice` implementation must
    pass those same assertions (FR-25). The rest is what a duplex unit is
    that a plain transport is not; see the module docstring for what each
    one is for.
    """

    id: str                         # "coreaudio_vpio" | "wasapi_comms" | …
    capabilities: AudioCapabilities

    # -- FrameSource, structurally (vori/transport.py) --
    on_audio: Callable[[np.ndarray], None]

    def stop(self) -> None: ...

    # -- PlaybackSink, structurally --
    def play(self, block: np.ndarray) -> None: ...

    def flush(self) -> None: ...

    # -- what is new, and why it is here rather than above the seam --
    def start(self, input: DeviceId | None, output: DeviceId | None) -> None: ...

    def opened(self) -> tuple[DeviceId, DeviceId]: ...

    def cancellation(self) -> Cancellation: ...

    # FR-27, T2.9 — beyond §2.11.1's original verbatim list. The session is
    # the only thing that knows whether a transport currently owns the
    # sink (`VoiceSession._bind_audio`, the single writer of
    # `_active_transport`), so it has to tell this unit rather than this
    # unit inferring it; every implementation must honour it the same way
    # `coreaudio_vpio` does, because a remote sink is not a platform-
    # specific fact.
    def note_sink_adopted(self, adopted: bool) -> None: ...

    def self_check(self, seconds: float = 1.2) -> tuple[bool, str]: ...

    def bypassed(self) -> ContextManager[None]: ...

    def latency(self) -> AudioLatency: ...   # capture_ms, playback_queue_ms
