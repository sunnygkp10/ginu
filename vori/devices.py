"""Notice when the audio device changes underneath us.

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

**How the reading is taken is the platform seam's** (`DeviceChanges`,
design §1.2). On macOS it is still CoreAudio directly, through ctypes,
rather than PortAudio — the reason, and the poller, are unchanged in
`vori/platform/darwin/devices.py`. Windows reads
`IMMNotificationClient`'s default-device callback and Linux the
PipeWire/Pulse default sink-source change; none of that is visible from
here, and nothing above this line may name an audio API to find out what
the current device is.
**This service owns the statement "what the current device is"** (FR-32,
§2.11.7). `current()` is that statement. The audio unit reports the pair
it was *given*, in this vocabulary, and never resolves a device itself —
two owners of that fact is how the stale-cache failure got
written twice.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from . import ui
from .capability import is_absent, reason_of
from .platform import select as platform_select
from .platform import services as platform_services
from .platform.services import (  # noqa: F401 — re-export
    DeviceListing, DevicePair, DeviceRef)

__all__ = ["device_event_action", "DeviceListing", "DevicePair", "DeviceRef", "DeviceWatcher",
           "InUse", "current", "in_use", "input_ref_in_use", "mark_unavailable", "unavailable_ids",
           "clear_unavailable", "listing", "save_choice", "stored_choice", "resolve_by_identity",
           "resolve_choice", "set_choice_store", "stable_identity"]


def _service():
    return platform_select.use(platform_services.DEVICE_CHANGES)


def current() -> DevicePair:
    """The current default input and output, as ids with names attached.

    Never raises and never guesses: a machine whose OS will not say gets a
    pair of `None`s with the reason in `why`, which is a different answer
    from a machine with no devices and is reported as one.
    """
    service = _service()
    if is_absent(service):
        return DevicePair(why=reason_of(service) or "")
    return service.current()


def listing() -> DeviceListing:
    """Every device the OS offers, by direction. Never raises."""
    service = _service()
    if is_absent(service):
        return DeviceListing(supported=False, why=reason_of(service) or "")
    try:
        return service.available()
    except Exception as e:      # noqa: BLE001
        return DeviceListing(supported=False, why=f"{e.__class__.__name__}: {e}")


# Where a leg's device came from. `system`: nothing was chosen, this is the OS
# default. `chosen`: the person's pick, present and usable. `fallback`: a pick
# exists but cannot be used right now, so this is the default and `why` says so.
SYSTEM, CHOSEN, FALLBACK = "system", "chosen", "fallback"


@dataclass(frozen=True)
class InUse:
    """The pair vori should be on, and how each leg got there."""

    pair: DevicePair
    input_source: str = SYSTEM
    output_source: str = SYSTEM
    input_why: str = ""
    output_why: str = ""


def _resolve_leg(chosen: DeviceRef | None, listed, default: DeviceRef | None,
                 listing: DeviceListing, unavailable):
    """(ref, source, why) for one leg. `listed` is that direction's list."""
    if chosen is None:
        return default, SYSTEM, ""
    using = f"using the system default ({default})" if default else \
        "no system default either"
    if not listing.supported:
        return default, FALLBACK, (
            f"{chosen.name or chosen.id} cannot be selected "
            f"({listing.why or 'not supported here'}) — {using}")
    # The id is matched exactly, in this direction's list only — never by
    # name, never in the other direction's (ADR 0035).
    live = next((r for r in listed if r.id == chosen.id), None)
    if live is None:
        return default, FALLBACK, (
            f"{chosen.name or chosen.id} was disconnected — {using}")
    if chosen.id in unavailable:
        return default, FALLBACK, (
            f"{chosen.name or chosen.id} would not open — {using}")
    return live, CHOSEN, ""


def resolve_choice(choice: tuple[DeviceRef | None, DeviceRef | None],
                   listing: DeviceListing, default_pair: DevicePair,
                   unavailable=()) -> InUse:
    """Pure: the pair in use, from the stored choice, what is present, and
    the system default. `choice` is `(input, output)` as `AudioChoice.get()`
    returns it; `unavailable` holds ids that are present but failed to open.

    With nothing chosen the answer is `default_pair` itself, untouched.
    """
    chosen_in, chosen_out = choice
    if chosen_in is None and chosen_out is None:
        return InUse(pair=default_pair)
    inp, in_src, in_why = _resolve_leg(
        chosen_in, listing.inputs, default_pair.input, listing, unavailable)
    out, out_src, out_why = _resolve_leg(
        chosen_out, listing.outputs, default_pair.output, listing, unavailable)
    return InUse(pair=DevicePair(input=inp, output=out, why=default_pair.why),
                 input_source=in_src, output_source=out_src,
                 input_why=in_why, output_why=out_why)


def _leg_state(use: InUse) -> tuple:
    """What a rebuild would actually change: per leg, the device id and
    whether it is the pick (`CHOSEN`) or something else."""
    return tuple((d.id if d is not None else None, src) for d, src in (
        (use.pair.input, use.input_source),
        (use.pair.output, use.output_source)))


