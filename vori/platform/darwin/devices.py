"""Notice when the audio device changes underneath us — CoreAudio's answer.

The failure this exists for is silent, which is what makes it bad. AirPods hop to
your phone because a call came in; macOS moves the default output to the built-in
speakers; our stream was opened against the device that just left and carries on
writing into nothing. No error is raised — playback "succeeds" into a device
that is gone. You get dead air, and no indication that anything is wrong.

The tell is that opening a *new* stream fixes it. Play a YouTube video and the
AirPods come straight back to the Mac, because starting playback asserts an audio
route and that request is what pulls them over. Our session never asked, because
as far as it knew it was already playing.

So: watch the default device, and when it changes, reopen. Reopening is also what
asserts the route, so the fix and the recovery are the same action.

Asked of CoreAudio directly, through ctypes, rather than through PortAudio.
PortAudio caches its device list at initialisation, so it cannot see a device
that appeared afterwards without a full teardown — which is exactly the thing we
don't want to do just to take a reading.

That reasoning, and the poller it produced, are unchanged by the platform
seam; only their address is. What is new below is `CoreAudioDevices`, the
`DeviceChanges` implementation the selector builds: it wraps the poller,
and it answers `current()`, because **this service owns the statement
"what the current device is"** (FR-32, §2.11.7) and the audio unit reports
the pair it was given rather than resolving one itself.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import threading
import time

from ...capability import Availability
from ...config import CFG
from ... import ui
from .. import services

id = "coreaudio"
service = services.DEVICE_CHANGES

# CoreAudio, via the C API. Four-character codes, as CoreAudio has always used.
_SYSTEM_OBJECT = 1  # kAudioObjectSystemObject
_GLOBAL = 1735159650   # 'glob'
_MAIN = 0              # kAudioObjectPropertyElementMain


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


_DEFAULT_OUT = _fourcc("dOut")   # kAudioHardwarePropertyDefaultOutputDevice
_DEFAULT_IN = _fourcc("dIn ")    # kAudioHardwarePropertyDefaultInputDevice


class _Address(ctypes.Structure):
    _fields_ = [
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    ]


def _load_coreaudio():
    try:
        path = ctypes.util.find_library("CoreAudio")
        return ctypes.CDLL(path) if path else None
    except Exception:
        return None


_CA = _load_coreaudio()


def available() -> Availability:
    """Importing this module never fails; loading the framework can.

    `_load_coreaudio` already answers `None` rather than raising, which is
    what keeps this module importable on a machine whose CoreAudio will
    not load — `select.py`'s rule that a module in the build must import
    cleanly even where its OS library is absent, with the check here.
    """
    if _CA is None:
        return Availability.no(
            "CoreAudio could not be loaded through ctypes",
            hint="the default device cannot be read, so a device change "
                 "will not be noticed; restarting Ginu usually clears it")
    return Availability.yes()


def build() -> "CoreAudioDevices":
    return CoreAudioDevices()


def _default_device(selector: int) -> int | None:
    """The CoreAudio device ID currently serving as a default, or None."""
    if _CA is None:
        return None
    addr = _Address(selector, _GLOBAL, _MAIN)
    dev = ctypes.c_uint32(0)
    size = ctypes.c_uint32(ctypes.sizeof(dev))
    err = _CA.AudioObjectGetPropertyData(
        ctypes.c_uint32(_SYSTEM_OBJECT), ctypes.byref(addr),
        ctypes.c_uint32(0), None, ctypes.byref(size), ctypes.byref(dev),
    )
    return dev.value if err == 0 else None


def current_devices() -> tuple[int | None, int | None]:
    """(input, output) device IDs. Either may be None if CoreAudio won't say."""
    return _default_device(_DEFAULT_IN), _default_device(_DEFAULT_OUT)


_DEVICE_UID = _fourcc("uid ")    # kAudioDevicePropertyDeviceUID
_DEVICE_NAME = _fourcc("lnam")   # kAudioObjectPropertyName

