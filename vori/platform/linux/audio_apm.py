"""`pipewire_apm` — the bundled AEC3, on a stream nothing else has processed.

The second Linux candidate (§2.11.9, `select.CANDIDATES`), and the one that
does not depend on what the user's session happens to have loaded. It opens
the same duplex stream `linux/audio.py` describes, pinned to the **physical**
device pair — or straight over ALSA where there is no sound server at all —
and runs the bundled WebRTC APM's AEC3 inside the audio callback, fed the
render block as its far-end reference.

**Not both, and "not asking for the canceller" is not enough.** §2.11.9 is
explicit: *"Deliberately not both: two cancellers in series is a distortion
source, not a belt and braces."* On Windows that is satisfied by asking for a
raw stream. On Linux it is not, because `module-echo-cancel` publishes a
virtual source and the user's session may well have made it the **default** —
so "open the default device" *is* "open the canceller", and AEC3 would spend
the session adapting against a signal another AEC3 had already altered. The
usual result is not double cancellation but a pumping, half-suppressed near
end that measures fine and sounds wrong. `audio.apm_route` therefore walks
the default pair, replaces any cancelling node with the master behind it, and
**refuses with a sentence where the server will not say what a virtual node
wraps** rather than stacking. That refusal costs this candidate on a machine
whose server is uninformative — on which `pipewire_echocancel` is available
by construction, because the node it needs is the one that caused the
refusal.

**Why it is second, when it is the more predictable of the two.** Ordering is
availability, not quality (§2.11.9): where the user's session already cancels
it costs us no CPU and no shipped component, so it is tried first. This one
is the floor — the candidate that works the same on every machine, including
the ALSA-only ones — and it is the reason a Linux release can promise speaker
mode at all without knowing what the user's audio stack looks like.

**It is absent, loudly, when the component is not in the tree.** FR-34 says
no bundle compiles or downloads its audio implementation, so `platform/_apm`
loads a prebuilt AEC3 and refuses with a sentence when there is none. That
refusal arrives here as `available()` saying no, which is the honest state of
a source checkout and of any bundle whose release step did not run — not a
crash at the first callback, and never a stream that quietly cancels nothing
while the report says AEC3 is live.
"""
from __future__ import annotations

import sys

from ...capability import Availability
from .. import _apm
from .. import services as S
from .._sounddevice import import_sounddevice
from .audio import (ENGINE_BLOCK, ENGINE_RATE, PipeWireDuplex,
                    PipeWireUnavailable, Route, apm_route, chosen_pair,
                    real_pactl)

id = "pipewire_apm"
service = S.AUDIO


def available() -> Availability:
    """Linux, a loadable PortAudio, a routable stream, and a bundled AEC3.

    All four are asked here rather than at `build()` so that the one a
    machine is actually missing is the sentence the report prints.

    The order matters and is not alphabetical. The routing question comes
    before `_apm.available()` because it is the machine's own configuration
    and the user can act on it in one command; the component question comes
    last because on a source checkout — which is every machine in this
    project today — it is the answer, and burying it under a routing
    refusal would make a normal development tree look misconfigured.

    Note what is **not** asked: `pactl`. A machine with neither PipeWire nor
    PulseAudio is not unavailable here, it is the plain ALSA path T4.6's
    text names, and `apm_route` answers `None` for it.
    """
    if sys.platform != "linux":
        return Availability.no(
            f"linux.audio_apm only runs on Linux (this is {sys.platform})")
    try:
        import_sounddevice()
    except Exception as e:
        return Availability.no(f"PortAudio is not loadable: {e!r}")
    try:
        apm_route(real_pactl(), *chosen_pair())
    except PipeWireUnavailable as e:
        return Availability.no(str(e))
    except Exception as e:
        return Availability.no(
            f"this machine's sound server could not be asked what it "
            f"publishes: {e!r}")
    return _apm.available()


def build() -> "pipewire_apm":
    dev = pipewire_apm()
    dev.start()
    return dev


class pipewire_apm(PipeWireDuplex):
    """Mic in and speaker out, cancelled by AEC3 in this process."""

    id = id
    #: No route is the ALSA path, not a failure: `apm_route` answers `None`
    #: on a machine with no sound server and the stream opens on PortAudio's
    #: own default.
    _requires_route = False
    #: The canceller is a filter of ours, so bypass is skipping it — no
    #: reopen, and none of `pipewire_echocancel`'s "the master must be
    #: identifiable" caveat applies. §2.11.8's "the WebRTC APM is a filter we
    #: run ourselves and can skip", exactly.
    _reopen_to_bypass = False

    def _discover(self) -> tuple[Route | None, Route | None]:
        # One route, used bypassed or not: `_reopen_to_bypass` is False, so
        # `_route_while_bypassed()` never reaches the second element.
        route = apm_route(self._pactl, *chosen_pair())
        return route, route

    def _refuse_side(self, chosen: str, asked: str, kind: str) -> str:
        return (f"{asked!r} was asked for as the {kind}, but {self.id} is "
                f"pinned to {chosen!r} — this candidate runs its own AEC3 and "
                f"opening a different node could put a second canceller in "
                f"series with it (§2.11.9). Refusing (ADR 0035)")

    def _open_aec(self) -> None:
        """Open AEC3 against the stream that was just opened.

        The block-size assertion is `_apm.open`'s and is left to it on
        purpose: this is the seam where a future change to `ENGINE_BLOCK`
        must fail loudly rather than quietly re-chunk, and the check living
        in the shared wrapper is what let Linux inherit it rather than
        re-derive it.

        `set_stream_delay_ms` is where PortAudio's measured latency earns its
        keep. AEC3 searches for the echo within a window around the delay it
        is told; handed nothing it assumes zero, and on a sound-server path
        with 40 ms of buffering in each direction it then adapts against a
        reference that is 80 ms early and converges on very little. The
        figure is larger here than on Windows more often than not — a
        PipeWire graph adds its own quantum on top of the device's — which is
        the argument for reading it rather than assuming it.
        """
        here, there = self._stream_latency()
        self._aec = _apm.open(ENGINE_RATE, ENGINE_BLOCK)
        self._aec.set_stream_delay_ms(int(round((here + there) * 1000.0)))

    def _why_not_cancelling(self) -> str:
        return ("AEC3 is running but is not subtracting what the microphone "
                "hears, which means the reference it is being fed is not what "
                "the speaker is playing — check that this stream is on the "
                "physical devices rather than a virtual node something else "
                "is mixing into, and that the sink it renders to is the one "
                "the microphone can actually hear")
