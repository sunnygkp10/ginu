"""PortAudio device resolution and plain stream I/O — still `sounddevice`
backed, carried here rather than deleted, for two reasons that are each
someone else's row.

**Named-device selection has nowhere else to go yet.** `AudioDevice.start()`
(design.md §2.11.1) takes a `DeviceId` pair, but `coreaudio_vpio`'s own
docstring (`darwin/audio.py`) says plainly that it does not resolve them —
`aec_io.swift` always binds the built-in hardware, and a Bluetooth headset
renegotiating into a call profile mid-open is exactly why. So `CFG.
INPUT_DEVICE`/`OUTPUT_DEVICE` set to a specific device, and `CFG.
SPEAKER_MODE=False`'s "no canceller in this configuration" leg
(`session._rebuild_audio_path`), have no seam-side implementation to move
onto today. Neither config knob appears anywhere in design.md §2.11 — that
tradeoff (drop them, or extend the interface) is a product decision: see
ADR 0039 for the in-app device chooser and the choice's storage.
**`vori/coupling.py`'s two sites are T2.8's**, named in its own row: the
cache key becomes the live pair's ids (it carried `audio.id`
too until, FR-35 as amended), which is a real rework of
`device_key()`/`measure()`, not a relocation. Until that lands, `coupling.py`
keeps calling `config.resolve_device` and needs the same int index back it always got.

What moved here, unchanged: exactly the `sounddevice` calls
`config.resolve_device`, `config.device_name` and `config.output_owned_input`
used to make directly, plus `Ears`'s and `Mouth`'s plain-stream open and
`VoiceSession._refresh_portaudio`'s device-table refresh. Every function
below is the old function body, unmoved logic, so that nothing above the
seam constructs a PortAudio object even though it still — for now — hands
back a PortAudio index. `config.py`/`ears.py`/`mouth.py`/`session.py` call
these instead of importing `sounddevice` themselves.
"""
from __future__ import annotations

import contextlib
import sys
import threading
import time
from typing import Callable

from ._sounddevice import import_sounddevice

__all__ = [
    "resolve_index", "index_for_name", "leg_spec", "device_display_name", "owned_input_name",
    "open_input_stream", "open_output_stream", "refresh_device_table",
    "has_input_device", "has_output_device", "load_error",
]


#: One lock for every call that touches PortAudio's host API. PortAudio is
#: not safe to open a stream while `Pa_Terminate`/`Pa_Initialize` rebuild
#: the device table under it: the earlier SIGSEGV in `Pa_OpenStream` came
#: 38 ms after another thread began `refresh_device_table()`. Re-entrant because
#: `device_display_name` -> `resolve_index` and `_has_device` nest.
_PA_LOCK = threading.RLock()


@contextlib.contextmanager
def _pa_locked(what: str):
    """Hold `_PA_LOCK`, but never wait for it unbounded: past
    `CFG.PORTAUDIO_LOCK_WAIT_S` raise an ordinary `RuntimeError`, which the
    existing `output_open_failed`/`input_open_failed` reporting already
    handles. A queue, not a deadlock."""
    from ..config import CFG
    wait = float(CFG.PORTAUDIO_LOCK_WAIT_S)
    if not _PA_LOCK.acquire(timeout=wait):
        raise RuntimeError(
            f"audio is busy (another audio call held PortAudio for "
            f"{wait:g}s while {what})")
    try:
        yield
    finally:
        _PA_LOCK.release()