_UTF8 = 0x08000100               # kCFStringEncodingUTF8


def _load_corefoundation():
    """CoreFoundation, for the two calls that turn a CFStringRef into text.

    A separate handle from CoreAudio's because it is a separate framework
    and because the failure modes are separate: a machine whose CoreAudio
    loads and whose CoreFoundation does not is not a machine, but the code
    that reads the device table should not have to assume that to stay
    honest. `None` here means the string properties answer `None`, which
    is a reading the callers already handle.
    """
    try:
        path = ctypes.util.find_library("CoreFoundation")
        if not path:
            return None
        cf = ctypes.CDLL(path)
    except Exception:
        return None
    # argtypes, explicitly. CFStringGetCString returns a `Boolean`, which
    # is an unsigned char: read through ctypes' default int restype its
    # upper bytes are whatever was in the register, and a failed decode
    # would read as success.
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p,
                                      ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None
    return cf


_CF = _load_corefoundation()

#: Long enough for any device name or UID CoreAudio has produced; a name
#: that overflows it reads as "CoreAudio won't say" rather than as a
#: truncated identity, because a truncated id is worse than no id
#: (ADR 0035 — an id that fails to resolve must refuse, not default wider).
_STRING_MAX = 1024


def _string_property(device_id: int, selector: int) -> str | None:
    """A CoreAudio string property for `device_id`, or None if it won't say.

    What comes back in the out-parameter is a **CFStringRef**, not a C
    string — a retained CoreFoundation object the caller owns. Casting it
    to `c_char_p` (which is what this did before T2.2 gave it a caller)
    reads the object header as text and answers `None` every time, so both
    `device_uid` and `device_name` were silently blank on every Mac. They
    had no production caller to notice; `DeviceChanges.current()` is that
    caller, and a device service that cannot name a device is not one.

    `CFRelease` is not optional here: `AudioObjectGetPropertyData` hands
    back a +1 reference, and this is called on every device change.
    """
    if _CA is None or _CF is None:
        return None
    addr = _Address(selector, _GLOBAL, _MAIN)
    val = ctypes.c_void_p()
    size = ctypes.c_uint32(ctypes.sizeof(val))
    err = _CA.AudioObjectGetPropertyData(
        ctypes.c_uint32(device_id), ctypes.byref(addr),
        ctypes.c_uint32(0), None, ctypes.byref(size), ctypes.byref(val))
    if err != 0 or not val.value:
        return None
    try:
        buf = ctypes.create_string_buffer(_STRING_MAX)
        if not _CF.CFStringGetCString(val, buf, _STRING_MAX, _UTF8):
            return None
        return buf.value.decode("utf-8") or None
    except Exception:
        return None
    finally:
        try:
            _CF.CFRelease(val)
        except Exception:
            pass


def device_uid(device_id: int) -> str | None:
    """The CoreAudio UID for `device_id` — stable across re-enumeration.

    A CoreAudio device ID is an index into one enumeration of the device
    table: when the table is rebuilt underneath us (AirPods connect or leave)
    the surviving devices get *new* IDs, so an ID held across the change goes
    stale. The UID is assigned once per physical device and survives the
    rebuild — it is the identity a binding should be tracked by, with the
    name as fallback where CoreAudio won't supply one.
    """
    return _string_property(device_id, _DEVICE_UID)


def device_name(device_id: int) -> str | None:
    """The CoreAudio name for `device_id`."""
    return _string_property(device_id, _DEVICE_NAME)


