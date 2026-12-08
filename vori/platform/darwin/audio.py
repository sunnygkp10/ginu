"""Speaker mode: full-duplex audio through Apple's echo canceller.

macOS's implementation of the eighth service (§2.11.1, §4.1, T2.6), moved
here from `vori/aec.py` — the class, its pipe protocol and its retry
discipline are that file's, unchanged.

Without this, the mic hears Kokoro and the session interrupts itself — which is
why the earphones-only rule exists. macOS ships the canceller FaceTime uses
(VoiceProcessingIO, hardware-accelerated on Apple Silicon), but its audio tap
callback can't be bridged through PyObjC — it installs and never fires. So a
small Swift helper owns both directions and we talk to it over pipes.

Both directions have to go through the same process: the canceller subtracts
the echo by referencing what it is itself rendering. Playing through a separate
path would leave it nothing to subtract. That is also why `AudioDevice` is one
duplex unit rather than "a canceller" (`vori/platform/audio.py`, FR-24).

This class is a drop-in replacement for the sounddevice input stream + output
stream pair, so `ears.py` and `mouth.py` don't need to know which mode is
running — it satisfies `FrameSource` and `PlaybackSink` (`vori/transport.py`)
structurally, which is what lets it be a transport as well as a device.

**Nothing here compiles anything** (FR-34, NFR-7). `ensure_helper` finds a
prebuilt binary or refuses with the reason; a source checkout is wired to
`scripts/build_helper.py`, a release to `scripts/release.py`'s `step_helper`.
"""
from __future__ import annotations

import contextlib
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
from typing import Callable, Iterator, Optional

import numpy as np

from ...config import CFG
from ... import ui
from ...capability import Availability
from .. import services as S
from ..audio import (AudioCapabilities, AudioLatency, Cancellation, DeviceId,
                     time_left)

id = "coreaudio_vpio"
service = S.AUDIO

TAG_AUDIO, TAG_FLUSH, TAG_PING, TAG_MIC_PERMISSION = 1, 2, 3, 4

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
_NATIVE = os.path.join(_REPO_ROOT, "native")
HELPER_SRC = os.path.join(_NATIVE, "aec_io.swift")
HELPER_BIN = os.path.join(_NATIVE, "aec_io")
HELPER_PLIST = os.path.join(_NATIVE, "Info.plist")

# TCC will only draw a microphone prompt if it can quote a usage string, and it
# reads that from an Info.plist bound into the binary's __TEXT segment. A bare
# CLI binary has none, so the request is denied silently and the capture stream
# comes back as zeros. Bundling the plist is what makes the dialog appear.
#
# `dev.vori.*`, under the same reverse-DNS root as the app itself
# (`tauri.conf.json`'s `dev.vori.app`) — never a personal one. A shipped bundle
# identifier under a root vori does not own is one of the five things
# updates-and-distribution §5.4 names as fatal about this helper, and this
# string also has to match `native/Info.plist`, which is what is actually bound
# into the binary.
HELPER_ID = "dev.vori.aec-io"

#: Where the helper lives in a shipped app: beside the shell's own executable,
#: inside the seal, signed with the same Developer ID at release time.
BUNDLED_HELPER_NAME = "aec_io"

#: The one remedy every "no helper" refusal carries. A source checkout builds
#: it once with this; nothing builds it at runtime (NFR-7).
BUILD_HINT = "run `python scripts/build_helper.py` once in this checkout"


class AECUnavailable(RuntimeError):
    pass


def bundle_root(start: str | None = None) -> str | None:
    """The `…/vori.app/Contents` this module is running from, or None.

    A packaged build puts vori under
    `vori.app/Contents/Resources/runtime/lib/python3.x/site-packages/vori/`,
    so walking up from this file until an ancestor is named `Contents` inside
    a `.app` answers "am I inside a shipped bundle" without an environment
    variable anybody could forget to set, and without asking Tauri (the
    session is a child process; it has no handle on the shell).

    `start` is a test seam — the one thing a test cannot do is move itself
    inside a real bundle.
    """
    path = os.path.abspath(start or __file__)
    while True:
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent
        if os.path.basename(path) == "Contents" and \
                os.path.dirname(path).endswith(".app"):
            return path


def bundled_helper() -> str | None:
    """`Contents/MacOS/aec_io`, or None when not running from a bundle."""
    root = bundle_root()
    return None if root is None else os.path.join(root, "MacOS",
                                                  BUNDLED_HELPER_NAME)


