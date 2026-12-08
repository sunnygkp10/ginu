"""Speaker mode on Windows: one duplex WASAPI stream, two cancellers over it.

Windows' half of the eighth service (§1.2, §2.11.1, §2.11.9). This module is
the machinery both Windows candidates share; the candidates themselves are
`audio_comms.py` (`wasapi_comms`) and `audio_apm.py` (`wasapi_apm`), one
module each, because `select.Candidate`'s docstring requires every
implementation in the tree to satisfy the same four-name module contract.
They differ in two lines apiece — which `PaWasapiStreamInfo` they open with,
and whether they carry a bundled canceller — and share everything below.

**The library, and the trade-off accepted.** PortAudio through `sounddevice`,
which §2.11.9 already chose (*"opened through PortAudio's WASAPI host API so
that the same `sounddevice`-shaped code serves both candidates and Linux"*)
and which `pyproject.toml` already depends on (`sounddevice>=0.5`) for the
Mac's own pre-speaker-mode path. Weighed against a direct WASAPI binding over
`comtypes` — the shape `windows/devices.py` uses for `IMMNotificationClient`
— PortAudio wins on three of the four things this interface needs and loses
on one. It wins on: a duplex stream with a single shared clock, which is what
lets one callback hold the render block and the capture block that has to be
cleaned against it; real latency numbers (`Stream.latency` is PortAudio's own
figure, so `AudioLatency` reports a measurement rather than the model
`darwin/audio.py` is stuck with); and no COM apartment to own on the audio
thread, so this runs headless in a service or a test with no message pump.
It loses on device identity: PortAudio's device table is indices and names,
and `DeviceId` in this design is an `IMMDevice` id string (ADR 0035), so the
two have to be reconciled by name — see `_resolve`, which refuses rather than
guessing. The one thing the trade-off does *not* cost is the stream category
the whole `wasapi_comms` candidate rests on; see the next paragraph.

**`sounddevice.WasapiSettings` cannot express the communications category,
and that nearly sank `wasapi_comms`.** The public class takes `exclusive`,
`auto_convert` and `explicit_sample_format` and nothing else (sounddevice
0.5.5). But the CFFI declaration it builds against carries the full
`PaWasapiStreamInfo`, `streamCategory` and `streamOption` included, and
`sounddevice` passes any object with a `_streaminfo` attribute straight
through to `Pa_OpenStream`. So `_stream_info()` below builds the struct
itself. That is a deliberate reach past a library's public API into its
declared ABI, and the cost is stated rather than hidden: it is pinned to
`PaWasapiStreamInfo` version 1 and asserts the field is there at build time,
so a sounddevice that drops it fails loudly here instead of silently opening
a stream in the wrong category and reporting cancellation that never
happened. `_stream_info()` is also the single place either candidate names a
category, which is what keeps "which category am I in" from becoming a fact
spread across two modules.

**48 kHz inside, 16 and 24 outside.** §2.11.3's frame contract is 16 kHz
float32 mono in `CFG.VAD_FRAME` blocks on the capture side and
`CFG.TTS_SAMPLE_RATE` on the playback side — two rates a single PortAudio
duplex stream cannot have. The engine runs at 48 kHz, which is the WASAPI
shared-mode mixer rate on essentially every Windows machine (so the OS
resampler stays out of the path), and which is an exact integer multiple of
both: 48 = 16 x 3 = 24 x 2. The conversions are therefore integer-ratio
polyphase FIRs with no fractional phase accumulator to drift
(`_Resampler`), and the engine block is 480 samples — 10 ms, which is also
AEC3's only chunk size (`platform/_apm.CHUNK_MS`), so the canceller is fed
directly from the callback with nothing re-chunking between the render
reference and the capture it is subtracted from.

**Nothing here compiles anything** (FR-34, NFR-7). `wasapi_comms` needs only
the OS; `wasapi_apm` needs the bundled AEC3 component, and `platform/_apm`
refuses with a sentence when it is not in the tree rather than building one.
"""
from __future__ import annotations

import contextlib
import math
import threading
import time
from typing import Callable, Iterator, Optional, Protocol

import numpy as np

from ... import ui
from ...capability import Availability
from ...config import CFG
from .. import services as S
from .._sounddevice import import_sounddevice
from ..audio import AudioCapabilities, AudioLatency, Cancellation, DeviceId

__all__ = ["WasapiUnavailable", "WasapiDuplex", "ENGINE_RATE", "ENGINE_BLOCK",
           "stream_info", "real_portaudio"]

#: The one rate the duplex stream runs at, and why it is not negotiable:
#: it is the only rate that is simultaneously the WASAPI shared mixer's
#: usual format, an integer multiple of both seam rates, and one of AEC3's
#: `SUPPORTED_RATES`. A machine whose mixer is 44.1 kHz gets PortAudio's
#: converter in the path via `auto_convert`, which is stated in
#: `self_check`'s output rather than assumed away.
ENGINE_RATE = 48_000

#: 10 ms at `ENGINE_RATE`. Equals `_apm.CHUNK_MS` at this rate by
#: construction — `_open_aec` asserts it rather than trusting the arithmetic
#: to stay true if someone edits one of the two constants.
ENGINE_BLOCK = ENGINE_RATE * 10 // 1000          # 480

#: PortAudio's `PaWasapiStreamCategory` and `PaWasapiStreamOption`, named
#: here so the two candidate modules read as what they are rather than as
#: two integers. Values are `pa_win_wasapi.h`'s and are re-read off the
#: loaded library in `stream_info()` — these are the names, not the source
#: of truth.
CATEGORY_OTHER = "eAudioCategoryOther"
CATEGORY_COMMUNICATIONS = "eAudioCategoryCommunications"
OPTION_NONE = "eStreamOptionNone"
OPTION_RAW = "eStreamOptionRaw"


