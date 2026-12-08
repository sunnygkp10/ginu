"""`wasapi_comms` — let Windows cancel, then check whether it did.

The first of the two Windows audio candidates (§2.11.9, `select.CANDIDATES`).
It opens the duplex stream described in `windows/audio.py` with the
**communications** stream category, which is the condition under which
Windows engages a driver-supplied AEC audio-processing object where one
exists. If the machine's driver provides one, this is "Windows uses the
Windows one" and the OS does the work on hardware we did not have to ship.

**It is first because of availability, not quality** (§2.11.9). Windows echo
cancellation comes from the driver vendor, not from Microsoft, so a large
share of machines have none at all — and on those machines this stream opens
perfectly well and cancels nothing. That is not a failure mode to guard
against, it is the expected outcome on a laptop with a generic HD Audio
driver, and it is exactly the pass-through state FR-29's self-check exists to
catch. `verify()` failing here is this candidate working correctly: the
selector moves on to `wasapi_apm`, which brings its own canceller.

**What this module is allowed to claim.** Only what `self_check` measured.
`AudioCapabilities.cancels` is `True` because cancellation is in this unit's
remit — it is the thing the category asks for — and `cancellation()` is where
the live verdict lives, `unverified` until the probe has run and `inactive`
with the measurement when it came back pass-through. Nothing here reads a
driver capability flag and reports it as cancellation; there is no such flag
to read, and a reported capability that was never measured is the failure the
whole self-check discipline exists to prevent.
"""
from __future__ import annotations

import sys

from ...capability import Availability
from .. import services as S
from .._sounddevice import import_sounddevice
from .audio import (CATEGORY_COMMUNICATIONS, OPTION_NONE, WasapiDuplex,
                    WasapiUnavailable)

id = "wasapi_comms"
service = S.AUDIO


def available() -> Availability:
    """Windows, with a PortAudio that can name a stream category.

    The category check is the load-bearing one and it is done here rather
    than at `build()` so the report carries FR-13's sentence: a PortAudio
    too old to carry `streamCategory` cannot ask for the communications
    path at all, which makes this candidate a stream that would silently be
    something else. Better to be unavailable with the reason and let
    `wasapi_apm` run.
    """
    if sys.platform != "win32":
        return Availability.no(
            f"windows.audio_comms only runs on Windows (this is {sys.platform})")
    try:
        sd = import_sounddevice()
    except Exception as e:
        return Availability.no(f"PortAudio is not loadable: {e!r}")
    try:
        from .audio import stream_info
        stream_info(sd, CATEGORY_COMMUNICATIONS, OPTION_NONE)
    except WasapiUnavailable as e:
        return Availability.no(str(e))
    except Exception as e:
        return Availability.no(f"the WASAPI stream category is unreachable: {e!r}")
    return Availability.yes()


def build() -> "wasapi_comms":
    """Construct the unit and open it.

    Audio is the one service whose `build()` touches hardware: the selector
    calls `verify()` on what comes back, and a unit with no open stream has
    nothing to self-check.
    """
    dev = wasapi_comms()
    dev.start()
    return dev


class wasapi_comms(WasapiDuplex):
    """Mic in and speaker out through the communications category."""

    id = id
    _category = CATEGORY_COMMUNICATIONS
    _option = OPTION_NONE
    #: The OS effect is a property of the open stream — there is no switch
    #: to throw — so `bypassed()` reopens asking for raw mode.
    _reopen_to_bypass = True

    def _why_not_cancelling(self) -> str:
        return ("this machine's audio driver supplies no echo-cancellation "
                "audio-processing object for the communications category, so "
                "the stream carries the microphone unprocessed")