# --- is this output a loudspeaker, or is it in someone's ear? --------------
# `DeviceRef.loudspeaker`'s three values, answered from CoreAudio rather than
# from a device name (ADR 0035, `coupling.py`'s docstring records what a name
# cost). Two properties, in this order, because neither alone
# is enough:
#
# `kAudioDevicePropertyTransportType` ('tran') sorts devices by how they are
# attached. The full set in `AudioHardwareBase.h` is wider than the guess
# anyone writes from memory — read off this machine , the three
# devices present answered `bltn`, `bltn`, `virt` — so the ones named below
# are named, and every other code answers `None` rather than being folded
# into a default.
#
# The trap the transport type alone walks into: **`bltn` is BOTH the built-in
# speakers and the headphone jack.** On this Mac the built-in output reports
# transport `bltn`, and a pair of wired headphones in the jack reports `bltn`
# too — Apple treats the jack as built-in hardware, which it is. So "not
# built-in" can never mean "isolated", and neither can "built-in" mean
# "loudspeaker".
#
# `kAudioDevicePropertyDataSource` ('ssrc') is what separates them: on the
# built-in output it reads `ispk` (internal speaker) or `hdpn` (headphones),
# from `IOAudioTypes.h`'s output port subtypes. Confirmed live on this
# machine: the built-in output reads `ispk` and the built-in input `imic`.
#
# The cases deliberately left `None`, each for a stated reason:
#
# - `blue`/`blea` (Bluetooth) — AirPods and an Anker SoundCore desk speaker
#   are the same transport type. `~/.vori/coupling.json` on this machine has
#   held an entry for each, which is the evidence that this is a real pair of
#   cases and not a hypothetical. Undecidable here; measured instead.
# - `usb ` — a USB headset and a USB desk speaker, same problem. A USB
#   speaker is as coupled as the built-in one, so collapsing "not built-in"
#   into "isolated" would switch the canceller off on a loudspeaker.
# - `virt`/`grup` (virtual, aggregate) — Camo, Loopback, BlackHole, an
#   aggregate of several devices. What comes out the far end is unknowable
#   from here by construction.
#
# `hdmi`, `dprt`, `airp` and `thun` are the other direction and ARE decided:
# every one of them terminates in a speaker in a room. A display, a TV, an
# AirPlay speaker. None of them is something a person wears.

_TRANSPORT_TYPE = _fourcc("tran")   # kAudioDevicePropertyTransportType
_DATA_SOURCE = _fourcc("ssrc")      # kAudioDevicePropertyDataSource
_OUT_SCOPE = _fourcc("outp")        # kAudioDevicePropertyScopeOutput

_BUILT_IN = _fourcc("bltn")

#: Transport types that always terminate in a speaker radiating into a room.
_ALWAYS_LOUDSPEAKER = frozenset({
    _fourcc("hdmi"),    # a display or a TV
    _fourcc("dprt"),    # DisplayPort, same
    _fourcc("airp"),    # AirPlay — another room's speaker, but a room's
    _fourcc("thun"),    # a Thunderbolt dock's line out
})

#: Output data sources on the built-in device, from `IOAudioTypes.h`.
_SOURCE_INTERNAL_SPEAKER = _fourcc("ispk")
_SOURCE_EXTERNAL_SPEAKER = _fourcc("espk")
_SOURCE_HEADPHONES = _fourcc("hdpn")


def _u32_property(device_id: int, selector: int, scope: int = _GLOBAL) -> int | None:
    """A CoreAudio `UInt32` property, or None if it won't say.

    Unsupported is the common answer, not an error: most devices have no
    data source, and a transport type of `kAudioDeviceTransportTypeUnknown`
    is itself reported as 0. Both come back None here, which the caller
    reads as "the OS did not say".
    """
    if _CA is None:
        return None
    addr = _Address(selector, scope, _MAIN)
    val = ctypes.c_uint32(0)
    size = ctypes.c_uint32(ctypes.sizeof(val))
    err = _CA.AudioObjectGetPropertyData(
        ctypes.c_uint32(device_id), ctypes.byref(addr),
        ctypes.c_uint32(0), None, ctypes.byref(size), ctypes.byref(val))
    if err != 0 or val.value == 0:
        return None
    return val.value


def transport_type(device_id: int) -> int | None:
    """`kAudioDevicePropertyTransportType` as its raw four-char code."""
    return _u32_property(device_id, _TRANSPORT_TYPE)