class WasapiUnavailable(RuntimeError):
    """The duplex stream cannot be opened, or cannot be opened as asked.

    The Windows counterpart of `darwin.audio.AECUnavailable`, and used the
    same way: `available()` and `build()` turn it into a reason a person
    reads, never a traceback at a surface.
    """


# ---------------------------------------------------------------------------
# The PortAudio seam
# ---------------------------------------------------------------------------

class _Stream(Protocol):
    """The subset of `sounddevice.Stream` this module uses."""

    latency: tuple[float, float]

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def close(self) -> None: ...


# How far under its own bypassed reading an OS canceller's probe must sit to
# count as cancelling.
MIN_RELATIVE_ERLE_DB = 10.0


def judge_against_raw(leak: float, raw_leak: float,
                      erle_db: float) -> tuple[bool, float]:
    """(passes, dB under raw). Passes at >= `MIN_RELATIVE_ERLE_DB` below the
    raw reading, or when the probe already came back under the room floor
    (`erle_db > 0`), which only a canceller does."""
    relative_db = 20.0 * math.log10(max(raw_leak, 1e-9) / max(leak, 1e-9))
    return (relative_db >= MIN_RELATIVE_ERLE_DB or erle_db > 0), relative_db


class _PortAudioApi(Protocol):
    """Everything this module asks of PortAudio, behind one object.

    Same discipline as `windows/devices.py`'s `_ImmApi` and `windows/mic.py`'s
    `_ConsentApi`, for the same reason: it is what lets the unit be driven,
    end to end and including its callback, on a machine with no WASAPI —
    which is every machine it is unit-tested on. `real_portaudio()` builds
    the one that talks to `sounddevice`.
    """

    def devices(self) -> list[dict]: ...

    def default_pair(self) -> tuple[int | None, int | None]: ...

    def open(self, *, input: int | None, output: int | None,
             samplerate: int, blocksize: int, callback,
             extra_settings) -> _Stream: ...

    def stream_info(self, category: str, option: str): ...


def real_portaudio() -> _PortAudioApi:
    """The `sounddevice` binding, imported here and nowhere above.

    Imported inside the function rather than at module scope so this file
    stays importable with no PortAudio shared library present — the rule
    `select.py`'s docstring states for every implementation module, and the
    reason `available()` exists.
    """
    sd = import_sounddevice()

    def wasapi_index() -> int:
        """PortAudio's index for the WASAPI host API, or `WasapiUnavailable`.

        On Windows PortAudio's *default* host API is MME, so its default
        device pair is MME devices; handing one of those a `paWASAPI`
        stream info is refused with -9984. Every device this module touches
        therefore has to be picked from WASAPI's own list, and that starts
        with finding it — by type id, falling back to the name.
        """
        try:
            index = int(sd._lib.Pa_HostApiTypeIdToHostApiIndex(
                sd._lib.paWASAPI))
            if index < 0:
                index = -1
                for i, api in enumerate(sd.query_hostapis()):
                    if api.get("name") == "Windows WASAPI":
                        index = i
                        break
            if index < 0:
                raise LookupError("no WASAPI host API")
            return index
        except Exception as e:
            raise WasapiUnavailable(
                "this machine's PortAudio has no WASAPI host API, so there "
                "is nothing to open a WASAPI duplex stream on "
                f"({type(e).__name__}: {e})") from e

    class _Real:
        def devices(self) -> list[dict]:
            # WASAPI's devices only: the same physical endpoint appears once
            # per host API under the same name, which made `_resolve`'s
            # name lookup ambiguous, and only these can be opened with a
            # `paWASAPI` stream info anyway.
            here = wasapi_index()
            return [dict(d, index=i) for i, d in enumerate(sd.query_devices())
                    if d.get("hostapi") == here]

        def default_pair(self) -> tuple[int | None, int | None]:
            # WASAPI's own defaults, not `sd.default.device`, which is the
            # defaults of PortAudio's default host API — MME on Windows.
            api = sd.query_hostapis(wasapi_index())
            here = api["default_input_device"]
            there = api["default_output_device"]
            return (None if here in (None, -1) else int(here),
                    None if there in (None, -1) else int(there))

        def open(self, *, input, output, samplerate, blocksize, callback,
                 extra_settings) -> _Stream:
            # Our own sentence instead of PortAudio's opaque -9984.
            want = wasapi_index()
            for kind, idx in (("input", input), ("output", output)):
                if idx is None:
                    continue
                try:
                    got = sd.query_devices(idx)["hostapi"]
                except Exception as e:
                    raise WasapiUnavailable(
                        f"PortAudio has no {kind} device {idx}: {e!r}") from e
                if got != want:
                    raise WasapiUnavailable(
                        f"the {kind} device {idx} belongs to host API {got}, "
                        f"not WASAPI ({want}); a WASAPI stream cannot open "
                        f"on it")
            return sd.Stream(
                device=(input, output), samplerate=samplerate,
                blocksize=blocksize, dtype="float32", channels=1,
                callback=callback, extra_settings=extra_settings,
                latency="low")

        def stream_info(self, category: str, option: str):
            return stream_info(sd, category, option)

    return _Real()