def device_event_action(in_use_before: InUse, in_use_after: InUse) -> str:
    """Pure (plan C5): what a device-list or default-device event calls for.

    `"rebuild"` when a leg ends up on a different device or switches between
    chosen and fall-back — the chosen device left, came back, or (no pick)
    the system default moved. `"republish"` when the pair in use is the same
    but what the event changed is still visible (a pinned leg whose default
    moved, an unrelated hot-plug, a changed reason): refresh the list, tear
    nothing down. `"none"` when nothing differs at all. A pinned device that
    is back but still in `unavailable` stays a fall-back on the same device,
    so it is `"republish"`, never a rebuild loop (§3.6 #5).
    """
    if _leg_state(in_use_before) != _leg_state(in_use_after):
        return "rebuild"
    if in_use_before == in_use_after:
        return "none"
    return "republish"


_choice_store = None
_choice_lock = threading.Lock()


def set_choice_store(store) -> None:
    """Use `store` (an `AudioChoice`, or None to forget it) as the source of
    the stored pick. Tests and the session's start-up set this; otherwise
    the first `in_use()` reads the file once."""
    global _choice_store
    with _choice_lock:
        _choice_store = store


def _choice():
    global _choice_store
    with _choice_lock:
        if _choice_store is None:
            from .audio_choice import AudioChoice
            _choice_store = AudioChoice()
        return _choice_store.get()


def stored_choice() -> tuple[DeviceRef | None, DeviceRef | None]:
    """The stored (input, output) pick, `(None, None)` = follow the system."""
    return _choice()


def save_choice(kind: str, ref: DeviceRef | None) -> None:
    """Store a pick for one leg (`None` = follow the system) in the same
    store `stored_choice()` and `in_use()` read. Raises ValueError for an
    unknown kind; a file that cannot be written is the store's business."""
    _choice()                   # make sure a store exists
    with _choice_lock:
        store = _choice_store
    store.set(kind, ref)


_unavailable: dict[str, float] = {}     # device id -> monotonic expiry
_unavailable_lock = threading.Lock()


def mark_unavailable(ident: str, ttl: float | None = None) -> None:
    """Treat `ident` as present-but-unopenable for `ttl` seconds (default
    `CFG.DEVICE_CHOICE_RETRY_S`) so a half-connected device cannot cause a
    rebuild loop (plan §3.6). The stored choice is untouched. Never raises."""
    try:
        if ttl is None:
            from .config import CFG
            ttl = float(CFG.DEVICE_CHOICE_RETRY_S)
        with _unavailable_lock:
            _unavailable[ident] = time.monotonic() + ttl
    except Exception:       # noqa: BLE001
        pass


def unavailable_ids() -> frozenset:
    """The ids currently marked unopenable; expired marks are dropped."""
    now = time.monotonic()
    with _unavailable_lock:
        for k in [k for k, t in _unavailable.items() if t <= now]:
            del _unavailable[k]
        return frozenset(_unavailable)


def clear_unavailable() -> None:
    with _unavailable_lock:
        _unavailable.clear()


def in_use(unavailable=()) -> InUse:
    """The pair vori should be on: per leg the chosen device if one is stored
    and present, otherwise the system default.

    Never raises. With nothing chosen the pair is exactly `current()`'s,
    and the device list is not even read.
    """
    default = current()
    try:
        choice = _choice()
        if choice == (None, None):
            return InUse(pair=default)
        service = _service()
        listing = (DeviceListing(supported=False, why=reason_of(service) or "")
                   if is_absent(service) else service.available())
        return resolve_choice(choice, listing, default,
                              frozenset(unavailable) | unavailable_ids())
    except Exception as e:      # noqa: BLE001 — a resolver never takes audio down
        ui.event("error", f"[devices] in_use failed ({e.__class__.__name__}: "
                          f"{e}) — using the system default", ui.QUIET)
        return InUse(pair=default)


def input_ref_in_use(aec=None) -> DeviceRef | None:
    """The input that is actually feeding `Ears` right now, or None.

    `in_use().pair.input` is the input vori *should* be on. With a duplex
    canceller running (`aec`, the session's `AudioDevice`) the input can be a
    different one: on the Mac the helper is handed no input unless one was
    chosen and then binds its own ("prefer built-in", `darwin/audio.py`
    `_resolve_devices`), and on Linux it opens the echo-cancel source. That
    unit's `opened()` reports what it bound — a measurement where the helper
    printed one — so it wins whenever it says anything. The owner check keys
    voiceprints on this (per-mic plan §4.1, T3): a print must be matched
    against the mic that heard the voice, not the one the picker shows.

    Never raises. The name comes from the device list where the id is in it;
    otherwise the id stands in for it.
    """
    planned = in_use().pair.input
    if aec is None:
        return planned
    try:
        alive = getattr(aec, "alive", True)
        bound = (aec.opened()[0] or "") if alive else ""
    except Exception:       # noqa: BLE001 — a report never takes audio down
        bound = ""
    if not bound or (planned is not None and planned.id == bound):
        return planned
    try:
        for ref in listing().inputs:
            if ref.id == bound:
                return ref
    except Exception:       # noqa: BLE001
        pass
    return DeviceRef(id=bound, name=bound)