class _LockedStream:
    """A PortAudio stream whose lifecycle calls (`start`/`stop`/`close`/
    `__enter__`/`__exit__`) take the process-wide lock. `write` and the
    capture callback deliberately do not: they run for the stream's whole
    life, and a refresh only happens once every stream is closed. Anything
    else (`active`, `samplerate`, ...) passes straight through."""

    def __init__(self, stream):
        self._stream = stream

    def start(self):
        with _pa_locked("starting a stream"):
            return self._stream.start()

    def stop(self):
        with _pa_locked("stopping a stream"):
            return self._stream.stop()

    def close(self):
        with _pa_locked("closing a stream"):
            return self._stream.close()

    def __enter__(self):
        with _pa_locked("starting a stream"):
            self._stream.__enter__()
        return self

    def __exit__(self, *exc):
        with _pa_locked("closing a stream"):
            return self._stream.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def resolve_index(spec: str, want_input: bool, *, fallback: bool = False):
    """`config.resolve_device`'s old body, verbatim. Returns an int index,
    or None for "system default". Raises SystemExit on a missing named
    device unless `fallback` asks for the mid-session degrade instead."""
    if not spec:
        return None
    try:
        return int(spec)
    except ValueError:
        pass
    sd = import_sounddevice()

    needle = spec.lower()
    with _pa_locked("resolving a device"):
        devices = list(sd.query_devices())
    for i, d in enumerate(devices):
        channels = d["max_input_channels"] if want_input else d["max_output_channels"]
        if channels > 0 and needle in d["name"].lower():
            return i
    if fallback:
        from .. import ui
        ui.event(
            "error",
            f"   {'input' if want_input else 'output'} device {spec!r} is "
            f"gone — falling back to the system default",
            ui.QUIET,
        )
        return None
    raise SystemExit(
        f"no {'input' if want_input else 'output'} device matching {spec!r} — "
        f"run: python scripts/devices.py"
    )


def _on_linux() -> bool:
    """Where `leg_spec` takes the sound-server route instead of resolving a
    PortAudio index. A function so the tests that drive the index route (the
    Mac / Windows one) can pin it, instead of passing only on a Mac."""
    return sys.platform.startswith("linux")


def index_for_name(name: str, want_input: bool) -> int | None:
    """The PortAudio index of the one device named exactly `name` in this
    direction. `None` on zero or several matches — never a substring match,
    never a guess between two rows that read the same (design §3.3)."""
    if not name:
        return None
    sd = import_sounddevice()
    with _pa_locked("resolving a chosen device"):
        devices = list(sd.query_devices())
    key = "max_input_channels" if want_input else "max_output_channels"
    hits = [i for i, d in enumerate(devices)
            if d[key] > 0 and str(d["name"]) == name]
    return hits[0] if len(hits) == 1 else None


#: Linux only. `leg_spec` resolves a chosen node to the sound-server bridge
#: PCM and leaves the environment that aims the open at that node here, per
#: direction; the matching `open_*_stream` consumes it and sets it around
#: that one open. A device index cannot carry it: the open takes an int.
#: Stale after `_ROUTE_TTL_S` so a leg that was resolved but never opened
#: (no device, say) cannot route some later, unrelated open.
_pending_route: dict[bool, tuple[dict[str, str], float]] = {}
_ROUTE_TTL_S = 30.0
_route_lock = threading.Lock()


def _stage_route(want_input: bool, env: dict[str, str] | None) -> None:
    with _route_lock:
        if env:
            _pending_route[want_input] = (env, time.monotonic())
        else:
            _pending_route.pop(want_input, None)


def _take_route(want_input: bool) -> dict[str, str] | None:
    with _route_lock:
        staged = _pending_route.pop(want_input, None)
    if staged is None or time.monotonic() - staged[1] > _ROUTE_TTL_S:
        return None
    return staged[0]


def _linux_leg(ref, want_input: bool) -> tuple[str, str] | None:
    """`(spec, attempted)` for a chosen node on Linux, or `None` when it
    cannot be reached.

    PortAudio here is ALSA-only: it lists the bridge PCMs (`pulse`,
    `pipewire`, `default`) and raw cards, never a sound-server node by its
    description, so `index_for_name` cannot find a PipeWire device. The
    bridge is opened instead, with the node pinned by environment for the
    length of the open (`route_env`). No bridge row means no way to aim the
    stream, which is `None`, never the wrong device."""
    from .linux import route_env
    sd = import_sounddevice()
    with _pa_locked("resolving a chosen device"):
        rows = [dict(d, index=i) for i, d in enumerate(sd.query_devices())]
    idx = route_env.bridge_index(
        rows, "max_input_channels" if want_input else "max_output_channels")
    if idx is None or not ref or not ref.id:
        return None
    env = (route_env.route_environment(source=ref.id, node=ref.id) if want_input
           else route_env.route_environment(sink=ref.id, node=ref.id))
    _stage_route(want_input, env)
    return str(idx), f"{ref.name or ref.id} (node {ref.id} via {rows[idx]['name']}, index {idx})"


