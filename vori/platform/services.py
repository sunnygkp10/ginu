"""The eight OS services, and what each of them promises.

FR-11, design §1.2. Everything vori does that is specific to an operating
system is one of these eight, and every one of them is reached through the
interface named here — never by importing `fcntl`, `winreg`, `keyring`,
`caffeinate` or CoreAudio above the seam.

    keep_awake       hold a wake assertion while there is work
    autostart        start vori when the machine comes up
    device_changes   what the current audio devices are, and when they change
    secrets          the OS credential store
    file_lock        one vori per vault, enforced by the kernel
    mic_permission   what the OS says this binary may do with the microphone
    terminal         a real pty for the built-in shell
    audio            capture + playback + echo cancellation, one duplex unit

The eighth's Protocol is **not** in this file. `AudioDevice`,
`AudioCapabilities`, `Cancellation`, `DeviceId` and `AudioLatency` live in
`vori/platform/audio.py` (§2.11.1, T2.5): it is the only service on the
conversation's hot path, it carries six types rather than one, and it is
the only one whose contract is a *timing* contract inherited verbatim from
`vori/transport.py`. It is a service like any other here — it has a row in
`SERVICES`, it is selected by `select.py` like the rest, and it is reported
like the rest. Do not re-declare it here when that file lands.

Two rules run through every interface below.

**A target with no implementation says so, without lying and without
raising.** The answer is `capability.Absent(service, reason)`: a value you
can print, log, render into a Settings row and hand to a caller, carrying a
sentence that says what is missing. Windows has no built-in terminal in
this release; that is a fact about the release, reportable at FR-13's
surface, and it is not an error.

**A capability that fails to resolve refuses rather than defaulting
wider.** ADR 0035's fail-closed rule. An override naming an implementation
this machine cannot run, a service name nothing mints, an implementation
module that exists and raises on import — all three are refusals at
start-up with the reason attached, because all three are a stated intention
that cannot be met. Only a machine that genuinely lacks something is
`Absent`. The distinction is the whole point: if a typo could produce an
absence, every absence becomes unreadable.

Imports nothing OS-specific and nothing outside the standard library, so
`import vori.platform.services` works on a machine where none of these
services could actually run (T2.1's done condition).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol, runtime_checkable

from ..capability import Availability

__all__ = [
    # service identity
    "KEEP_AWAKE", "AUTOSTART", "DEVICE_CHANGES", "SECRETS", "FILE_LOCK",
    "MIC_PERMISSION", "TERMINAL", "AUDIO", "SERVICES", "UnknownService",
    "check_service",
    # the module contract every implementation satisfies
    "Service", "Implementation",
    # the eight (seven here; AudioDevice is audio.py's)
    "KeepAwake",
    "AutostartStatus", "Autostart",
    "DeviceRef", "DevicePair", "DeviceListing", "DeviceChanges",
    "KeychainUnavailable", "Secrets",
    "LockHeld", "LockHandle", "FileLock",
    "MIC_UNKNOWN", "MIC_GRANTED", "MIC_DENIED", "MIC_UNDETERMINED",
    "MIC_NO_PROMPT", "MIC_STATES", "MicPermission", "MicState",
    "Terminal",
]


# ---------------------------------------------------------------------------
# Service identity — minted once, here (ADR 0035 step 1)
# ---------------------------------------------------------------------------

KEEP_AWAKE = "keep_awake"
AUTOSTART = "autostart"
DEVICE_CHANGES = "device_changes"
SECRETS = "secrets"
FILE_LOCK = "file_lock"
MIC_PERMISSION = "mic_permission"
TERMINAL = "terminal"
AUDIO = "audio"

#: Every OS service, in the order the start-up report prints them (§2.10).
#: This tuple is the vocabulary: `select.CANDIDATES`' keys, the
#: `VORI_BACKENDS` override's left-hand sides, the report's `services` block
#: and `MachineSlice.services` all key on exactly these strings. A ninth
#: service is a change here first and everywhere else second.
SERVICES: tuple[str, ...] = (
    KEEP_AWAKE, AUTOSTART, DEVICE_CHANGES, SECRETS, FILE_LOCK,
    MIC_PERMISSION, TERMINAL, AUDIO,
)


class UnknownService(LookupError):
    """A service name that is not one of `SERVICES`.

    Raised at the door, never swallowed into a default. A typo in a
    candidate table row, a report asked for a service nothing mints, a
    caller reaching for `select.use("keepawake")` — all of them are this,
    and all of them are the caller's bug rather than a machine that happens
    to be missing something. Returning `Absent` here instead would make a
    typo indistinguishable from an honest absence, which is precisely what
    would make every honest absence unreadable.
    """


def check_service(name: str) -> str:
    """Return `name` if it is a service, else refuse (ADR 0035, fail-closed).

    The door every service name passes through. Returns the name so it can
    be used inline.
    """
    if name not in SERVICES:
        raise UnknownService(
            f"{name!r} is not an OS service; known services are "
            f"{', '.join(SERVICES)}"
        )
    return name


# ---------------------------------------------------------------------------
# What an implementation is
# ---------------------------------------------------------------------------

@runtime_checkable
class Service(Protocol):
    """Common to all eight constructed service objects.

    `id` is the implementation's immutable name — `"caffeinate"`,
    `"systemd_inhibit"`, `"coreaudio_vpio"`. It matches the string the
    candidate table and `VORI_BACKENDS` use for it, and it is what the
    report prints, so a bug report carries the mechanism that was actually
    running. One implementation may discover a finer identity at runtime
    (`keyring` knows which backend it found: `keyring.macOS.Keyring`); it
    sets `id` to that, and the selector prints what the object says about
    itself rather than what the table guessed.
    """

    id: str


@runtime_checkable
class Implementation(Protocol):
    """The module contract under `darwin/`, `windows/` and `linux/`.

    A candidate in `select.CANDIDATES` is a module name; the selector
    imports that module and finds these four names on it. The shape is
    deliberately the same as the inference seam's
    (`inference/roles.Implementation`), so a reader who has understood one
    seam has understood both.

    `available()` is module-level and takes no argument. The target key has
    already chosen this row, so the only question left is whether this
    machine actually has the thing — is `systemd-inhibit` installed, does
    CoreAudio load, is there a secret service running — and none of those
    need the hardware record the inference seam's `probe()` builds. That is
    the one place the two seams' contracts differ, and this is the reason.

    `build()` takes no arguments: an implementation reads whatever it needs
    from `CFG`, the same way today's modules do.

    A built object may also offer `verify() -> Availability`, which the
    selector calls once before accepting it. That is where §2.11.5's live
    self-check hangs: an audio candidate that opens fine and cancels
    nothing is *not* available, and the next candidate is tried. Nothing
    but audio implements it, and the selector retries a failed `verify()`
    once before moving on, because "a fresh launch fixes it" is not a
    Mac-specific property of flaky audio stacks (`session._start_aec`).
    """

    id: str
    service: str

    @staticmethod
    def available() -> Availability: ...

    @staticmethod
    def build() -> Service: ...


# ---------------------------------------------------------------------------
# 1. Keep awake  —  today `vori/wakelock.py:39-45`
# ---------------------------------------------------------------------------

@runtime_checkable
class KeepAwake(Protocol):
    """One wake assertion, held or not held.

    The refcount-by-reason (`wakelock.WakeLock`) stays **above** the seam:
    it is vori's policy about who wants the machine awake, not an OS fact,
    and it is already tested there. This interface is the assertion itself.

    `hold()` means *ensure held*, not *increment*. Calling it twice is one
    assertion, and calling it again after the OS dropped the assertion —
    the child killed by hand, the inhibitor reaped — must re-take it
    (`wakelock.py:66-78`'s respawn is exactly this, and it is behaviour,
    not an implementation detail).

    The assertion must die with this process without a cleanup handler.
    `caffeinate -w <pid>` has that property, `systemd-inhibit` gets it from
    `PR_SET_PDEATHSIG`, and `SetThreadExecutionState` has it by definition.
    An implementation that can outlive a crashed vori leaves a machine that
    never sleeps, which is the failure the unattended-run design
    rejected the root-level fix for.

    Scope is the implementation's to state and the report's to print: on
    macOS this prevents display, idle, disk and (lid open, on AC) system
    sleep, and nothing user-space prevents lid-close sleep at all.
    """

    id: str

    def hold(self) -> None: ...

    def drop(self) -> None: ...


# ---------------------------------------------------------------------------
# 2. Autostart  —  today `vori/autostart.py`
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AutostartStatus:
    """What the OS's start-up mechanism currently holds for vori.

    `enabled` is "we have written the thing"; `loaded` is "the OS has
    actually taken it". On launchd they are genuinely two facts — a plist
    can be present and unloaded — and on a target where they cannot differ,
    an implementation says so by reporting them equal rather than inventing
    a distinction it does not have.

    `broken_reason` is non-empty when the entry exists but will not work:
    today's case is the recorded interpreter having moved (`autostart.py`'s
    docstring — re-enabling after moving the virtualenv is required, and
    `status` has always said so). It is the sentence the panel shows.
    """

    enabled: bool
    loaded: bool
    broken_reason: str = ""


@runtime_checkable
class Autostart(Protocol):
    """Start vori when the machine comes up. Off by default, always.

    `enable(command, workdir)` takes the command from above the seam —
    resolved at enable time, never "whatever `vori` is on the launch
    agent's PATH", because a start-up environment is bare. Which command
    that is on a packaged install is onboarding's to decide (§11); this
    interface only promises to run the one it is given.

    `disable()` removes the entry entirely rather than leaving it present
    and unloaded — the uninstall story, and the one thing a user who turns
    this off is actually asking for.
    """

    id: str

    def enable(self, command: list[str], workdir: str | None = None) -> AutostartStatus: ...

    def disable(self) -> AutostartStatus: ...

    def status(self) -> AutostartStatus: ...


# ---------------------------------------------------------------------------
# 3. Device changes  —  today `vori/devices.py:54-137`
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DeviceRef:
    """One audio device, named the way a binding may store it (ADR 0035).

    `id` is the OS's stable identity — CoreAudio's device UID, Windows'
    `IMMDevice` id string, PipeWire/Pulse's object serial. It survives the
    device table being rebuilt underneath us, which a device *index* does
    not (`devices.device_uid`'s docstring is the long version).
    `name` is for humans: the report, the panel, the Settings row. It is
    never a key. `coupling.py:485-500` records what keying on a name cost — the
    AirPods left, the name kept resolving to them, and a cache *hit* answered
    "uncoupled" for a room that no longer had earphones in it.

    `name_only` is Assumption 45's honest fallback: where an OS will give
    us nothing but a name, `id` holds the name **and this flag says so**,
    so a consumer can apply the refusal rule knowingly instead of trusting
    an id that was never one. An implementation that sets this is telling
    the truth about a weaker guarantee, not failing.

    **`loudspeaker` — does this output radiate into the room?** Three
    valued, and the third value is the load-bearing one:

    - `True`  — a transducer that puts sound into the room, so any
      microphone in that room has an acoustic path to it. Built-in
      speakers, a desk speaker, a TV over HDMI.
    - `False` — a transducer worn in or on the ear. There is no room path
      from it to anything, so there is nothing for an echo canceller to
      cancel. The headphone jack is this.
    - `None`  — **the OS did not say enough to decide.** Not "probably
      fine": a Bluetooth output is a pair of AirPods or an Anker desk
      speaker and CoreAudio reports the identical transport type for both
      (`~/.vori/coupling.json` has held entries for each), so nothing here
      may guess. `coupling.detect()` measures these.

    This is asked of the OUTPUT only. Coupling is a property of the pair,
    but the output alone decides whether the pair can couple at all: our
    own sound either enters the room or it does not, and if it does not, no
    microphone anywhere can return it. An in-ear output with a far-field
    mic is uncoupled; a room speaker with a headset mic is coupled, because
    the mic is still in the room. So `False` here is a complete answer and
    `True` is not — `True` only says an echo path exists, which is the
    direction it is safe to assume anyway.

    Reported by the service that owns device identity, never derived at a
    call site from a device name. Deciding this from a name is the mistake
    ADR 0035 and `coupling.py`'s own docstring both forbid, and "AirPod" as
    a substring is the exact shape of it.
    """

    id: str
    name: str = ""
    name_only: bool = False
    loudspeaker: bool | None = None
    #: How the device is attached, for the picker's label and nothing else:
    #: `built-in`, `bluetooth`, `usb`, `hdmi`, `displayport`, `airplay`,
    #: `thunderbolt`, `virtual`, `aggregate`, or empty when the OS did not
    #: say. Never an input to a decision — `loudspeaker` is the decision.
    transport: str = ""

    def __str__(self) -> str:
        """The human's half. Printable because the notice line a device
        change writes (`session._on_device_change`) is read by a person,
        and the alternative — a caller reaching for `.name` and falling
        back to `.id` itself — is the same two lines written everywhere
        the pair is shown."""
        return self.name or self.id


@dataclass(frozen=True)
class DevicePair:
    """The current default input and output. Either may be absent — an OS
    that will not say is not the same as a machine with no devices, and
    both are `None` with the reason in `why`."""

    input: DeviceRef | None = None
    output: DeviceRef | None = None
    why: str = ""

    def __str__(self) -> str:
        """`<input> / <output>`, or the reason there is neither.

        A slash rather than an arrow: the one place a pair is printed
        today puts two of them either side of `→` to show a handover
        (`session._on_device_change`), and a second arrow inside each half
        would read as routing.
        """
        if self.input is None and self.output is None:
            return self.why or "no device"
        return f"{self.input or 'unknown'} / {self.output or 'unknown'}"


@dataclass(frozen=True)
class DeviceListing:
    """Every device the OS offers, by direction, for a person to choose from.

    `supported=False` means this platform cannot enumerate (or cannot be
    told to use a chosen device), with the reason in `why`; the two lists
    are then empty. An empty list with `supported=True` is a machine with
    no devices, or a read that failed — `why` says which.
    """

    inputs: tuple[DeviceRef, ...] = ()
    outputs: tuple[DeviceRef, ...] = ()
    supported: bool = True
    why: str = ""


@runtime_checkable
class DeviceChanges(Protocol):
    """What the current audio devices are, and a callback when they change.
    **This service owns the statement "what the current device is"**
    (FR-32, §2.11.7). `AudioDevice.opened()` reports the pair it was given,
    in this service's vocabulary, and never resolves a device itself. Two
    services claiming that fact is how the stale-cache failure
    got written twice.

    `start(on_change)` calls back when either default changes — after the
    handover has settled, not during it (`devices.py:_loop`'s settle wait:
    a default can land on the built-in speakers for a beat on its way
    somewhere else, and reopening against that intermediate state means
    doing the whole thing twice and hearing both).

    `build()` must not start anything; `start()` is the only side effect,
    and `stop()` undoes it.
    """

    id: str

    def start(self, on_change: Callable[[], None]) -> None: ...

    def stop(self) -> None: ...

    def current(self) -> DevicePair: ...

    def available(self) -> DeviceListing:
        """Every input and output device now present. Never raises: a
        platform that cannot enumerate says `supported=False` with a
        reason, and a failed read is an empty listing with `why`."""
        ...


# ---------------------------------------------------------------------------
# 4. Secrets  —  today `vori/storage/secrets.py:28-68`
# ---------------------------------------------------------------------------

class KeychainUnavailable(RuntimeError):
    """No usable credential store; the integration surfaces as
    needs-credentials.

    Defined here rather than in `storage/secrets.py` so there is one class
    and one name: the facade keeps its own `KeychainUnavailable` spelling
    by re-exporting this, and every existing `except KeychainUnavailable`
    keeps catching the same object it always did (storage spec §7 — the
    integration never crashes and never falls back to plaintext files or
    env vars).
    """


@runtime_checkable
class Secrets(Protocol):
    """The OS credential store. The vault stores references; this stores
    values; nothing else in the codebase talks to a keychain.

    `ref` is `ginu/<integration>/<key-name>` and its validation stays above
    the seam — the format is vori's convention, not the OS's. What an
    implementation promises is the round trip and the failure: a missing or
    locked backend raises `KeychainUnavailable` with a reason a person can
    act on, and deleting an absent secret is not an error.

    `id` names the backend that was found — `keyring.macOS.Keyring`,
    `keyring.Windows.WinVaultKeyring` — because "secrets work here" and
    "secrets are in the login keychain" are different answers to a bug
    report (§2.10 prints the second).
    """

    id: str

    def get(self, ref: str) -> str | None: ...

    def set(self, ref: str, value: str) -> None: ...

    def delete(self, ref: str) -> None: ...


# ---------------------------------------------------------------------------
# 5. File lock  —  today `vori/storage/bootstrap.py:82-92`
# ---------------------------------------------------------------------------

class LockHeld(RuntimeError):
    """Another process holds this lock. `bootstrap` catches this and raises
    its own `VaultLockHeld` with the sentence the user reads; the kernel's
    answer and vori's wording stay separate things."""


@runtime_checkable
class LockHandle(Protocol):
    """A held lock. Kept for the process lifetime in production — nothing
    releases the vault lock while vori is running — so `release()` exists
    for the test that has to prove exclusion, and for a tool that takes the
    lock for one operation."""

    def release(self) -> None: ...


@runtime_checkable
class FileLock(Protocol):
    """One vori per vault, enforced by the kernel rather than by a pidfile.

    Non-blocking on every target: a second vori must be told immediately
    that the first one has the vault, not wait behind it. POSIX `flock`,
    Windows `msvcrt.locking` on a one-byte region — different mechanisms,
    the same promise, including that the lock goes away if the process
    dies without unwinding.
    """

    id: str

    def acquire(self, path: str) -> LockHandle: ...


# ---------------------------------------------------------------------------
# 6. Microphone permission  —  today nothing, on any OS (FR-31, §2.11.6)
# ---------------------------------------------------------------------------

#: `machinepen.note_mic_permission`'s vocabulary, unchanged. `unknown` is
#: the value the state slice holds before anything has asked; a
#: `MicPermission` implementation never returns it — "we have not asked" is
#: not one of the OS's answers.
MIC_UNKNOWN = "unknown"
MIC_GRANTED = "granted"
MIC_DENIED = "denied"
MIC_UNDETERMINED = "undetermined"
MIC_NO_PROMPT = "no_prompt"

MIC_STATES: tuple[str, ...] = (
    MIC_GRANTED, MIC_DENIED, MIC_UNDETERMINED, MIC_NO_PROMPT,
)


@dataclass(frozen=True)
class MicState:
    """What the OS says about *this binary* and the microphone.

    `state` is one of `MIC_STATES`. `hint` is the remedy where there is one
    — on macOS it is `machinepen.MIC_DENIED_HINT`, which already exists and
    already says the right sentence. `detail` carries what the answer was
    read from, for the cases where the answer alone is not actionable:
    Linux has no OS-level authorization to read and returns `no_prompt`,
    but where the device list is empty it says
    `no capture device visible — check that PipeWire or PulseAudio is
    running`, which is a different problem wearing the same answer.

    `no_prompt` is **our** answer, given by our implementation. The page's
    `mic-denied` (`browser_audio.py`) stops being the desktop signal
    entirely: it keeps its meaning for a transport page and is reported as
    the transport's state (FR-31).
    """

    state: str
    hint: str = ""
    detail: str = ""

    def __post_init__(self) -> None:
        if self.state not in MIC_STATES:
            raise ValueError(
                f"{self.state!r} is not a microphone permission state; "
                f"one of {', '.join(MIC_STATES)}"
            )


@runtime_checkable
class MicPermission(Protocol):
    """The OS's answer for this binary, asked of the OS.

    On macOS the permission belongs to the binary that opens the device,
    and that is the helper, not the Python process (`darwin/audio.py`'s
    `HELPER_ID` comment: TCC
    only prompts for a binary that can quote a usage string from an
    `Info.plist` bound into its `__TEXT` segment). So the macOS
    implementation asks the helper, which reports
    `AVCaptureDevice.authorizationStatus(for: .audio)` over the pipe it
    already has.

    Reading this must never prompt. A permission *query* that puts a dialog
    on the screen at start-up is a different feature, and it is not this
    one.
    """

    id: str

    settings_hint: str

    def state(self) -> MicState: ...


# ---------------------------------------------------------------------------
# 7. Terminal  —  today `vori/shell/manager.py:55-62`, `vori/shell/tmux.py`
# ---------------------------------------------------------------------------

@runtime_checkable
class Terminal(Protocol):
    """A real pty for the built-in shell, where the OS has one.

    `available()` answers before anything is opened, so the Shell surface
    can say why it is empty: no tmux, a tmux under the version floor, no
    pty at all. The shape is `capability.Availability(ok, reason, hint)`,
    and `shell/tmux.Preflight`'s existing `hint` is the sentence it
    carries — the panel shows it verbatim rather than re-deriving it.

    `manager()` returns the object the Shell area already drives:
    `vori.shell.manager.ShellManager`. This seam deliberately does not
    re-declare that class's API. Restating five hundred lines of session,
    frame and repaint contract here would create a second description of it
    that could drift, and there is no second implementation to hold to it:
    Windows' answer is `Absent("not available on Windows in this release")`
    (FR-13), reported on the Shell screen, with the CLI and voice
    unaffected. A Windows terminal over ConPTY is deferred and unowned
    (§11); when someone takes it, the Protocol they need is this one plus
    whatever `ShellManager` turns out to promise, and that is the moment to
    write it down — not before.
    """

    id: str

    def available(self) -> Availability: ...

    def manager(self) -> object: ...


# ---------------------------------------------------------------------------
# 8. Audio  —  `vori/platform/audio.py` (§2.11.1, T2.5)
# ---------------------------------------------------------------------------
#
# `AudioDevice` is a service exactly like the seven above: it has a row in
# `SERVICES`, `select.py` chooses it the same way, and the report prints it
# the same way. Its Protocol and its five supporting types are in
# `audio.py` because it is the one service whose contract is a timing
# contract — 16 kHz float32 mono, exactly `CFG.VAD_FRAME` samples per
# callback, silence as zeros and never a gap — inherited verbatim from
# `vori/transport.py` and binding three native implementations that have
# never been held to it.
#
# Until that file lands, `select.choose("audio")` answers `Absent` on every
# target, which is the truth: there is no audio implementation under this
# seam yet.