def ensure_helper() -> str:
    """Return the prebuilt helper's path, or refuse with the reason.

    **Nothing here compiles, in either branch, and that is the point**
    (FR-34, NFR-7, updates-and-distribution §5.4). In a shipped, notarised
    app every one of the three things a first-use compile does is fatal: an
    end-user Mac has no `swiftc`, writing the binary into the bundle breaks
    its code-signature seal (and `/Applications` is not writable by a
    non-admin user anyway), and an ad-hoc `codesign --sign -` is a
    notarisation rejection. `CFG.SPEAKER_MODE` defaults true, so this is
    the DEFAULT path, not an opt-in — a compile attempt here is a first-run
    failure for everybody.

    So a missing helper is a stated failure, and the release is wrong (in a
    bundle) or the checkout has not been built yet (in a source tree). The
    helper is built by `scripts/release.py`'s `step_helper` and signed
    inside the bundle before the outer seal; a developer builds it once
    with `scripts/build_helper.py`.

    A *stale* helper in a source tree refuses too, rather than being used.
    The Swift side and this file share a wire protocol — T2.4 added a
    fourth tag to both at once — and a binary older than its source may
    speak a different one. A protocol mismatch is a silent wrong answer;
    "speaker mode is unavailable, run the build step" is a loud right one.
    """
    packaged = bundled_helper()
    if packaged is not None:
        if os.path.exists(packaged):
            return packaged
        raise AECUnavailable(
            f"the audio helper is missing from this build ({packaged}) — it is "
            "built and signed at release time and cannot be compiled here")

    if not os.path.exists(HELPER_BIN):
        raise AECUnavailable(f"{HELPER_BIN} not built — {BUILD_HINT}")
    newest_src = max(
        (os.path.getmtime(p) for p in (HELPER_SRC, HELPER_PLIST) if os.path.exists(p)),
        default=0.0,
    )
    if os.path.getmtime(HELPER_BIN) < newest_src:
        raise AECUnavailable(
            f"{HELPER_BIN} is older than {os.path.basename(HELPER_SRC)} — the "
            f"two sides of the pipe protocol may disagree; {BUILD_HINT}")
    return HELPER_BIN


# ---------------------------------------------------------------------------
# services.Implementation — what the selector looks for (§2.8)
# ---------------------------------------------------------------------------

def available() -> Availability:
    """macOS, with a prebuilt helper to talk to.

    The helper's absence is answered here rather than left to `build()` so
    that the report and the Settings row get FR-13's sentence — "not built"
    with the remedy — instead of a build traceback's repr.
    """
    if sys.platform != "darwin":
        return Availability.no(
            f"darwin.audio only runs on macOS (this is {sys.platform})")
    try:
        ensure_helper()
    except AECUnavailable as e:
        return Availability.no(str(e), hint=BUILD_HINT)
    return Availability.yes()


#: Outputs that came up dead, UID → monotonic time until which a followed
#: default skips straight to the built-in output. Process-wide because one
#: boot builds more than one unit (`select`'s second attempt, then
#: `_start_aec`'s reselect) and each would otherwise try the dead UID again.
#: Short, because the usual cause — AirPods' route held by a phone call —
#: ends, and the next device change or restart should try them again.
_UNAVAILABLE_FOR_S = 30.0
_unavailable_until: dict[str, float] = {}


def _transport_of(uid: DeviceId | None) -> int | None:
    """CoreAudio's transport-type code for the device carrying `uid`, looked
    up through `id_for_uid` — so a chosen device that is not the default is
    found as well. `None` when `uid` is empty, not in the table today, or
    CoreAudio will not say."""
    if not uid:
        return None
    try:
        from . import devices as darwin_devices
        dev = darwin_devices.id_for_uid(uid)
        return None if dev is None else darwin_devices.transport_type(dev)
    except Exception:
        return None


def _is_built_in_output(uid: DeviceId | None) -> bool | None:
    """Is `uid` the built-in output hardware? By transport type
    (`kAudioDeviceTransportTypeBuiltIn`), never by name. `None` when `uid` is
    not a device CoreAudio knows or will not say."""
    transport = _transport_of(uid)
    if transport is None:
        return None
    from . import devices as darwin_devices
    return transport == darwin_devices._BUILT_IN


def _is_bluetooth(uid: DeviceId | None) -> bool:
    """Is `uid` a Bluetooth device, by transport type?"""
    transport = _transport_of(uid)
    if transport is None:
        return False
    from . import devices as darwin_devices
    return darwin_devices._TRANSPORT_LABELS.get(transport) == "bluetooth"


def build() -> "coreaudio_vpio":
    """Construct the unit and open it.

    Audio is the one service whose `build()` touches hardware: the selector
    calls `verify()` on what comes back, and a unit that has not spawned
    its helper has nothing to self-check. `_build`'s `VERIFY_ATTEMPTS` loop
    is what used to be `session._start_aec`'s relaunch-once loop.
    """
    dev = coreaudio_vpio()
    dev.start()
    return dev