def leg_spec(system_spec: str, want_input: bool) -> tuple[str, str]:
    """`(spec, attempted)` for one plain leg about to open.

    `spec` is what `resolve_index`/`has_*_device` take; `attempted` names
    what is being opened, for the open-failure log. A leg the person chose
    resolves to that device's PortAudio index; one that cannot be resolved
    logs `device_choice_unresolved` and opens the default. Any other leg
    returns `system_spec` untouched. Never raises."""
    attempted = str(system_spec)
    _stage_route(want_input, None)
    try:
        from .. import devices
        use = devices.in_use()
        source = use.input_source if want_input else use.output_source
        if source != devices.CHOSEN:
            return system_spec, attempted
        ref = use.pair.input if want_input else use.pair.output
        side = "input" if want_input else "output"
        if _on_linux():
            linux = _linux_leg(ref, want_input)
            if linux is not None:
                return linux
            idx = None
        else:
            idx = index_for_name(ref.name, want_input) if ref else None
        if idx is not None:
            return str(idx), f"{ref.name} (index {idx})"
        name = (ref.name or ref.id) if ref else "?"
        try:
            from .. import ui
            ui.event("error", f"   chosen {side} {name!r} matches no single "
                              f"audio device — using the default", ui.QUIET)
            from ..remote import log as remote_log
            remote_log.event("device_choice_unresolved", side=side,
                             device=name)
        except Exception:
            pass
    except Exception:       # noqa: BLE001 — a lookup never stops the open
        pass
    return system_spec, attempted


def device_display_name(spec: str, want_input: bool) -> str:
    """`config.device_name`'s old body, verbatim."""
    sd = import_sounddevice()

    try:
        idx = resolve_index(spec, want_input=want_input)
    except SystemExit:
        return spec or "default"
    with _pa_locked("naming a device"):
        if idx is None:
            default = sd.default.device[0 if want_input else 1]
            idx = default if isinstance(default, int) else -1
        if idx is None or idx < 0:
            return "default"
        try:
            return str(sd.query_devices(idx)["name"])
        except Exception:
            return "default"


def owned_input_name(output_spec: str) -> str | None:
    """`config.output_owned_input`'s old body, verbatim, taking the output
    spec as a parameter instead of reading `CFG` itself."""
    sd = import_sounddevice()

    out_name = device_display_name(output_spec, want_input=False)
    if not out_name or out_name == "default":
        return None
    with _pa_locked("listing devices"):
        devices = list(sd.query_devices())
    for d in devices:
        if d["max_input_channels"] > 0 and str(d["name"]) == out_name:
            return out_name
    return None


@contextlib.contextmanager
def _routed_open(want_input: bool):
    """Pin the open to the node `leg_spec` staged for this direction, if any.
    Nothing staged (every other platform, and any leg nobody chose) enters
    and leaves without touching the environment."""
    env = _take_route(want_input)
    if not env:
        yield
        return
    from .linux import route_env
    with route_env.routed(env):
        yield


def open_input_stream(*, samplerate: int, blocksize: int,
                       callback: Callable, device):
    """`sd.InputStream(...)`, unchanged, so `ears.py` never imports
    `sounddevice` to open its plain capture leg."""
    sd = import_sounddevice()

    with _pa_locked("opening the microphone"), _routed_open(True):
        return _LockedStream(sd.InputStream(
            samplerate=samplerate, channels=1, dtype="float32",
            blocksize=blocksize, callback=callback, device=device,
        ))


