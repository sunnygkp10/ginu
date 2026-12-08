"""`wasapi_apm` — the bundled AEC3, on a stream the OS is told not to touch.

The second Windows candidate (§2.11.9, `select.CANDIDATES`), and the one that
does not depend on what the machine's driver vendor shipped. It opens the
same duplex stream `windows/audio.py` describes, but in the default category
with `eStreamOptionRaw` **so the OS effect is deliberately not in the path**,
and runs the bundled WebRTC APM's AEC3 inside the audio callback, fed the
render block as its far-end reference.

**Raw on purpose, and not both.** §2.11.9 is explicit: *"Deliberately not
both: two cancellers in series is a distortion source, not a belt and
braces."* An OS canceller and AEC3 stacked would each be adapting against a
signal the other has already altered, and the usual result is not double
cancellation but a pumping, half-suppressed near end that measures fine and
sounds wrong. So this candidate asks Windows to stand down and takes
responsibility for the whole job.

**Why it is second, when it is the more predictable of the two.** Ordering is
availability, not quality (§2.11.9): where a driver AEC exists it costs us no
CPU and no shipped component, so it is tried first. This one is the floor —
the candidate that works the same on every machine — and it is the reason a
Windows release can promise speaker mode at all without knowing what hardware
it lands on.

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
from .. import services as S
from .. import _apm
from .._sounddevice import import_sounddevice
from .audio import (CATEGORY_OTHER, ENGINE_BLOCK, ENGINE_RATE, OPTION_RAW,
                    WasapiDuplex, WasapiUnavailable)

id = "wasapi_apm"
service = S.AUDIO


def available() -> Availability:
    """Windows, PortAudio with a nameable stream option, and a bundled AEC3.

    All three are asked here rather than at `build()` so that the one a
    machine is actually missing is the sentence the report prints. "No
    canceller shipped in this build" and "this Windows has no PortAudio" are
    different problems with different owners, and only one of them is
    something the user can do anything about.
    """
    if sys.platform != "win32":
        return Availability.no(
            f"windows.audio_apm only runs on Windows (this is {sys.platform})")
    try:
        sd = import_sounddevice()
    except Exception as e:
        return Availability.no(f"PortAudio is not loadable: {e!r}")
    try:
        from .audio import stream_info
        stream_info(sd, CATEGORY_OTHER, OPTION_RAW)
    except WasapiUnavailable as e:
        return Availability.no(str(e))
    except Exception as e:
        return Availability.no(f"the WASAPI stream option is unreachable: {e!r}")
    return _apm.available()


def build() -> "wasapi_apm":
    dev = wasapi_apm()
    dev.start()
    return dev


class wasapi_apm(WasapiDuplex):
    """Mic in and speaker out, cancelled by AEC3 in this process."""

    id = id
    _category = CATEGORY_OTHER
    _option = OPTION_RAW
    #: The canceller is a filter of ours, so bypass is skipping it — no
    #: reopen, and none of `wasapi_comms`' "Windows may ignore the request"
    #: caveat applies. §2.11.8's "the WebRTC APM is a filter we run
    #: ourselves and can skip", exactly.
    _reopen_to_bypass = False

    def _open_aec(self) -> None:
        """Open AEC3 against the stream that was just opened.

        The block-size assertion is `_apm.open`'s and is left to it on
        purpose: this is the seam where a future change to `ENGINE_BLOCK`
        must fail loudly rather than quietly re-chunk, and putting the check
        in the wrapper means Linux inherits it rather than re-deriving it.

        `set_stream_delay_ms` is where PortAudio's measured latency earns
        its keep. AEC3 searches for the echo within a window around the
        delay it is told; handed nothing it assumes zero, and on a device
        with 40 ms of buffering in each direction it then adapts against a
        reference that is 80 ms early and converges on very little.

        Any failure here — the component loading but refusing to construct,
        a wrong-architecture DLL behind it, a delay call it does not have —
        closes the stream that was just opened and refuses with the reason,
        logged once. Left open, it would be a raw stream with no canceller
        in it reporting itself as `wasapi_apm`; refused, the selector moves
        on and the session keeps its declared fallback (G8).
        """
        try:
            here, there = self._stream_latency()
            self._aec = _apm.open(ENGINE_RATE, ENGINE_BLOCK, noise_suppression=True)
            self._aec.set_stream_delay_ms(int(round((here + there) * 1000.0)))
        except Exception as e:
            self.stop()
            why = (f"the bundled AEC3 did not open ({type(e).__name__}: {e}); "
                   f"falling back without it")
            from ... import ui
            ui.event(ui.KIND_NOTICE, f"  [wasapi_apm] {why}", ui.DEBUG)
            raise WasapiUnavailable(why) from e

    def _why_not_cancelling(self) -> str:
        return ("AEC3 is running but is not subtracting what the microphone "
                "hears, which means the reference it is being fed is not what "
                "the speaker is playing — check that Windows is not mixing "
                "another application's audio into the same endpoint, and that "
                "eStreamOptionRaw left no OS processing in the path")