def stream_info(sd, category: str, option: str):
    """A `PaWasapiStreamInfo` carrying a stream category and option.

    The reach past `sounddevice.WasapiSettings` the module docstring
    declares. Three things are checked rather than assumed, because every
    one of them failing silently would produce a stream in the wrong
    category — which is a canceller that never engages while the report
    says it was asked for:

    1. the CFFI declaration actually has `streamCategory`/`streamOption`
       (it did not exist before PortAudio 19.6);
    2. the category and option names resolve on the loaded library;
    3. `paWASAPI` is the host API type being claimed.

    `paWinWasapiAutoConvert` rides along: the engine insists on 48 kHz
    (`ENGINE_RATE`) and a machine whose mixer is set to 44.1 kHz would
    otherwise fail to open at all. It is shared-mode only and it is the
    OS's own converter, not ours.
    """
    ffi, lib = sd._ffi, sd._lib
    fields = {f[0] for f in ffi.typeof("PaWasapiStreamInfo").fields}
    missing = {"streamCategory", "streamOption"} - fields
    if missing:
        raise WasapiUnavailable(
            f"this PortAudio build's PaWasapiStreamInfo has no "
            f"{', '.join(sorted(missing))} — the stream category cannot be "
            f"set, so neither Windows candidate can state which canceller "
            f"it asked for")
    try:
        cat, opt = getattr(lib, category), getattr(lib, option)
    except AttributeError as e:
        raise WasapiUnavailable(
            f"PortAudio does not know {category}/{option}: {e}") from e
    return _StreamInfo(ffi.new("PaWasapiStreamInfo*", dict(
        size=ffi.sizeof("PaWasapiStreamInfo"),
        hostApiType=lib.paWASAPI,
        version=1,
        flags=lib.paWinWasapiAutoConvert,
        streamCategory=cat,
        streamOption=opt,
    )), category, option)


class _StreamInfo:
    """What `sounddevice` wants as `extra_settings`: anything with
    `_streaminfo`. Carries the two names alongside so `self_check` and the
    report can say which category was actually asked for rather than
    printing an integer."""

    def __init__(self, streaminfo, category: str, option: str):
        self._streaminfo = streaminfo
        self.category = category
        self.option = option

    def __str__(self) -> str:
        return f"{self.category}/{self.option}"


# ---------------------------------------------------------------------------
# Rate conversion
# ---------------------------------------------------------------------------

def _lowpass(cutoff_hz: float, rate: int, ntaps: int) -> np.ndarray:
    """A Hamming-windowed sinc, normalised to unity DC gain.

    Written out rather than taken from `scipy.signal`: scipy is not a
    dependency of this project and adding one for 6 lines of filter design
    would put a 90 MB wheel into every Windows and Linux bundle (FR-17's
    per-target content list is measured, §4.5).
    """
    n = np.arange(ntaps) - (ntaps - 1) / 2.0
    fc = cutoff_hz / rate
    h = 2 * fc * np.sinc(2 * fc * n) * np.hamming(ntaps)
    return h / h.sum()


class _Resampler:
    """Integer-ratio `up`/`down` conversion that survives block boundaries.

    The state that matters is `_tail`: the last `ntaps-1` input samples,
    carried into the next call so the filter sees a continuous signal
    rather than `ntaps-1` samples of fabricated silence at every block
    edge. A stateless per-block resampler is the classic source of a faint
    buzz at the block rate — 100 Hz here — which is exactly the kind of
    artefact an echo canceller then spends its life failing to subtract.

    `_phase` carries the decimation offset for the same reason. Both
    conversions this module uses happen to divide `ENGINE_BLOCK` evenly, so
    the phase never moves in production; it is here because a resampler
    that is only correct for one block size is a trap for whoever changes
    the block size.
    """

    def __init__(self, up: int, down: int, taps: np.ndarray):
        self._up, self._down = up, down
        self._taps = taps.astype(np.float64)
        self._tail = np.zeros(len(taps) - 1, dtype=np.float64)
        self._phase = 0

    @property
    def group_delay_samples(self) -> float:
        """Half the filter length, at the *output* rate — the honest part of
        `latency()` that this conversion adds and `darwin/audio.py` has no
        equivalent of."""
        return (len(self._taps) - 1) / 2.0 / self._down

    def reset(self) -> None:
        self._tail[:] = 0.0
        self._phase = 0

    def __call__(self, block: np.ndarray) -> np.ndarray:
        if self._up > 1:
            stuffed = np.zeros(len(block) * self._up, dtype=np.float64)
            # Zero-stuffing divides amplitude by `up`; the filter is unity
            # DC gain, so the factor has to come back explicitly.
            stuffed[::self._up] = np.asarray(block, dtype=np.float64) * self._up
        else:
            stuffed = np.asarray(block, dtype=np.float64)
        x = np.concatenate((self._tail, stuffed))
        y = np.convolve(x, self._taps, mode="valid")
        self._tail = x[len(x) - len(self._taps) + 1:] if len(self._taps) > 1 else x[:0]
        if self._down == 1:
            return y.astype(np.float32)
        out = y[self._phase::self._down]
        self._phase = (self._phase - len(y)) % self._down
        return out.astype(np.float32)


def _capture_resampler() -> _Resampler:
    """48 kHz to 16 kHz. Cut at 7.2 kHz — 90% of the output's Nyquist, so
    the transition band lands below 8 kHz and nothing folds back into
    speech."""
    return _Resampler(1, ENGINE_RATE // CFG.SAMPLE_RATE,
                      _lowpass(7_200.0, ENGINE_RATE, 61))


def _render_resampler() -> _Resampler:
    """24 kHz to 48 kHz. Cut at 10.8 kHz, the same 90% rule against the
    input's Nyquist, which is what removes the zero-stuffing image."""
    return _Resampler(ENGINE_RATE // CFG.TTS_SAMPLE_RATE, 1,
                      _lowpass(10_800.0, ENGINE_RATE, 61))


# ---------------------------------------------------------------------------
# The duplex unit
# ---------------------------------------------------------------------------