def stable_identity(uid: str | None, name: str | None) -> str | None:
    """The identity to track a device by: UID where available, else name.

    A device *index* is not an identity — it is a position in one
    enumeration of the device table, and the table is rebuilt whenever
    AirPods connect or leave (`platform/darwin/devices.device_uid` is the
    long version). Pure, so the re-resolution path can be tested without
    hardware.
    """
    return uid or name


def resolve_by_identity(devices, identity: str, want_input: bool) -> int | None:
    """The index `identity` occupies in a *fresh* `devices` table, or None.

    `devices` is `sounddevice.query_devices()` enriched with a `uid` key per
    row (None where the OS can't say). Matching is by UID first, then by
    name — the same order `stable_identity` builds from — so an identity
    captured at bind time re-resolves to the same physical device after the
    table has been rebuilt (which is when its index changed), and returns
    None (the caller falls back to the default and says so) when the device
    has genuinely left. Pure, so the re-enumeration scenario is testable
    with a list of dicts.
    """
    if not identity:
        return None
    for i, d in enumerate(devices):
        channels = d["max_input_channels"] if want_input else d["max_output_channels"]
        if channels <= 0:
            continue
        if d.get("uid") == identity:
            return i
        if d.get("name") == identity:
            return i
    return None


class DeviceWatcher:
    """Call back with `(before, after)` when either default device changes.

    The `DeviceChanges` interface promises a callback that takes no
    arguments — deliberately, because the implementations' notions of
    "what changed" are not comparable and only one of them could have been
    the seam's. The pair is assembled here instead, from `current()` on
    either side of the change, so every target says it the same way.

    Constructing one selects the service but starts nothing; `start()` is
    the only side effect and `stop()` undoes it. A machine with no
    implementation reads as `available == False` and every method is a
    no-op — the same inert watcher this class has always been where
    CoreAudio would not load.
    """

    def __init__(self, on_change) -> None:
        self._on_change = on_change
        self._service = _service()
        self._seen = DevicePair()
        self._started = False

    @property
    def available(self) -> bool:
        return not is_absent(self._service)

    def start(self) -> None:
        if not self.available or self._started:
            return
        self._seen = self._service.current()
        self._service.start(self._changed)
        self._started = True

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        self._service.stop()

    def _changed(self) -> None:
        """Read the new pair, hand it to the session — and survive it.

        The handler is `Session._on_device_change`, and everything it does
        (tear the audio path down, terminate and re-init PortAudio, play a
        chime into the room, spawn the canceller) happens on the platform's
        polling thread. A raise from there gets exactly one chance to be
        caught, and it has to be caught HERE rather than in each platform's
        loop, because this is the seam every implementation calls through —
        CoreAudio's poller, `IMMNotificationClient`, PipeWire — and only one
        of them can be read for whether it remembered to.

        `BaseException`, not `Exception`, and that is the whole point.
        `coupling.device_key()` can raise `SystemExit` out of the
        rebuild, past two `try/finally`s with no `except`, into the CoreAudio
        poller's `except Exception` — which is blind to it — and on into
        `threading`, which discards `SystemExit` from a non-main thread
        **silently**. No traceback, anywhere. The thread died, so no later
        device change was noticed for the life of the process, and a restart
        was the only cure. A watchdog that stops watching on the first bad
        rebuild stops watching at exactly the moment it was for.

        `self._seen` is advanced BEFORE the callback runs, deliberately: a
        handler that raises must not leave the same change pending, or the
        next poll re-fires it and the failure becomes a loop.

        `KeyboardInterrupt` still travels — that is a person asking to stop.
        """
        before, self._seen = self._seen, self._service.current()
        try:
            self._on_change(before, self._seen)
        except (KeyboardInterrupt, GeneratorExit):
            raise
        except BaseException as e:              # noqa: BLE001 — see docstring
            import traceback

            # QUIET and on the machine channel, both on purpose. The failure's
            # whole cost was that it wrote nothing: the one line that named it
            # came from the rebuild's own `finally`, and the death of the
            # thread that would have retried left no row at all. The traceback
            # goes out at DEBUG beside it so the next occurrence has the frames
            # without a QUIET screen carrying a stack dump.
            ui.event("error",
                     f"   the device-change handler failed "
                     f"({e.__class__.__name__}: {e}) — still watching",
                     ui.QUIET)
            ui.event("error",
                     "[devices] handler failed\n"
                     + "".join(traceback.format_exception(e)),
                     ui.DEBUG)
