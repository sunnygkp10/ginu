"""The transport seam: where audio frames come from, where they go.
remote/1 (Phase A). Names two protocols the
code already implicitly has rather than building anything new: `Ears` has
taken an injected `source` since the AEC helper was added, and `Mouth` an
injected `sink` the same way — both built for speaker mode, long before
remote access existed. A remote frame source and a remote playback sink are
a third caller of an existing seam, not new plumbing. This is
rewrite-notes.md's "the interface boundary is the capability, never the
mechanism" applied one level down from the platform seam that note
describes
for why this stops there and does not become that rewrite.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Protocol, runtime_checkable

import numpy as np

if TYPE_CHECKING:
    from .session import VoiceSession


@runtime_checkable
class FrameSource(Protocol):
    """Something `Ears` can capture from instead of the local microphone.

    The contract, not just the shape — these timing assumptions are part of
    the interface, the same way barge-in budget and endpoint latency are
    part of the platform seam's contract:

    - `on_audio` is a settable callback the source calls with each frame:
      16 kHz float32 mono, exactly `CFG.VAD_FRAME` samples.
    - Frames must keep arriving on schedule even when there is nothing to
      say — silence as zeros, never a gap. The audio watchdog reads a
      stalled `on_audio` as a dead capture path and rebuilds it; a source
      that pauses instead of sending silence looks exactly like a crash.
    - `stop()` detaches the source: it only has to stop calling `on_audio`.
      The caller (`Ears.rebind_source`) owns tearing down whatever process
      or connection sits behind it.
    """

    on_audio: Callable[[np.ndarray], None]

    def stop(self) -> None: ...


@runtime_checkable
class PlaybackSink(Protocol):
    """Something `Mouth` can play through instead of the local speaker.

    - `play(block)` takes float32 mono at `CFG.TTS_SAMPLE_RATE` and queues
      it. `Mouth` feeds it in ~100 ms chunks (`_push_chunked`'s pacing), and
      `play` must accept one chunk without blocking longer than that chunk
      lasts — barge-in's kill time is measured against how fast `flush()`
      can take effect, and a `play` that blocks past its chunk stalls the
      interrupt behind it.
    - `flush()` discards anything queued and goes silent immediately — the
      barge-in cut, not a fade.

    `coreaudio_vpio` (`vori/platform/darwin/audio.py`) already satisfies
    both protocols above — `on_audio`, `stop`, `play`, `flush` are exactly
    these members, at exactly these rates. That is asserted structurally in
    `scripts/test_transport_seam.py`, not by inheritance: the Mac's duplex
    unit predates this module and stays the plain class it already is.
    """

    def play(self, block: np.ndarray) -> None: ...

    def flush(self) -> None: ...


@dataclass(frozen=True)
class Transport:
    """The four channels remote-build-plan §6 says a transport carries.

    remote/2. `source`/`sink` are `None` for "the local default" — Ears and
    Mouth already choose between the AEC helper and a plain stream at
    reprobe time, and this record does not freeze that choice, only whether
    something else has taken it over. `text` is where a typed line lands
    (`_on_typed_line` locally; a phone's `text` message, once remote/20
    wires it, is just a second implementation of the same one-argument call).
    `text` is the typed-line DOOR, not the queue behind it: it echoes the
    line and preempts whatever is running before anything is enqueued, so a
    transport cannot accidentally acquire a quieter kind of typing than the
    terminal has.
    `display` names the feed's home — `None` for the local terminal, a
    frame serialiser once remote/18-20 exist. A marker more than a working
    channel until then: nothing in this task reads it.
    """

    source: FrameSource | None
    sink: PlaybackSink | None
    text: Callable[[str], None]
    display: object | None


class LocalTransport(Transport):
    """What the session already runs when nothing remote is adopted.

    remote/2. Not a real alternative implementation — `source`/`sink` stay
    `None` ("the local default") because Ears/Mouth pick between the AEC
    helper and a plain stream themselves, live, at reprobe time; freezing
    that choice here would go stale the moment the room changed under it.
    It exists so `VoiceSession.adopt_transport` has something to recognise:
    asking for *this* is asking to go back to local, which re-measures the
    room (`_reprobe_posture`) rather than replaying a source/sink chosen
    when the object was built.
    """

    def __init__(self, session: "VoiceSession") -> None:
        super().__init__(
            source=None, sink=None,
            text=session._on_typed_line, display=None,
        )