def open_output_stream(*, samplerate: int, blocksize: int, device):
    """`sd.OutputStream(...)`, unchanged, so `mouth.py` never imports
    `sounddevice` to open its plain playback leg."""
    sd = import_sounddevice()

    with _pa_locked("opening the speaker"), _routed_open(False):
        return _LockedStream(sd.OutputStream(
            samplerate=samplerate, channels=1, dtype="float32",
            blocksize=blocksize, device=device,
        ))


#: Set by `_has_device` whenever `import_sounddevice()` itself is what
#: failed — PortAudio not loading at all (a missing DLL, a wrong-arch
#: binary) — as opposed to loading fine and simply finding no device.
#: `_has_device` collapses both into a plain `False`, on purpose, so this
#: is the only way a caller recovers *which* of the two happened; cleared
#: back to `None` the next time an import succeeds, so a device that
#: reappears (PortAudio re-initialised, a DLL now on PATH) stops being
#: reported as a load failure.
_load_error: Exception | None = None


def load_error() -> Exception | None:
    """The exception from the most recent failed `import_sounddevice()`
    inside `has_input_device`/`has_output_device`, or `None` if PortAudio
    loaded fine (whether or not a device was found). Read this right after
    calling one of those two and getting `False` back, to tell "PortAudio
    itself won't load" apart from "PortAudio loaded but there is no
    device" — `_has_device` never raises, so this is the only way to see
    the distinction (G4)."""
    return _load_error


def _has_device(spec: str, *, want_input: bool) -> bool:
    """Cheap, side-effect-free check: does `spec` (a named device, or ``""``
    for the system default) resolve to a real device this box can actually
    open? Never raises — a machine that cannot even answer the question
    reads as "no device" rather than propagating whatever asking about it
    happened to throw. `load_error()` afterward says whether that "no
    device" was actually "PortAudio would not load at all".
    Exists so `Ears.start()` and `Mouth._run_output_stream` can tell "no
    default input/output device" apart from every other way
    `sd.InputStream`/`sd.OutputStream` can fail, and say so plainly instead
    of surfacing PortAudio's own `query_devices(-1)` error — the headless
    Windows Server crash (input side) and its output-side twin, a 749-attempt
    hot loop against the same absent default device.
    """
    global _load_error

    try:
        sd = import_sounddevice()
    except Exception as e:
        # `import_sounddevice()` used to be called before this function's
        # own `try` even started, so a load failure (an OSError from a
        # missing or wrong-architecture PortAudio DLL) escaped straight
        # past the "never raises" contract onto whichever caller happened
        # to have no guard of its own around the check itself (G4).
        _load_error = e
        return False
    _load_error = None

    try:
        with _pa_locked("checking for a device"):
            idx = resolve_index(spec, want_input=want_input, fallback=True)
            if idx is None:
                idx = sd.default.device[0 if want_input else 1]
            if idx is None or idx < 0:
                return False
            info = sd.query_devices(idx)
    except Exception:
        return False
    channels = info.get(
        "max_input_channels" if want_input else "max_output_channels", 0)
    return channels > 0


def has_input_device(spec: str) -> bool:
    """Is there a real, openable input device behind `spec` (or the system
    default, for ``""``) right now?"""
    return _has_device(spec, want_input=True)


def has_output_device(spec: str) -> bool:
    """Is there a real, openable output device behind `spec` (or the system
    default, for ``""``) right now?"""
    return _has_device(spec, want_input=False)


def refresh_device_table() -> tuple[Exception | None, Exception | None]:
    """`sd._terminate()` then `sd._initialize()`, each in its own `try` for
    the reason `session._refresh_portaudio`'s docstring gives: sharing one
    block meant a raise from the first skipped the second outright. Returns
    `(terminate_error, initialize_error)` rather than logging itself, so
    the caller keeps deciding how loudly each failure is reported."""
    sd = import_sounddevice()

    terminate_err: Exception | None = None
    initialize_err: Exception | None = None
    # Held across BOTH calls: an opener must see the table before the
    # terminate or after the initialise, never between.
    with _pa_locked("refreshing the device table"):
        try:
            sd._terminate()
        except Exception as e:
            terminate_err = e
        try:
            sd._initialize()
        except Exception as e:
            initialize_err = e
    return terminate_err, initialize_err