def output_data_source(device_id: int) -> int | None:
    """`kAudioDevicePropertyDataSource` on the output scope, raw."""
    return _u32_property(device_id, _DATA_SOURCE, _OUT_SCOPE)


def is_loudspeaker(device_id: int) -> bool | None:
    """`DeviceRef.loudspeaker` for one output device — see the block above.

    `None` wherever the two properties do not settle it, which is most of
    the interesting hardware. That is the honest answer and the caller has
    somewhere to go with it (`coupling.detect()` measures), where a guess
    would be cached as a verdict.
    """
    tran = transport_type(device_id)
    if tran is None:
        return None
    if tran == _BUILT_IN:
        source = output_data_source(device_id)
        if source in (_SOURCE_INTERNAL_SPEAKER, _SOURCE_EXTERNAL_SPEAKER):
            return True
        if source == _SOURCE_HEADPHONES:
            return False
        # Built-in, but it won't name the transducer. Older Macs expose the
        # jack as a data source on this same device rather than as a device
        # of its own, so an absent source here is genuinely ambiguous
        # between the speaker and the jack.
        return None
    if tran in _ALWAYS_LOUDSPEAKER:
        return True
    return None


# --- every device, for the picker -------------------------------------------
#
# `kAudioHardwarePropertyDevices` ('dev#') on the system object lists every
# device the HAL knows, in both directions; a device is an input when it has
# streams on the input scope ('stm#' on 'inpt') and an output when it has them
# on the output scope. Read through the same ctypes handle as everything above,
# not PortAudio, for the reason in the module docstring: PortAudio's table is a
# snapshot from initialisation.

_DEVICES = _fourcc("dev#")          # kAudioHardwarePropertyDevices
_STREAMS = _fourcc("stm#")          # kAudioDevicePropertyStreams
_IN_SCOPE = _fourcc("inpt")         # kAudioDevicePropertyScopeInput

#: Transport type codes → the picker's label. Unlisted codes are "" — the OS
#: said something, but nothing the label can usefully repeat.
_TRANSPORT_LABELS = {
    _BUILT_IN: "built-in",
    _fourcc("blue"): "bluetooth",
    _fourcc("blea"): "bluetooth",       # Bluetooth LE
    _fourcc("usb "): "usb",
    _fourcc("hdmi"): "hdmi",
    _fourcc("dprt"): "displayport",
    _fourcc("airp"): "airplay",
    _fourcc("thun"): "thunderbolt",
    _fourcc("virt"): "virtual",
    _fourcc("grup"): "aggregate",
}


def _property_size(object_id: int, selector: int, scope: int = _GLOBAL) -> int | None:
    if _CA is None:
        return None
    addr = _Address(selector, scope, _MAIN)
    size = ctypes.c_uint32(0)
    err = _CA.AudioObjectGetPropertyDataSize(
        ctypes.c_uint32(object_id), ctypes.byref(addr),
        ctypes.c_uint32(0), None, ctypes.byref(size))
    return size.value if err == 0 else None