class coreaudio_vpio:
    """Mic in (echo removed) and speaker out, through one process."""

    id = id

    def __init__(self, on_audio: Callable[[np.ndarray], None] | None = None):
        self.on_audio = on_audio or (lambda a: None)
        self.proc: Optional[subprocess.Popen] = None
        self._ready = threading.Event()
        self._stderr_lines: list[str] = []
        self._write_lock = threading.Lock()
        self.capabilities = AudioCapabilities(
            # The VoiceProcessingIO unit is duplex, cancels, and can be taken
            # out of the path (`bypassed()` stops the helper outright), and it
            # keeps capturing while it renders — that is the whole point of it.
            #
            # `captures_while_bypassed=False` is the correction. `bypassed()`
            # used to claim it recreated "the same room the coupling probe
            # measured before speaker mode existed"; it does not, because the
            # process it stops is this unit's only route in EITHER direction,
            # so inside the bypass `play()` no-ops and `on_audio` never fires.
            # Every `coreaudio_vpio` entry in `~/.vori/coupling.json` reads
            # `room 0.0000 → probe 0.0000` for that reason. Declared here so
            # `coupling.measure()` takes the OS's own streams for the
            # measurement instead of a route that cannot hear.
            duplex=True, cancels=True, can_bypass=True,
            captures_while_bypassed=False,
            half_duplex_while_rendering=False,
            capture_frame=CFG.VAD_FRAME,
        )
        #: What the caller ASKED for — `None` means "follow the system
        #: default", which is every call site today. Kept apart from
        #: `_input`/`_output` below, which are what was actually bound, so
        #: that `restart()` re-resolves a follower instead of pinning it to
        #: the device it happened to come up on first. Conflating the two is
        #: how `restart()` came to promise "bring it back on the current
        #: default device" while re-passing a stale pair.
        self._requested_input: DeviceId | None = None
        self._requested_output: DeviceId | None = None
        self._input: DeviceId | None = None
        self._output: DeviceId | None = None
        #: Whether `_output` is built-in hardware, by transport type — read
        #: at resolution, `None` when CoreAudio would not say. `start()`
        #: treats a dead graph on anything not known built-in as that
        #: output being unavailable.
        self._output_built_in: bool | None = None
        #: The pair the helper reported binding, from its `bound:` stderr
        #: lines — the only statement about this unit's devices that is a
        #: measurement rather than an expectation.
        self._bound_input: DeviceId | None = None
        self._bound_output: DeviceId | None = None
        #: direction → the default `DeviceRef` as it read at spawn, captured
        #: by `start()` for `_note_bound` to compare against.
        #:
        #: Captured there and not read live, and this is not an optimisation:
        #: `_note_bound` runs on the stderr thread while `start()`'s caller
        #: may still be inside `platform.select`'s lock, which is re-entrant
        #: PER THREAD. Asking the selector for the current device from here
        #: deadlocks the helper's own launch until `start()` times out —
        #: observed, 15 s of it, the first time this line was written the
        #: obvious way.
        self._default_at_spawn: dict[str, object] = {}
        self._last_check: tuple[bool, str] | None = None
        self._erle_db: float | None = None
        #: §2.11.2/FR-27, T2.9. Set by `note_sink_adopted` — the session
        #: fact this object cannot see for itself, because `VoiceSession`
        #: is the only thing that knows whether a transport currently owns
        #: `mouth.sink`/`ears.source`.
        self._sink_adopted = False
        #: monotonic time the playback FIFO is expected to run dry at — the
        #: only handle Python has on the queue, since the helper never
        #: reports its depth back (`latency()`).
        self._drains_at = 0.0

    # -- lifecycle ----------------------------------------------------------

    def start(self, input: DeviceId | None = None, output: DeviceId | None = None,
              timeout: float = 15.0, attempts: int = 3) -> None:
        """Spawn the helper, retrying when the audio graph comes up dead.

        The voice-processing unit's aggregate device is flaky at creation on
        macOS 26 — some launches deliver pure zeros on every channel, most
        often when a new helper starts while coreaudiod is still tearing down
        the previous one's aggregate. The helper detects that and refuses to
        claim ready (see `captureAlive` in aec_io.swift); this is the matching
        half: a dead-on-arrival graph gets a fresh start rather than being
        treated as a dead machine. Only the silent-capture failure retries —
        anything else (no permission, no device, build failure) is real and
        raises immediately.

        `input`/`output` are §2.11.1's device pair. **Passing no output now
        means "the current default output", not "whatever the helper feels
        like".** Previously this was the only call anyone made and it
        resolved to nothing: `aec_io.swift` matched the first device whose
        *name* contained `macbook`/`built-in`/`imac` and bound that, so
        speaker mode rendered to the MacBook speakers no matter which device
        the person had chosen. Connect AirPods in speaker posture and vori
        went on talking to the room — with no log line anywhere saying it
        had, because the helper's own line was double-gated behind
        `CFG.DEBUG` and `opened()` reported the system default it was
        deliberately ignoring.
        So the output is resolved HERE, through `DeviceChanges` — the service
        that owns the statement "what the current device is" (§2.11.7) — and
        handed to the helper as a UID. The unit still reports rather than
        resolves in the sense that matters: it asks the owning service and
        binds the answer, instead of inventing a rule of its own. The input
        is followed too, by UID, except a Bluetooth mic nobody chose, which
        refuses; `_resolve_devices` below is the reason.

        The -10875 constraint that motivated the old pin is unchanged and is
        answered elsewhere, one layer up. A Bluetooth output renegotiates
        into its call profile the moment the mic opens and fails the unit —
        but this unit is only ever started when the room measured *coupled*,
        and an output that measures coupled is a loudspeaker. Where a
        Bluetooth device does reach here (measured coupled: a Bluetooth desk
        speaker), the failure is loud and already handled — the helper exits
        FATAL, this raises `AECUnavailable`, and the session settles for
        plain streams on the device the person chose. Wrong-posture-but-right-
        device beats right-posture-but-wrong-device, which is what the old
        pin delivered.
        **A dead graph on an output that is not built-in means that output
        is unavailable**. AirPods
        whose route is held by a phone call are still the Mac's default and
        deliver zeros on every channel; relaunching against the same UID
        just buys another dead helper. So after the first dead graph on a
        followed, non-built-in output, the next launch passes an empty
        output — the helper's "prefer built-in", chosen by transport type —
        and says so once. The retry loop stays for the built-in pair, which
        is where the flaky-coreaudiod evidence comes from. An output the
        caller named explicitly is never swapped (ADR 0035: refuse, don't
        default wider).

        A helper that exits ends the wait at once instead of after the full
        `timeout` (it gives up after its own 5 s liveness check), and every
        wait and pause is cut to `platform.audio.time_left()` when the
        caller has set a stage deadline.
        """
        binary = ensure_helper()
        self._resolve_devices(input, output)
        if self._input_is_chosen_bluetooth:
            # -10875 on a Bluetooth microphone is deterministic; more
            # launches only add delay. Failure is AECUnavailable → plain
            # streams on the chosen devices.
            attempts = 1
        for attempt in range(attempts):
            wait = self._budget(timeout)
            argv = [binary, self._input or "", self._output or ""]
            self._ready.clear()
            self._stderr_lines.clear()
            # A new helper is a new unit: whatever the last one proved about
            # itself says nothing about this one (that is the observed
            # failure — dead, passthrough or working at random, per launch).
            self._last_check = None
            self._erle_db = None
            self._drains_at = 0.0
            self._bound_input = self._bound_output = None
            exited = threading.Event()
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0,
            )
            threading.Thread(target=self._read_audio, daemon=True).start()
            threading.Thread(target=self._read_stderr, args=(self.proc, exited),
                             daemon=True).start()
            if self._wait_ready(wait, exited):
                return
            tail = "\n".join(self._stderr_lines[-6:])
            self.stop()
            self.proc = None
            if "capture is silent" in tail and attempt < attempts - 1:
                if self._output_unavailable():
                    gone = self._default_at_spawn.get("output")
                    _unavailable_until[self._output] = (
                        time.monotonic() + _UNAVAILABLE_FOR_S)
                    ui.event(ui.KIND_DEVICE,
                             f"   {gone or self._output} isn't available "
                             f"(its audio graph came up dead) — using the "
                             f"built-in speakers", ui.QUIET)
                    self._output = None
                else:
                    ui.event(ui.KIND_NOTICE,
                             f"   audio graph came up dead, retrying "
                             f"({attempt + 2}/{attempts})…", ui.QUIET)
                # Escalating: the dead aggregate is coreaudiod state that has
                # to expire, and back-to-back relaunches have been observed to
                # keep it alive. One second was measured too short.
                self._pause(2.0 * (attempt + 1))
                continue
            raise AECUnavailable(f"helper did not become ready:\n{tail}")

    def _budget(self, timeout: float) -> float:
        """`timeout`, cut to the stage deadline; raises once it is spent."""
        left = time_left()
        if left is None:
            return timeout
        if left <= 0:
            raise AECUnavailable(
                "the speaker test ran out of time before the audio graph "
                "came up")
        return min(timeout, left)

    def _pause(self, seconds: float) -> None:
        """The settle between launches, which a spent deadline refuses."""
        left = time_left()
        if left is not None and left <= seconds:
            raise AECUnavailable(
                "the speaker test ran out of time before the audio graph "
                "came up")
        time.sleep(seconds)

    def _wait_ready(self, timeout: float, exited: threading.Event) -> bool:
        """Ready, or False on timeout or as soon as this launch's helper has
        exited. Waiting the full timeout on a process that is already gone
        was ~10 s per dead helper, ~70 s of the boot."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if self._ready.wait(max(0.0, min(0.05, left))):
                return True
            if exited.is_set():
                return self._ready.is_set()
            if left <= 0:
                return False

    def _output_unavailable(self) -> bool:
        """Is a dead graph on the output being tried a dead OUTPUT, so the
        next launch should take the built-in one? Only when this unit is
        following the default (`_requested_output is None`), is bound to a
        specific UID, and that UID is not known to be built-in."""
        return (self._requested_output is None and bool(self._output)
                and self._output_built_in is not True)

    def _resolve_devices(self, input: DeviceId | None,
                         output: DeviceId | None) -> None:
        """Turn `start()`'s arguments into the UIDs the helper is given.

        Separate from `start()` because it is a decision rather than a step:
        it is the whole of what "follow the device" means here, and a test
        should be able to ask it without spawning a subprocess and taking the
        microphone to find out.

        **Both legs bind the device they name, by UID — and a Bluetooth
        microphone the person did not choose refuses the unit instead.**
        The input used to be left empty when it followed the system, which
        the helper reads as "prefer built-in". The justification was that the
        all-AirPods pair never reaches here: its verdict is "uncoupled", read
        from the cache. It did reach here — the AirPods flapped,
        the re-probe landed in the ambiguous band (`84e94cbd`), the session
        assumed speakers — and the canceller ran on AirPods out and the
        MacBook microphone, with the AirPods mic never opened and nothing on
        screen saying why the user was not heard. An empty argument is a silent
        swap to a device the user did not pick, so it is no longer sent when the
        default input is known.

        A followed **Bluetooth** input is not sent either: the mic opening on
        a Bluetooth device is the -10875 call-profile renegotiation
        (`aec_io.swift`'s header), deterministic, and opening it is also what
        flaps the device and leaves PortAudio's table stale under the plain
        leg. So that case raises `AECUnavailable` before anything spawns, and
        `session._start_aec` settles for plain streams on the person's own
        devices — `_pick_microphone` owns which mic that is. Wrong posture on
        the right device beats right posture on the wrong one, the rule
        `start()` already states. A Bluetooth input the person CHOSE in the
        picker is still tried once (`_input_is_chosen_bluetooth`): that is a
        request, and it refuses loudly on its own.

        An unknown default input (`DeviceChanges` absent or silent) is still
        sent empty — there is nothing better to name, and that is reported.
        """
        # The pair in use: a leg the person chose is an explicit UID, and
        # explicit means requested — never swapped for the built-in output.
        # A leg following the system stays exactly as the caller gave it.
        self._input_is_chosen_bluetooth = False
        if input is None or output is None:
            from ... import devices as pair_in_use
            using = pair_in_use.in_use()
            if input is None and using.input_source == pair_in_use.CHOSEN \
                    and using.pair.input is not None:
                input = using.pair.input.id
                self._input_is_chosen_bluetooth = _is_bluetooth(input)
            if output is None and using.output_source == pair_in_use.CHOSEN \
                    and using.pair.output is not None:
                output = using.pair.output.id
        self._requested_input, self._requested_output = input, output
        # Read once, here, on this thread — see `_default_at_spawn`.
        default_in, default_out = self._default_ref(False), self._default_ref(True)
        self._default_at_spawn = {"input": default_in, "output": default_out}
        self._output = output if output is not None else (
            default_out.id if default_out is not None else None)
        self._output_built_in = _is_built_in_output(self._output)
        if (output is None and self._output
                and _unavailable_until.get(self._output, 0.0) > time.monotonic()):
            ui.event(ui.KIND_DEVICE,
                     f"[aec] {default_out or self._output} came up dead "
                     f"moments ago — binding the built-in output", ui.DEBUG)
            self._output = None
        # The output is settled first, so a refusal below still leaves it
        # on the unit for whoever reports the failure.
        if input is None and default_in is not None and default_in.id:
            if _is_bluetooth(default_in.id):
                self._input = None
                raise AECUnavailable(
                    f"speaker mode can't open {default_in.name or default_in.id}'s "
                    f"microphone (a Bluetooth mic renegotiates and fails the "
                    f"canceller, -10875), and it won't swap in the built-in "
                    f"mic behind your back — using plain streams on your "
                    f"devices instead")
            input = default_in.id
        elif input is None:
            ui.event(ui.KIND_DEVICE,
                     "[aec] the default input is unknown — the helper picks "
                     "one (built-in first)", ui.QUIET)
        self._input = input

    def _default_ref(self, output: bool):
        """The current default device, from the service that owns it.

        A `DeviceRef`, or `None` when `DeviceChanges` is absent or will not
        say — which the helper reads as "prefer built-in", the same
        -10875-safe choice it has always made. A guess here would be worse
        than the old pin, because at least the old pin was predictable.

        `select`'s lock is re-entrant for exactly this call (§2.11.7's own
        note), and `opened()` has made it for a while.
        """
        from .. import select as platform_select
        from ...capability import is_absent
        try:
            changes = platform_select.use(S.DEVICE_CHANGES)
            if is_absent(changes):
                return None
            pair = changes.current()
        except Exception:
            return None
        return pair.output if output else pair.input

    def _default_device(self, output: bool) -> DeviceId | None:
        """`_default_ref`'s id alone — what `start()` hands the helper."""
        ref = self._default_ref(output)
        return ref.id if ref is not None else None

    def verify(self) -> Availability:
        """§2.11.5's live check, in the shape the selector calls it in.

        The selector gives this `VERIFY_ATTEMPTS` goes and discards the unit
        between them — which is the relaunch-once loop `session._start_aec`
        used to run itself, now applied to every implementation of every
        service that wants it.

        **Cached per device pair, OS build and implementation — the same
        rule `coupling.py` applies to the room-coupling chime, one level up.**
        Until now this ran `self_check()` unconditionally, which is a second
        audible probe on every single launch: the coupling cache stops the
        room-coupling chime from repeating on a pair already measured, but
        this one played anyway, because `select._build` calls `verify()`
        every time regardless of what any cache remembers. A verdict this
        pair has already earned does not need re-earning at every start —
        only at first install, on a device or OS change (both already fold
        into the cache key), or when the session actually hears its own echo
        mid-conversation (`coupling.invalidate_verify`, called from
        `session.py`'s echo gate). `self_check()` itself is untouched and
        still always measures — this is the one caller in production code
        that stands between it and every process start.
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

    def self_check(self, seconds: float = 1.2) -> tuple[bool, str]:
        """Confirm the canceller is real: capture alive, and actually cancelling.
        §2.11.5's three states, all three observed and all
        three silent without this:

        1. **frames arriving at rate** — a trickling graph is one that is
           about to stop;
        2. **not digital silence** — macOS can hand a process a
           working-looking capture stream that is all zeros when the
           microphone grant doesn't apply to it, which makes the session
           deaf;
        3. **cancelling, not passing through** — the voice-processing unit
           can come up in *passthrough*, capture live and cancellation
           absent, measured at raw-coupling level (+47 dB) on a machine that
           cancelled fine on the next launch, which makes the session
           interrupt itself.

        The third state's number is `erle_db`, kept for `cancellation()`.
        Catch all three here, where a restart still fixes them cheaply.
        """
        self._last_check = None
        self._erle_db = None
        verdict = self._measure(seconds)
        self._last_check = verdict
        return verdict

    def _measure(self, seconds: float) -> tuple[bool, str]:
        seen: list[np.ndarray] = []
        previous, self.on_audio = self.on_audio, lambda a: seen.append(a)
        time.sleep(seconds)
        self.on_audio = previous

        if not seen:
            return False, "no audio frames arrived from the helper"
        audio = np.concatenate(seen)
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        # Against a threshold, not `== 0.0`. A dead capture path is exact
        # digital zeros, but "dead enough" includes a stream carrying only
        # dither from a broken conversion — any single stray sample used to
        # pass this check. A working mic's thermal noise alone sits orders of
        # magnitude above 1e-6.
        if peak < 1e-6:
            return False, (
                "the capture stream is silent — either macOS is not granting "
                "this helper microphone access, or the input path is dead.\n"
                "  Check System Settings > Privacy & Security > Microphone, "
                "then run this again from your own terminal."
            )
        # A healthy stream also has to actually flow: 16 kHz mono means
        # roughly `seconds * 16000` samples. Far fewer means the helper is
        # trickling, which is how a wedged graph looks just before it stops.
        expected = seconds * 16_000
        if len(audio) < expected * 0.5:
            return False, (
                f"capture is trickling ({len(audio)} samples in {seconds:.1f}s, "
                f"expected ~{int(expected)}) — the audio graph is not healthy"
            )

        # Now the passthrough check: play a short, quiet, speech-shaped burst
        # through our own output — the one path the canceller must have a
        # reference for — and measure how much of it comes back. A working
        # canceller returns close to the room floor; passthrough returns raw
        # coupling, which on speakers is enormous (measured ~200× over the
        # floor). The quiet phase above is the floor it has to beat.
        #
        # Known soft spot: someone talking through the check raises the floor
        # and can mask a passthrough. Acceptable — this runs at startup,
        # before the session invites anyone to speak.
        def _rms(x: np.ndarray) -> float:
            return float(np.sqrt(np.mean(np.square(x.astype(np.float64))))) \
                if len(x) else 0.0

        floor = max(_rms(audio), 1e-6)
        from ...coupling import _probe_signal

        heard: list[np.ndarray] = []
        previous, self.on_audio = self.on_audio, lambda a: heard.append(a)
        self.play(_probe_signal(0.5, 24_000))
        time.sleep(0.15)          # let the first samples reach the device
        heard.clear()             # ...and measure only the steady part
        time.sleep(0.6)
        self.on_audio = previous

        returned = _rms(np.concatenate(heard)) if heard else 0.0
        leak = returned / floor
        # §2.11.5's third state as a number. This is the probe's return
        # measured against the room floor, in dB: positive means the burst
        # came back *below* the floor, which is a canceller doing its job;
        # negative means it came back louder, which is passthrough (observation
        # was raw coupling, about -47 dB here). It is floor-relative, not an
        # absolute return loss against the render level — this implementation
        # never sees the render level — and T1.11/T4.8 own holding it to a band
        # across a move like this one.
        self._erle_db = -20.0 * math.log10(max(leak, 1e-9))
        if leak > CFG.AEC_MAX_LEAK:
            return False, (
                f"echo canceller is not engaging — probe returned {leak:.0f}× "
                f"over the room floor (limit {CFG.AEC_MAX_LEAK:.0f}×)"
            )
        return True, (f"capture live (peak {peak:.4f}, probe {leak:.1f}× floor, "
                      f"{self._erle_db:+.0f} dB)")

    def stop(self) -> None:
        if not self.proc:
            return
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass

    def restart(self, timeout: float = 15.0) -> None:
        """Tear the helper down and bring it back on the current default device.

        The helper binds its VoiceProcessingIO unit at launch, so it cannot be
        moved to a new device in place — when AirPods leave for a phone call, the
        unit it holds is pointing at something that is no longer there. Restarting
        is both the fix and the thing that asserts an audio route, which is what
        pulls the earphones back to the Mac.

        `on_audio` deliberately survives: the ears are already wired to this
        object and must not have to re-subscribe to keep hearing.

        **`_requested_*`, not `_input`/`_output`.** This used to re-pass the
        bound pair, which was harmless only while the helper ignored its
        arguments entirely. Now that it binds them, re-passing them would pin
        this unit to the device it first came up on and make the sentence
        above ("on the current default device") false — the exact defect,
        one layer higher, that this whole change is about.
        """
        self.stop()
        self.proc = None
        self._ready.clear()
        self._stderr_lines.clear()
        self.start(self._requested_input, self._requested_output, timeout=timeout)

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # -- what a duplex unit is that a plain transport is not (§2.11.1) ------

    def opened(self) -> tuple[DeviceId, DeviceId]:
        """The pair this unit is running on, in `DeviceChanges`' vocabulary.

        Reports; never resolves (§2.11.7). In preference order: what the
        helper said it bound (`bound:` on its stderr — a measurement), then
        what it was asked to bind, then `""`.
        **It does not fall back to the system default any more, and that is
        the fix.** `vori/inference/report.py` publishes this as the session's
        output device. Under the old pin — the helper binding built-in
        regardless — `self._output` was always `None`, so this read the
        system default and told anyone who asked that vori was playing
        through the AirPods while the unit was demonstrably rendering to the
        MacBook speakers. A missing log line costs an investigation; a
        confidently wrong one costs the investigation and sends it the wrong
        way.
        """
        here = self._bound_input or self._input or ""
        there = self._bound_output or self._output or ""
        return here, there

    def cancellation(self) -> Cancellation:
        """The live verdict — §2.11.5's four states (FR-27, T2.9).

        `_sink_adopted` is checked first, ahead of `alive`: once a
        transport has taken `mouth.sink`/`ears.source`, this helper may
        still be running, but the microphone it hears is not this room's
        and the speaker it would cancel against is not the one playing —
        its verdict about "is this room's echo cancelled" is meaningless,
        not false. Reporting `absent` there would read as a broken
        machine; `inactive (remote sink adopted)` says the true thing —
        not this unit's problem right now.
        """
        if self._sink_adopted:
            return Cancellation("inactive", "remote sink adopted")
        if not self.alive:
            return Cancellation("absent", "the audio helper is not running")
        if self._last_check is None:
            return Cancellation("unverified",
                                "this helper has not been self-checked yet")
        ok, detail = self._last_check
        if ok:
            return Cancellation("active", erle_db=self._erle_db)
        return Cancellation("inactive", detail, self._erle_db)

    def note_sink_adopted(self, adopted: bool) -> None:
        """Told by `VoiceSession._bind_audio` — the single writer of
        `_active_transport` (§4.1) — whenever ownership of the sink
        changes. Nothing here reaches into the helper: this is bookkeeping
        for `cancellation()` alone, so `adopt_transport`'s owner-first
        ordering can call it without touching hardware."""
        self._sink_adopted = adopted

    @contextlib.contextmanager
    def bypassed(self) -> Iterator[None]:
        """Take the canceller out of the path for the duration (§2.11.8).

        Stopping the helper *is* the bypass on this implementation: the
        VoiceProcessingIO unit dies with the process and the built-in
        hardware goes back to being plain streams, which is precisely the
        room the coupling probe measured before speaker mode existed (it
        runs before `_start_aec` to this day). There is no half-way mode to
        ask the unit for, so there is nothing subtler to do here and nothing
        aspirational to claim.

        The helper comes back afterwards if it was running. If it cannot,
        that is reported rather than raised over whatever the caller was
        doing, and `cancellation()` then answers `absent`.
        """
        was_running = self.alive
        if was_running:
            self.stop()
            self.proc = None
        try:
            yield
        finally:
            if was_running:
                try:
                    # `_requested_*` for `restart()`'s reason: a measurement
                    # is often taken *because* the device moved, so coming
                    # back has to re-resolve rather than re-pin.
                    self.start(self._requested_input, self._requested_output)
                except AECUnavailable as e:
                    ui.event("error",
                             f"the echo canceller did not come back after a "
                             f"bypassed measurement: {e}", ui.QUIET)

    def latency(self) -> AudioLatency:
        """What §2.12's budget can have from this implementation.

        Both numbers are the ones Python can stand behind, and neither
        includes the VoiceProcessingIO unit's own hardware latency — the
        helper does not report it, and inventing a constant for it would put
        a made-up number into a budget. `capture_ms` is the frame quantum
        this side adds (`_read_audio` holds bytes back until it has a whole
        `CFG.VAD_FRAME`), so it is a floor, not a total.

        `playback_queue_ms` is what `flush()` would have to discard — the
        number barge-in's kill time is measured against. The helper never
        reports its queue depth, so it is modelled: audio handed to `play()`
        drains at real time from whenever the FIFO was last empty.
        """
        return AudioLatency(
            capture_ms=1000.0 * CFG.VAD_FRAME / self.capabilities.capture_rate,
            playback_queue_ms=max(
                0.0, (self._drains_at - time.monotonic()) * 1000.0),
        )

    # -- output -------------------------------------------------------------

    def play(self, audio: np.ndarray) -> None:
        """Queue float32 mono @ 24 kHz for playback."""
        block = np.ascontiguousarray(audio, dtype=np.float32)
        now = time.monotonic()
        self._drains_at = (max(self._drains_at, now)
                           + len(block) / self.capabilities.playback_rate)
        self._send(TAG_AUDIO, block.tobytes())

    def flush(self) -> None:
        """Barge-in: drop queued audio and go silent immediately."""
        self._drains_at = 0.0
        self._send(TAG_FLUSH, b"")

    def _send(self, tag: int, payload: bytes) -> None:
        if not self.alive:
            return
        assert self.proc and self.proc.stdin
        header = struct.pack("<II", tag, len(payload))
        try:
            with self._write_lock:
                self.proc.stdin.write(header + payload)
                self.proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass

    # -- input --------------------------------------------------------------

    def _read_audio(self) -> None:
        assert self.proc and self.proc.stdout
        # Deliver in VAD-sized frames so ears.py can consume them unchanged.
        chunk_bytes = CFG.VAD_FRAME * 4
        buf = b""
        while True:
            data = self.proc.stdout.read(chunk_bytes)
            if not data:
                break
            buf += data
            while len(buf) >= chunk_bytes:
                frame, buf = buf[:chunk_bytes], buf[chunk_bytes:]
                self.on_audio(np.frombuffer(frame, dtype=np.float32).copy())

    def _read_stderr(self, proc: subprocess.Popen,
                     exited: threading.Event) -> None:
        """Read one launch's stderr. `proc` and `exited` are that launch's
        own, so a previous helper's late EOF cannot end the next one's wait."""
        try:
            self._read_stderr_lines(proc)
        finally:
            exited.set()

    def _read_stderr_lines(self, proc: subprocess.Popen) -> None:
        assert proc.stderr
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if not line:
                continue
            self._stderr_lines.append(line)
            if line.startswith("[aec_io] bound:"):
                self._note_bound(line)
                continue
            # Whether other-audio ducking was turned down. Published at QUIET
            # like `bound:`, because "every other app goes quiet while vori
            # runs" is diagnosed from a normal session's log, not a DEBUG one.
            if line.startswith("[aec_io] ducking:"):
                ui.event(ui.KIND_DEVICE,
                         "[aec] " + line[len("[aec_io] "):], ui.QUIET)
                continue
            if "ready" in line:
                self._ready.set()
            # FATAL is not a debug detail — it means the helper is gone and the
            # mic with it, so it stays visible at every level.
            if "FATAL" in line:
                ui.event("error", f"  {line}", ui.QUIET)
            elif CFG.DEBUG:
                ui.event(ui.KIND_NOTICE, f"  {line}", ui.DEBUG)

    def _note_bound(self, line: str) -> None:
        """Record, and SAY, which device the helper actually bound.
        The line the investigation had to reconstruct from source
        because nothing on disk carried it:

            [aec] output bound to 'Built-in Speakers' (BuiltInSpeakerDevice);
            system default is 'Example Earbuds' (AA-BB-CC-DD-EE-01)

        Machine channel, at `QUIET` so it survives outside `DEBUG` — the
        helper has always printed its own version of this and it was gated
        behind `CFG.DEBUG`, which defaults False, so it had never once
        appeared in a normal session. Only the `post-vp` stage is published:
        `pre-vp` is bound and then torn down again by
        `setVoiceProcessingEnabled`, so announcing it would put a device on
        screen that is not the one being used.

        The "system default is" clause is the half the helper cannot know and
        the half that makes the line diagnostic rather than decorative. When
        the two agree it is omitted; a line that says the same thing twice
        trains people to stop reading it.
        """
        # `name=` is last and holds spaces (`MacBook Speakers`), so it is
        # read as "the rest of the line" rather than as one whitespace field.
        # A device name is the one thing on this line nobody controls.
        match = re.match(
            r"\[aec_io\] bound: stage=(\S+) (input|output)=(\S+)(?: name=(.*))?$",
            line)
        if match is None:
            return
        stage, direction, uid, name = match.groups()
        output = direction == "output"
        if output:
            self._bound_output = uid
        else:
            self._bound_input = uid
        # `pre-vp` is bound and then torn down again by
        # `setVoiceProcessingEnabled`, so it is recorded (a dead helper's last
        # known binding is still worth having) but not announced.
        if stage != "post-vp":
            return
        default = self._default_at_spawn.get(direction)
        note = f"[aec] {direction} bound to {(name or uid)!r} ({uid})"
        if default is not None and default.id != uid:
            note += (f"; system default is {(default.name or default.id)!r} "
                     f"({default.id})")
        ui.event(ui.KIND_DEVICE, note, ui.QUIET)
