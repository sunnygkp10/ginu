"""`pipewire_echocancel` — let the user's own session cancel, then check it.

The first of the two Linux audio candidates (§2.11.9, `select.CANDIDATES`).
It opens the duplex stream described in `linux/audio.py` pinned to the
virtual source/sink pair that `module-echo-cancel` publishes — PulseAudio's
module, or PipeWire's `libpipewire-module-echo-cancel`, whose backend is
WebRTC's own AEC3, the same algorithm this design already bundles. Where the
user's session has it loaded, this is "Linux uses Linux's own echo-cancel"
and the work happens in a process we did not have to ship.

**It is first because of availability, not quality** (§2.11.9). That ordering
is the same trade Windows makes with driver AEC, and the availability gap is
the same shape: *most distributions carry `module-echo-cancel` but do not
load it by default*. On such a machine there is simply no cancelling node to
open, `available()` says so with the command that would load one, and the
selector moves on to `pipewire_apm` — which is this candidate working
correctly, not failing. The row's own done condition is that sentence: *"a
machine with `module-echo-cancel` unloaded falls through to `pipewire_apm`
rather than declaring absence."*

**Loaded is not the same as cancelling, and only `self_check` tells them
apart.** `module-echo-cancel` wraps a *master* pair chosen when it was
loaded. If that master is no longer the device the user is on — headphones
arrived, a USB interface was plugged in, the default moved — the module keeps
publishing a virtual pair that passes audio through untouched. That is
exactly FR-29's pass-through state, it is far more reachable here than a
driver AEC silently missing on Windows, and it is why `verify()` measures
rather than reading the module list and believing it.

**What this module is allowed to claim.** Only what `self_check` measured.
`AudioCapabilities.cancels` is `True` because cancellation is in this unit's
remit — it is the thing the virtual node exists for — and `cancellation()` is
where the live verdict lives, `unverified` until the probe has run and
`inactive` with the measurement when it came back pass-through. Nothing here
reads the module list and reports it as cancellation.

**`can_bypass` is the one honest `False` in this design**, and it is decided
here. §2.11.8's coupling probe needs the canceller out of the path, which on
Linux means reopening on the master devices behind the virtual ones — so it
needs to know what those are. Where the server states it (PulseAudio's
`device.master_device`, or a `source_master=`/`sink_master=` argument the
user typed) the bypass is not a request that might be ignored the way
`eStreamOptionRaw` is on Windows: it is a different device, provably. Where
the server states nothing, this declares `can_bypass = False` and
`coupling.measure` refuses with a reason rather than reading a cancelled room
as an uncoupled one.
"""
from __future__ import annotations

import sys

from ...capability import Availability
from .. import services as S
from .._sounddevice import import_sounddevice
from .audio import (PipeWireDuplex, PipeWireUnavailable, Route,
                    echo_cancel_master, echo_cancel_route, real_pactl)

id = "pipewire_echocancel"
service = S.AUDIO


def available() -> Availability:
    """Linux, a loadable PortAudio, and a session with a cancelling node.

    All three are asked here rather than at `build()` so that the one a
    machine is actually missing is the sentence the report prints. "This
    session has no module-echo-cancel loaded" and "this Linux has no
    PortAudio" are different problems with different owners, and only one of
    them is something the user can do anything about in one command.

    Every Linux-specific import and every `pactl` call is inside this
    function. `select.py`'s docstring makes that the rule for every
    implementation module, and the reason is `capability.import_implementation`:
    a module that raises on import is classified as a **broken build**, not
    as an honest absence, and this file is imported on Macs by the offline
    suite every time it runs.
    """
    if sys.platform != "linux":
        return Availability.no(
            f"linux.audio_echocancel only runs on Linux (this is {sys.platform})")
    try:
        import_sounddevice()
    except Exception as e:
        return Availability.no(f"PortAudio is not loadable: {e!r}")
    try:
        echo_cancel_route(real_pactl())
    except PipeWireUnavailable as e:
        return Availability.no(str(e))
    except Exception as e:
        return Availability.no(
            f"this machine's sound server could not be asked what it "
            f"publishes: {e!r}")
    # No hint on the way through: `Availability.hint` is the remedy a
    # surface offers, and there is nothing to remedy here. Which node was
    # chosen is `opened()`'s answer and `Route.why`'s, both of which the
    # report already prints.
    return Availability.yes()


def build() -> "pipewire_echocancel":
    """Construct the unit and open it.

    Audio is the one service whose `build()` touches hardware: the selector
    calls `verify()` on what comes back, and a unit with no open stream has
    nothing to self-check.
    """
    dev = pipewire_echocancel()
    dev.start()
    return dev


class pipewire_echocancel(PipeWireDuplex):
    """Mic in and speaker out through the session's own echo-cancel nodes."""

    id = id
    #: There is no sensible stream to open without the virtual pair: opening
    #: the physical device instead would be `pipewire_apm` without its
    #: canceller, which is a session that interrupts itself.
    _requires_route = True
    #: The canceller is a node in someone else's graph — there is no switch
    #: to throw — so `bypassed()` reopens on the masters behind it.
    _reopen_to_bypass = True

    def _discover(self) -> tuple[Route | None, Route | None]:
        return echo_cancel_route(self._pactl), echo_cancel_master(self._pactl)

    def _refuse_side(self, chosen: str, asked: str, kind: str) -> str:
        return (f"{asked!r} was asked for as the {kind}, but {self.id} exists "
                f"to run on this session's echo-cancel node {chosen!r} — "
                f"opening the device that was named would take cancellation "
                f"out of the path while still reporting this candidate as "
                f"live. Refusing (ADR 0035); pipewire_apm is the candidate "
                f"that opens a physical device")

    def _why_not_cancelling(self) -> str:
        source = self._route.source if self._route else "the echo-cancel node"
        return (f"this stream is pinned to {source}, so module-echo-cancel is "
                f"in the path and is not subtracting what the microphone "
                f"hears — the usual cause is that the module was loaded "
                f"against a different master than the devices now in use "
                f"(check `source_master=`/`sink_master=` against `pactl "
                f"get-default-source`/`get-default-sink`)")