def _all_device_ids() -> list[int] | None:
    """Every CoreAudio device id now present, or None if CoreAudio won't say.

    None, not an empty list: "the read failed" and "no devices" are
    different statements and `available()` reports them differently.
    """
    size = _property_size(_SYSTEM_OBJECT, _DEVICES)
    if size is None:
        return None
    count = size // ctypes.sizeof(ctypes.c_uint32)
    if count == 0:
        return []
    ids = (ctypes.c_uint32 * count)()
    addr = _Address(_DEVICES, _GLOBAL, _MAIN)
    got = ctypes.c_uint32(size)
    err = _CA.AudioObjectGetPropertyData(
        ctypes.c_uint32(_SYSTEM_OBJECT), ctypes.byref(addr),
        ctypes.c_uint32(0), None, ctypes.byref(got), ids)
    if err != 0:
        return None
    return list(ids)[:got.value // ctypes.sizeof(ctypes.c_uint32)]


def _stream_count(device_id: int, scope: int) -> int | None:
    size = _property_size(device_id, _STREAMS, scope)
    return None if size is None else size // ctypes.sizeof(ctypes.c_uint32)


def transport_label(device_id: int) -> str:
    """`DeviceRef.transport` for one device; empty when unnamed or unknown."""
    code = transport_type(device_id)
    return _TRANSPORT_LABELS.get(code, "") if code is not None else ""


def id_for_uid(uid: str) -> int | None:
    """The CoreAudio device id carrying `uid`, or None.

    The reverse of `device_uid`, for the callers that hold a stored UID and
    need the live device. An exact match on the UID only — a UID that is not
    in the table today resolves to nothing, never to a neighbour (ADR 0035).
    """
    if not uid:
        return None
    for dev in _all_device_ids() or ():
        if device_uid(dev) == uid:
            return dev
    return None


def _device_set() -> frozenset | None:
    """The UIDs of every device present, or None if CoreAudio won't say.

    A device whose UID will not read is counted by its id so it still
    registers as arriving. None means "unknown", never "empty": the poller
    then compares defaults alone, as it always has.
    """
    ids = _all_device_ids()
    if ids is None:
        return None
    return frozenset(device_uid(i) or f"#{i}" for i in ids)


class DeviceWatcher:
    """Poll the default devices and the set of devices; call back when
    either changes.

    A device appearing or leaving with the defaults untouched fires the
    callback too, with `before == now` — the session decides whether that
    is worth a rebuild (`devices.device_event_action`).

    Polling rather than a CoreAudio listener callback because a listener has to
    be serviced on a run loop, and this process doesn't have one. A property read
    every second is genuinely cheap — it's a couple of microseconds into the HAL,
    not a device enumeration.
    """

    def __init__(self, on_change) -> None:
        self._on_change = on_change
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: tuple[int | None, int | None] = (None, None)
        self._seen_set: frozenset | None = None

    @property
    def available(self) -> bool:
        return _CA is not None

    def start(self) -> None:
        if not self.available:
            return
        self._seen = current_devices()
        self._seen_set = _device_set()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _moved(self, now, now_set) -> bool:
        """Did the defaults move, or the set of devices change?"""
        if now != self._seen and now != (None, None):
            return True
        return (now_set is not None and self._seen_set is not None
                and now_set != self._seen_set)

    def _loop(self) -> None:
        # Give the change a moment to settle before acting. A handover is not
        # atomic — the default can land on the built-in speakers for a beat on
        # its way somewhere else, and reopening against that intermediate state
        # means doing the whole thing twice and hearing both.
        settle = CFG.DEVICE_SETTLE_MS / 1000
        while not self._stop.wait(CFG.DEVICE_POLL_MS / 1000):
            now, now_set = current_devices(), _device_set()
            if not self._moved(now, now_set):
                continue
            time.sleep(settle)
            now, now_set = current_devices(), _device_set()
            if now == (None, None):
                now = self._seen
            if not self._moved(now, now_set):
                continue
            before, self._seen = self._seen, now
            if now_set is not None:
                self._seen_set = now_set
            try:
                self._on_change(before, now)
            except (KeyboardInterrupt, GeneratorExit):
                raise
            except BaseException as e:          # noqa: BLE001 — see below
                # DEBUG-only here meant a device-change handler that throws
                # leaves no trace anywhere — device-change-diagnosis.md §6
                # named this an unfixed hazard even after ruling it out for
                # the incident it investigated, because the next exception
                # here has nothing on disk to prove it happened.
                #
                # `BaseException`, widened. `except Exception` here
                # was the second of two guards that both read as total and
                # both missed the same thing: `coupling.device_key()` raised
                # `SystemExit` out of the rebuild, this clause did not catch
                # it, and `threading` then discarded it without a traceback.
                # This loop — the only thing that notices a device moving —
                # died silently and a restart was the only way back.
                #
                # The portable guard is `devices.DeviceWatcher._changed`, and
                # in production it catches first. This one stays because the
                # thread is started here and the loop that must survive is
                # this one: a target registered by anything other than that
                # wrapper still must not be able to kill it.
                ui.event("error", f"[devices] handler failed: "
                                  f"{e.__class__.__name__}: {e}", ui.QUIET)


def _ref(device_id: int | None,
         output: bool = False) -> services.DeviceRef | None:
    """One CoreAudio device as the seam's `DeviceRef`, or None.
    The UID is the id when CoreAudio supplies one. Where it does not, the
    name becomes the id **and `name_only` says so** (Assumption 45), so a
    consumer applying ADR 0035's refusal rule knows it is holding a weaker
    guarantee rather than trusting an id that was never one — which is the
    exact shape of the stale-cache failure `coupling.py`
    records.

    `output` asks for `loudspeaker` to be filled in. Only on the output:
    the question is whether OUR sound enters the room, which is a property
    of the thing rendering it and of nothing on the capture side.
    """
    if device_id is None:
        return None
    uid = device_uid(device_id)
    name = device_name(device_id) or ""
    speaker = is_loudspeaker(device_id) if output else None
    transport = transport_label(device_id)
    if uid:
        return services.DeviceRef(id=uid, name=name, loudspeaker=speaker,
                                  transport=transport)
    if name:
        return services.DeviceRef(id=name, name=name, name_only=True,
                                  loudspeaker=speaker, transport=transport)
    return None


class CoreAudioDevices:
    """The `DeviceChanges` service over the poller above.

    `build()` starts nothing: the poller's thread is `start()`'s side
    effect and `stop()`'s to undo, so selecting the service at boot costs
    a `CDLL` handle and no thread.

    The callback the interface promises takes no arguments. What changed
    is read back through `current()` by whoever cares, which is what keeps
    one statement of "the current device" instead of two — the poller's
    own `(before, now)` is a pair of CoreAudio *indices*, and handing
    those across the seam would export the identity mistake this service
    exists to contain.
    """

    id = "coreaudio"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._watcher: DeviceWatcher | None = None

    def start(self, on_change) -> None:
        with self._lock:
            if self._watcher is not None:
                return
            watcher = DeviceWatcher(lambda before, now: on_change())
            watcher.start()
            self._watcher = watcher

    def stop(self) -> None:
        with self._lock:
            watcher, self._watcher = self._watcher, None
        if watcher is not None:
            watcher.stop()

    def current(self) -> services.DevicePair:
        in_id, out_id = current_devices()
        pair = services.DevicePair(input=_ref(in_id),
                                   output=_ref(out_id, output=True))
        if pair.input is None and pair.output is None:
            return services.DevicePair(
                why="CoreAudio named no default input or output device")
        return pair

    def available(self) -> services.DeviceListing:
        """Every input and output device now present; never raises.

        A device with neither a UID nor a name cannot be told apart from
        another or shown to a person, so it is left out (`_ref` answers
        None for it). A CoreAudio failure of any kind is an empty listing
        with the reason, not an exception.
        """
        try:
            ids = _all_device_ids()
            if ids is None:
                return services.DeviceListing(
                    why="CoreAudio would not list its devices")
            inputs: list[services.DeviceRef] = []
            outputs: list[services.DeviceRef] = []
            for dev in ids:
                if (_stream_count(dev, _IN_SCOPE) or 0) > 0:
                    ref = _ref(dev)
                    if ref is not None:
                        inputs.append(ref)
                if (_stream_count(dev, _OUT_SCOPE) or 0) > 0:
                    ref = _ref(dev, output=True)
                    if ref is not None:
                        outputs.append(ref)
            return services.DeviceListing(inputs=tuple(inputs),
                                          outputs=tuple(outputs))
        except Exception as e:      # noqa: BLE001 — a listing never raises
            return services.DeviceListing(
                why=f"CoreAudio failed while listing devices: "
                    f"{e.__class__.__name__}: {e}")