class WasapiDuplex:
    """One WASAPI duplex stream: mic in, speaker out, one clock, one thread.

    Both candidates are this class with two hooks filled in. Subclasses set
    `id`, `capabilities` and `_category`/`_option`, and override
    `_open_aec()` where they carry a canceller of their own.
    """

    id = "wasapi"
    #: What `_stream_info()` asks for when cancellation is wanted. Overridden
    #: per candidate; the bypass pair below is shared.
    _category = CATEGORY_OTHER
    _option = OPTION_NONE
    #: True where bypass means reopening the stream (the OS effect is a
    #: property of the open stream, so it cannot be switched off in place);
    #: False where the canceller is a filter of ours that we can simply skip.
    _reopen_to_bypass = True
    #: The render queue is ours and `flush()` is exact, so the mouth may push
    #: a reply here in ~100 ms gain-reading chunks and a barge-in duck is
    #: heard mid-sentence (`Mouth._chunked_speaker_leg`, CFG.DUCK_ON_WASAPI).
    chunked_duck = True

    def __init__(self, api: _PortAudioApi | None = None,
                 on_audio: Callable[[np.ndarray], None] | None = None):
        self._api = api if api is not None else real_portaudio()
        self.on_audio = on_audio or (lambda a: None)
        self.capabilities = AudioCapabilities(
            duplex=True, cancels=True, can_bypass=True,
            # WASAPI keeps delivering capture while it renders; a duplex
            # stream that stopped would fail its own self-check long before
            # the watchdog saw it (§2.11.4).
            half_duplex_while_rendering=False,
            capture_frame=CFG.VAD_FRAME,
        )
        self._stream: Optional[_Stream] = None
        self._info = None
        self._lock = threading.Lock()
        self._input: DeviceId | None = None
        self._output: DeviceId | None = None
        self._opened_pair: tuple[DeviceId, DeviceId] = ("", "")
        self._last_check: tuple[bool, str] | None = None
        self._erle_db: float | None = None
        #: §2.11.2/FR-27. Set by `note_sink_adopted`; the session is the
        #: only thing that knows a transport has taken the sink.
        self._sink_adopted = False
        self._bypassed = False
        self._aec = None
        self._capture_rs = _capture_resampler()
        self._render_rs = _render_resampler()
        #: 16 kHz samples waiting to be cut into `CFG.VAD_FRAME` frames.
        self._pending = np.zeros(0, dtype=np.float32)
        #: 24 kHz samples `play()` has queued and the callback has not
        #: consumed. A list of blocks rather than one array: `play()` runs
        #: on the session's thread and must not spend its time copying a
        #: growing buffer while the audio callback waits on the lock.
        self._queue: list[np.ndarray] = []
        self._queued = 0
        #: Callbacks that raised and were swallowed to keep the stream
        #: alive, and the last reason. Surfaced by `self_check` — see
        #: `_callback`.
        self._late = 0
        self._last_fault = ""

    # -- services.Implementation's half, shared by both candidates ----------

    def start(self, input: DeviceId | None = None,
              output: DeviceId | None = None) -> None:
        """Open and start the duplex stream on the named pair.

        `input`/`output` are §2.11.1's device pair and are resolved through
        `_resolve`, which is where ADR 0035's refusal rule lands: an id that
        does not resolve to a PortAudio device refuses rather than falling
        through to whatever holds the default slot. Neither given — which is
        every call today — takes PortAudio's default, which on Windows
        follows the same endpoint `IMMNotificationClient` reports.
        """
        self.stop()
        self._input, self._output = input, output
        self._last_check = None
        self._erle_db = None
        self._capture_rs.reset()
        self._render_rs.reset()
        self._pending = np.zeros(0, dtype=np.float32)
        with self._lock:
            self._queue.clear()
            self._queued = 0
        self._late, self._last_fault = 0, ""

        here = self._resolve(input, "input")
        there = self._resolve(output, "output")
        info = self._stream_info()
        try:
            stream = self._api.open(
                input=here, output=there, samplerate=ENGINE_RATE,
                blocksize=ENGINE_BLOCK, callback=self._callback,
                extra_settings=info)
            stream.start()
        except WasapiUnavailable:
            raise
        except Exception as e:
            raise WasapiUnavailable(
                f"could not open a {ENGINE_RATE} Hz duplex WASAPI stream as "
                f"{info}: {e!r}") from e
        self._stream = stream
        # Held for the stream's lifetime, not just the open call. PortAudio
        # copies what it needs out of `PaWasapiStreamInfo` during
        # `Pa_OpenStream`, but this is a CFFI buffer owned by Python, and a
        # use-after-free behind an audio callback is the one class of bug
        # that would be untraceable from a user's report.
        self._info = info
        self._opened_pair = self._name_pair(here, there)
        self._open_aec()

    def verify(self) -> Availability:
        """§2.11.5's live check in the shape `select._build` calls it.

        Identical in role to `darwin.audio.coreaudio_vpio.verify`, and it
        matters more here than there: this is the call that decides between
        the two Windows candidates. A machine with no driver AEC opens
        `wasapi_comms`' stream perfectly well and cancels nothing, and the
        only thing standing between that and a session that interrupts
        itself is this returning `no` so the selector moves on to
        `wasapi_apm` (§2.11.9).

        **Cached the same way `darwin.audio.coreaudio_vpio.verify` is, per
        device pair, OS build and implementation.** This is what keeps the
        comms/apm choice honest under the cache rather than merely fast:
        `self.id` is `"wasapi_comms"` or `"wasapi_apm"` depending on which
        subclass this is, and that id is part of the cache key
        (`coupling.verify_cache_key`), so a cached "driver AEC cancels"
        verdict for `wasapi_comms` can never be read back and applied to
        `wasapi_apm`, or the other way round — each candidate earns and
        spends its own entry. `self_check()` itself always measures; only
        this caller skips it on a cache hit.
        """
        from ...coupling import cached_verify, write_verify_pass
        cached = cached_verify(self.id)
        if cached is not None:
            detail, erle_db = cached
            self._last_check = (True, detail)
            self._erle_db = erle_db
            ui.event(ui.KIND_NOTICE,
                     f"[audio] canceller self-check skipped — cached pass "
                     f"for this device pair ({detail})", ui.DEBUG)
            return Availability.yes()
        ok, detail = self.self_check()
        if ok:
            write_verify_pass(self.id, detail, self._erle_db)
        return Availability.yes() if ok else Availability.no(detail)

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            for call in (stream.stop, stream.close):
                try:
                    call()
                except Exception:
                    pass
        if self._aec is not None:
            try:
                self._aec.close()
            except Exception:
                pass
            self._aec = None

    def restart(self) -> None:
        """Tear the stream down and bring it back on the current default.

        `session.py:3894` and `:8682` call this on the selected device after
        a route change, exactly as they do on the Mac. PortAudio caches its
        device table at initialisation, so a stream reopened after a device
        left would otherwise be reopened against a table that still lists
        it; `_refresh` is what makes the reopen see the new one.

        `on_audio` survives deliberately — the ears are wired to this object
        and must not have to re-subscribe to keep hearing.
        """
        self.stop()
        self._refresh()
        self.start(self._input, self._output)

    def _refresh(self) -> None:
        """Let the real binding rebuild PortAudio's device table. The fake
        in the tests has nothing to rebuild and says so by not offering the
        hook."""
        fn = getattr(self._api, "refresh", None)
        if fn is not None:
            fn()

    @property
    def alive(self) -> bool:
        return self._stream is not None

    # -- the hooks the two candidates fill in -------------------------------

    def _stream_info(self):
        """The `PaWasapiStreamInfo` for the stream about to be opened.

        Reads `self._bypassed`, which is what makes bypass a property of
        the open stream rather than a flag the callback consults: on
        `wasapi_comms` the OS effect can only be dropped by reopening
        without it, so `bypassed()` flips this and reopens. `eStreamOptionRaw`
        is Windows' own "no endpoint signal processing" request.
        """
        if self._bypassed:
            return self._api.stream_info(CATEGORY_OTHER, OPTION_RAW)
        return self._api.stream_info(self._category, self._option)

    def _open_aec(self) -> None:
        """Attach a canceller of our own, where this candidate has one.

        The base class has none: `wasapi_comms` asks the OS and checks the
        result, which is the whole of its mechanism.
        """
        self._aec = None

    # -- the audio callback -------------------------------------------------

    def _callback(self, indata, outdata, frames, timing, status) -> None:
        """One 10 ms engine block, both directions, on PortAudio's thread.

        Everything expensive is forbidden here and nothing in it allocates
        beyond the three small arrays the conversions need. The order is
        the one `_apm.Processor` documents and it is the order that makes
        an AEC work: the far-end reference goes in first, then the near-end
        block that may contain its echo — including when the far end is
        silence, because a gap in the reference timeline is what makes a
        converged filter fall apart.
        """
        try:
            render = self._next_render(frames)
            if self._aec is not None and not self._bypassed:
                self._aec.process_render(render)
            outdata[:, 0] = render

            captured = np.asarray(indata[:, 0], dtype=np.float32)
            if self._aec is not None and not self._bypassed:
                captured = self._aec.process_capture(captured)
            self._emit(self._capture_rs(captured))
        except Exception as e:
            # A raise out of a PortAudio callback aborts the stream, so this
            # is caught — but a swallowed exception is a canceller that
            # quietly stopped running, so it is counted and `self_check`
            # reports the count. Silence here is what would make a broken
            # callback indistinguishable from a quiet room.
            self._late += 1
            self._last_fault = repr(e)
            if CFG.DEBUG:
                ui.event("error", f"  [wasapi] callback: {e!r}", ui.DEBUG)

    def _next_render(self, frames: int) -> np.ndarray:
        """`frames` samples at `ENGINE_RATE`, drawn from the 24 kHz queue.

        Silence is zeros and never a gap (§2.11.3): an empty queue renders
        a block of zeros, which is also a reference block the canceller
        needs to see.
        """
        want = frames * CFG.TTS_SAMPLE_RATE // ENGINE_RATE
        with self._lock:
            take: list[np.ndarray] = []
            got = 0
            while self._queue and got < want:
                head = self._queue[0]
                need = want - got
                if len(head) <= need:
                    take.append(self._queue.pop(0))
                    got += len(head)
                else:
                    take.append(head[:need])
                    self._queue[0] = head[need:]
                    got += need
            self._queued = max(0, self._queued - got)
        block = (np.concatenate(take) if take else np.zeros(0, dtype=np.float32))
        if len(block) < want:
            block = np.concatenate(
                (block, np.zeros(want - len(block), dtype=np.float32)))
        wide = self._render_rs(block)
        if len(wide) < frames:
            # Only reachable if PortAudio ever calls back with an odd
            # `frames`, which a fixed `blocksize` says it will not. Padded
            # rather than left to raise: the exception would be swallowed by
            # the callback's own guard and the symptom would be a stream
            # that is silent for no stated reason.
            wide = np.concatenate(
                (wide, np.zeros(frames - len(wide), dtype=np.float32)))
        return wide[:frames]

    def _emit(self, pcm16k: np.ndarray) -> None:
        """Cut 16 kHz samples into exactly `CFG.VAD_FRAME` frames.

        The engine block is 10 ms (160 samples at 16 kHz) and a VAD frame is
        512, so no device block ever lines up with a frame and the
        remainder has to be carried. `ears.py` is entitled to assume every
        callback is exactly `CFG.VAD_FRAME` long (§2.11.3) and this is the
        only place that is made true.
        """
        self._pending = (pcm16k if not len(self._pending)
                         else np.concatenate((self._pending, pcm16k)))
        n = CFG.VAD_FRAME
        while len(self._pending) >= n:
            frame, self._pending = self._pending[:n], self._pending[n:]
            self.on_audio(frame)

    # -- PlaybackSink -------------------------------------------------------

    def play(self, audio: np.ndarray) -> None:
        """Queue float32 mono at `CFG.TTS_SAMPLE_RATE`. Never blocks."""
        block = np.ascontiguousarray(audio, dtype=np.float32)
        if not len(block):
            return
        with self._lock:
            self._queue.append(block)
            self._queued += len(block)

    def flush(self) -> None:
        """Barge-in: drop everything queued and go silent on the next block.

        The render resampler is deliberately *not* reset. Its state is the
        tail of audio already played; zeroing it would make the first block
        after a flush start from a discontinuity, which is an audible click
        at precisely the moment vori is being interrupted.
        """
        with self._lock:
            self._queue.clear()
            self._queued = 0

    # -- what a duplex unit is that a plain transport is not (§2.11.1) ------

    def opened(self) -> tuple[DeviceId, DeviceId]:
        """The pair this unit is running on, in `DeviceChanges`' vocabulary.

        Reports; never resolves (§2.11.7). Given an explicit pair it reports
        that; given neither it asks the service that owns device identity
        what the current default pair is, exactly as `darwin/audio.py` does
        — `select`'s lock is re-entrant for this call.
        """
        if self._input is not None and self._output is not None:
            return self._input, self._output
        pair = self._current_pair()
        here = self._input or (pair.input.id if pair and pair.input else "")
        there = self._output or (pair.output.id if pair and pair.output else "")
        return here, there

    def cancellation(self) -> Cancellation:
        """The live verdict — §2.11.5's four states (FR-27).

        `_sink_adopted` is checked before `alive` for the reason
        `darwin/audio.py` states: once a transport owns the sink, this
        stream may still be running, but the microphone it hears is not this
        room's and the speaker it would cancel against is not the one
        playing. `inactive (remote sink adopted)` is the true sentence;
        `absent` would read as a broken machine.
        """
        if self._sink_adopted:
            return Cancellation("inactive", "remote sink adopted")
        if not self.alive:
            return Cancellation("absent", "the WASAPI stream is not open")
        if self._bypassed:
            return Cancellation("inactive", "bypassed for a measurement")
        if self._last_check is None:
            return Cancellation("unverified",
                                "this stream has not been self-checked yet")
        ok, detail = self._last_check
        if ok:
            return Cancellation("active", erle_db=self._erle_db)
        return Cancellation("inactive", detail, self._erle_db)

    def note_sink_adopted(self, adopted: bool) -> None:
        """Told by `VoiceSession._bind_audio`, the single writer of
        `_active_transport`, whenever ownership of the sink changes.
        Bookkeeping for `cancellation()` alone — nothing here touches the
        stream, so `adopt_transport`'s owner-first ordering can call it
        without racing the audio thread."""
        self._sink_adopted = adopted

    def self_check(self, seconds: float = 1.2) -> tuple[bool, str]:
        """§2.11.5's three states, measured, on the candidate that is live.

        The same three the Mac's own check catches, and on Windows the third
        is not a rare per-launch flake but the *expected* outcome on a large
        share of machines: Windows' echo cancellation comes from the driver
        vendor, not from Microsoft, so `wasapi_comms` opening cleanly and
        cancelling nothing is the normal state of a machine whose OEM
        shipped no AEC audio-processing object (§2.11.9). This measurement
        is the only thing that tells those two apart, and failing it is how
        the selector is told to go and try `wasapi_apm`.

        1. **frames arriving at rate** — a trickling stream is one about to
           stop;
        2. **not digital silence** — a denied microphone on Windows yields a
           stream of exact zeros rather than an error (`windows/mic.py`
           reads the grant; this catches the case where the grant and the
           stream disagree);
        3. **cancelling, not passing through** — measured the same way the
           Mac measures it, as the probe's return against the room floor.
        """
        self._last_check = None
        self._erle_db = None
        verdict = self._measure(seconds)
        self._last_check = verdict
        return verdict

    def _measure(self, seconds: float) -> tuple[bool, str]:
        if not self.alive:
            return False, "the WASAPI stream is not open"
        self._late, self._last_fault = 0, ""

        seen: list[np.ndarray] = []
        previous, self.on_audio = self.on_audio, lambda a: seen.append(a)
        time.sleep(seconds)
        self.on_audio = previous

        # Ahead of "no frames arrived", deliberately. A swallowed callback
        # fault is a *recorded cause*; an empty frame list is a symptom that
        # fault produces, and reporting the symptom would send whoever reads
        # it looking at the device instead of at the exception we already
        # caught.
        if self._late:
            return False, (
                f"{self._late} audio callbacks raised and were swallowed to "
                f"keep the stream alive — the last was {self._last_fault}; "
                f"this unit is not processing audio reliably")
        if not seen:
            return False, (
                "no audio frames arrived from the WASAPI stream — the device "
                "opened but is delivering nothing")
        audio = np.concatenate(seen)
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        # Against a threshold rather than `== 0.0`, for `darwin/audio.py`'s
        # reason: a dead path is exact zeros, but a broken conversion can
        # carry dither alone, and a working mic's own thermal noise sits
        # orders of magnitude above 1e-6.
        if peak < 1e-6:
            return False, (
                "the capture stream is silent — either Windows is not "
                "granting this process microphone access, or the input path "
                "is dead.\n"
                "  Check Settings > Privacy & security > Microphone, then "
                "run this again.")
        expected = seconds * CFG.SAMPLE_RATE
        if len(audio) < expected * 0.5:
            return False, (
                f"capture is trickling ({len(audio)} samples in "
                f"{seconds:.1f}s, expected ~{int(expected)}) — the stream is "
                f"not healthy")

        floor = max(_rms(audio), 1e-6)
        from ...coupling import _probe_signal

        heard: list[np.ndarray] = []
        previous, self.on_audio = self.on_audio, lambda a: heard.append(a)
        self.play(_probe_signal(0.5, CFG.TTS_SAMPLE_RATE))
        time.sleep(0.15)          # let the first samples reach the device
        heard.clear()             # ...and measure only the steady part
        time.sleep(0.6)
        self.on_audio = previous

        returned = _rms(np.concatenate(heard)) if heard else 0.0
        leak = returned / floor
        # Floor-relative, in dB, exactly as `darwin/audio.py` computes it —
        # positive means the burst came back below the room floor, which is
        # a canceller working; negative is pass-through. Keeping the two
        # implementations' `erle_db` on one definition is what lets the
        # report compare a Mac session to a Windows one at all.
        erle_db = -20.0 * math.log10(max(leak, 1e-9))
        self._erle_db = erle_db
        raw_leak = self._raw_leak(floor) if self.id == "wasapi_comms" else None
        # Reopening to bypass restarts the stream, which clears the figure.
        self._erle_db = erle_db
        if raw_leak is not None:
            # An OS canceller is judged against this machine's own
            # pass-through, measured here and now. `AEC_MAX_LEAK` is
            # calibrated on a Mac where raw reads ~200x; a Surface reads
            # 24x raw, so pass-through cleared the absolute bar and was
            # cached as a working canceller.
            ok, relative_db = judge_against_raw(leak, raw_leak, erle_db)
            if not ok:
                return False, (
                    f"echo cancellation is not engaging — probe returned "
                    f"{leak:.1f}x over the room floor against {raw_leak:.1f}x "
                    f"with cancellation bypassed ({relative_db:+.1f} dB, need "
                    f"{MIN_RELATIVE_ERLE_DB:.0f}); {self._why_not_cancelling()}")
            return True, (f"capture live (peak {peak:.4f}, probe {leak:.1f}x "
                          f"floor, {erle_db:+.0f} dB; {relative_db:+.0f} "
                          f"dB against raw)")
        if leak > CFG.AEC_MAX_LEAK:
            return False, (
                f"echo cancellation is not engaging — probe returned "
                f"{leak:.0f}x over the room floor (limit "
                f"{CFG.AEC_MAX_LEAK:.0f}x); {self._why_not_cancelling()}")
        return True, (f"capture live (peak {peak:.4f}, probe {leak:.1f}x "
                      f"floor, {self._erle_db:+.0f} dB)")

    def _raw_leak(self, floor: float) -> float | None:
        """The same probe with cancellation out of the path, as a multiple
        of `floor`; None when it cannot be taken (the caller then judges by
        the absolute limit, as before)."""
        from ...coupling import _probe_signal

        try:
            with self.bypassed():
                if not self.alive:
                    return None
                heard: list[np.ndarray] = []
                previous, self.on_audio = self.on_audio, heard.append
                try:
                    self.play(_probe_signal(0.5, CFG.TTS_SAMPLE_RATE))
                    time.sleep(0.15)
                    heard.clear()
                    time.sleep(0.6)
                finally:
                    self.on_audio = previous
        except Exception:
            return None
        if not heard:
            return None
        return _rms(np.concatenate(heard)) / floor

    def _why_not_cancelling(self) -> str:
        """The candidate-specific half of a pass-through verdict. Overridden
        where there is something more useful to say than the measurement."""
        return "this stream reports no cancellation of its own"

    @contextlib.contextmanager
    def bypassed(self) -> Iterator[None]:
        """Take cancellation out of the path for the duration (§2.11.8).

        Two mechanisms, one per candidate, and `_reopen_to_bypass` says
        which: where the canceller is the OS's, it is a property of the open
        stream and the only way out is to reopen asking for
        `eStreamOptionRaw`; where it is ours, the callback simply skips it.

        **What this cannot promise on Windows, stated rather than assumed.**
        `eStreamOptionRaw` is a request. Windows honours it where the
        endpoint supports raw mode and ignores it where it does not, and
        there is no readback from PortAudio saying which happened. So on
        `wasapi_comms` this is "cancellation was asked to stand down", not
        "cancellation is proven out of the path", and a coupling probe run
        inside it on a machine that refused the request will under-read the
        room. That is a narrower failure than it sounds — it would report a
        coupled room as uncoupled, and `self_check` is what then catches the
        session running un-cancelled — but it is the reason this docstring
        exists rather than a comment saying the bypass works.

        The stream comes back afterwards. If it cannot, that is reported
        rather than raised over whatever the caller was doing, and
        `cancellation()` then answers `absent`.
        """
        if self._bypassed:
            raise WasapiUnavailable(
                "bypassed() is already active — nesting it would restore "
                "cancellation at the inner block's exit, while the outer "
                "block believed it was still measuring a bare room")
        was_running = self.alive
        self._bypassed = True
        try:
            if self._reopen_to_bypass and was_running:
                self._reopen()
            yield
        finally:
            self._bypassed = False
            if self._reopen_to_bypass and was_running:
                try:
                    self._reopen()
                except WasapiUnavailable as e:
                    ui.event("error",
                             f"the echo canceller did not come back after a "
                             f"bypassed measurement: {e}", ui.QUIET)

    def _reopen(self) -> None:
        """Reopen the stream in whatever `_stream_info()` now asks for,
        keeping the device pair and the subscriber. Separate from `start()`
        so the bypass cannot accidentally re-resolve a device mid-probe."""
        self.stop()
        self.start(self._input, self._output)

    def latency(self) -> AudioLatency:
        """What §2.12's budget can have from this implementation.

        Better numbers than the Mac's, and the difference is worth stating:
        PortAudio reports the stream's own input and output latency, so
        `capture_ms` is a measurement plus the two delays this module adds
        itself — the 10 ms engine block and the capture filter's group delay
        — rather than the frame quantum alone. Where a canceller of ours is
        in the path its algorithmic delay is inside the stream figure
        already, because AEC3 runs inside the callback.

        `playback_queue_ms` is what `flush()` would discard, counted from
        the queue itself rather than modelled from a drain clock: this side
        owns the queue, so the number is exact, and the device's own buffer
        is added because barge-in has to wait for that too.
        """
        here, there = self._stream_latency()
        with self._lock:
            queued = self._queued
        return AudioLatency(
            capture_ms=1000.0 * (here
                                 + ENGINE_BLOCK / ENGINE_RATE
                                 + self._capture_rs.group_delay_samples
                                 / CFG.SAMPLE_RATE),
            playback_queue_ms=1000.0 * (queued / CFG.TTS_SAMPLE_RATE + there),
        )

    def _stream_latency(self) -> tuple[float, float]:
        """PortAudio's figures in seconds, or zeros with no stream open.

        Zeros rather than a guess: `latency()` is read into a budget, and a
        plausible-looking constant standing in for a closed stream is how a
        budget quietly stops describing the machine it is running on.
        """
        if self._stream is None:
            return 0.0, 0.0
        got = getattr(self._stream, "latency", (0.0, 0.0))
        if isinstance(got, (tuple, list)) and len(got) == 2:
            return float(got[0]), float(got[1])
        return float(got), float(got)

    # -- device identity ----------------------------------------------------

    def _current_pair(self):
        """What `DeviceChanges` says the current default pair is, or None.

        This service never resolves a device itself (FR-32, §2.11.7); it
        asks the one that owns the statement. An absent device service is
        not an error here — PortAudio still has a default — so this answers
        None and the callers below fall back to PortAudio's own idea.
        """
        from ...capability import is_absent
        from .. import select as platform_select
        try:
            changes = platform_select.use(S.DEVICE_CHANGES)
        except Exception:
            return None
        return None if is_absent(changes) else changes.current()

    def _resolve(self, device: DeviceId | None, kind: str) -> int:
        """A `DeviceId` to a PortAudio device index, or a refusal.

        **This is the one place the module docstring's stated cost is
        paid.** PortAudio's device table has indices and names; `DeviceId`
        in this design is an `IMMDevice` id string minted by
        `windows/devices.py` (ADR 0035). Nothing in PortAudio's public API
        exposes the endpoint id, so the only bridge is the human-readable
        name that both sides carry — and a name is exactly what ADR 0035
        says must never be a key.

        So it is used as a *lookup*, never as a fallback. The id is resolved
        to a name by asking `DeviceChanges`; that name is matched against
        PortAudio's table; and every way that can fail — the id is not the
        current default so `DeviceChanges` has no name for it, no PortAudio
        device carries that name, two do — refuses with the reason instead
        of taking the default. §2.11.7's AirPods-left incident is what
        defaulting wider costs, and it costs the same on Windows.

        `None` is not a failure: it means "whatever the OS default is", the
        call every caller makes today, and PortAudio's default on Windows
        follows the same endpoint `IMMNotificationClient` reports. But
        PortAudio itself can report no default of a kind at all — a machine
        with no audio hardware, `Pa_GetDefaultInputDevice`/`...Output...`
        both `paNoDevice` — and that is refused here, with the reason
        stated plainly, rather than handed to `open()` as a device index
        that does not exist and comes back as an opaque PortAudio error.
        """
        if device is None:
            here, there = self._api.default_pair()
            result = here if kind == "input" else there
            if result is None:
                raise WasapiUnavailable(
                    f"this machine has no default {kind} device — there is "
                    f"no audio hardware for a {ENGINE_RATE} Hz duplex "
                    f"WASAPI stream to open")
            return result

        pair = self._current_pair()
        ref = None
        if pair is not None:
            for side in (pair.input, pair.output):
                if side is not None and side.id == device:
                    ref = side
                    break
        if ref is None:
            raise WasapiUnavailable(
                f"{device!r} is not a device this machine currently reports "
                f"as a default {kind}, and PortAudio's table is keyed by name "
                f"rather than by endpoint id, so there is nothing to resolve "
                f"it against — refusing rather than opening whatever holds "
                f"the slot (ADR 0035)")

        wanted = (ref.name or "").strip()
        if not wanted:
            raise WasapiUnavailable(
                f"{device!r} resolves to a device with no name, and a name is "
                f"the only handle PortAudio offers — refusing rather than "
                f"guessing an index")
        want_in = kind == "input"
        matches = [d for d in self._api.devices()
                   if (d.get("name", "") or "").strip() == wanted
                   and (d.get("max_input_channels", 0) if want_in
                        else d.get("max_output_channels", 0)) > 0]
        if not matches:
            raise WasapiUnavailable(
                f"the current default {kind} is {wanted!r}, which PortAudio's "
                f"device table does not list — refusing rather than opening a "
                f"different device")
        if len(matches) > 1:
            raise WasapiUnavailable(
                f"PortAudio lists {len(matches)} devices named {wanted!r}; "
                f"an ambiguous name cannot stand in for an endpoint id, so "
                f"this refuses rather than picking one")
        return int(matches[0]["index"])

    def _name_pair(self, here: int | None, there: int | None) -> tuple[str, str]:
        """The PortAudio names actually opened, for `self_check`'s report
        line and for a bug report. Never returned from `opened()` — that
        answers in `DeviceChanges`' vocabulary and nothing else."""
        table = {d["index"]: d.get("name", "") for d in self._api.devices()}
        return table.get(here, ""), table.get(there, "")


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x.astype(np.float64))))) if len(x) else 0.0
