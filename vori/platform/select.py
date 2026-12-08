"""Which implementation of each OS service this machine runs.

Design §2.8, FR-3, FR-33. The table below is data: a service, a target key,
an ordered list of candidates. The selector imports the first candidate
that says it can run here, builds it, lets it prove itself where it can,
and reports what it passed over on the way.

It obeys the same three rules as the inference seam's selector, and shares
the machinery for all three with it (`vori/capability.py`):

- **Nothing is selected at import time.** An implementation module is
  imported only when it is chosen (§2.8 item 4), so a Mac never imports
  `winreg` and a Linux box never imports `keyring`'s macOS backend.
- **An override refuses rather than falling back.** `VORI_BACKENDS=
  secrets=keyring,audio=wasapi_apm` names an implementation per service;
  one that this machine cannot run is a start-up refusal with the reason.
  Falling back to something else would hand the operator a session that is
  not the one they asked for and print a report they would have to read
  closely to notice — ADR 0035's fail-closed rule, applied to a name they
  typed (FR-33).
- **A target with no implementation is absent, with a sentence.** Not an
  exception, not `None`, not a stub that no-ops: `Absent(service, reason)`,
  which the report, the Settings row and the panel all render (FR-13).

The one thing this selector does that the inference one does not is
`verify()`. §2.8 item 2: an audio candidate that fails its self-check is
not available and the next candidate is tried. That is the generalisation
of `session._start_aec`'s relaunch-once loop, which exists because macOS's
voice-processing unit comes up dead, pass-through or working at random per
launch — and "a fresh launch fixes it" is not a Mac-specific property of
flaky audio stacks. The loop is here rather than in the audio module so
that every implementation of every service gets it for free the day it
needs it.

**An implementation module that fails to import is a refusal, not an
absence.** A module that is simply not there yet is absent — that is every
service's state today, before T2.2 and T2.3 move and write them, and the
report says so honestly. A module that exists and raises on import is a
broken bundle. The rule that follows, for everyone writing under
`darwin/`, `windows/` and `linux/`: **an implementation module must import
cleanly on its own target even when its OS library is missing** — put that
import inside `available()`, which exists to answer exactly that question.
The difference matters because "this machine has no secret service" and
"we shipped a build whose secrets module does not load" are different
sentences, and only one of them is the user's problem.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

from ..capability import (DISABLED_BY_OVERRIDE, Absent, Availability,
                          OFF, Selection, SelectionRefused, Tried,
                          check_namespace, elsewhere, import_implementation,
                          nothing_worked, overrides_for, row_for, target_key)
from ..config import CFG
from . import services as S

__all__ = ["Candidate", "CANDIDATES", "choose", "reselect", "use",
           "choose_all", "selections", "reset", "VERIFY_ATTEMPTS"]


@dataclass(frozen=True)
class Candidate:
    """One implementation of one service: the name it is known by, and the
    module it lives in.

    `name` is the string the candidate table, `VORI_BACKENDS` and the
    report all use, and it must equal the module's own `id` — a module
    filed under a name that is not its own is a loud mismatch here rather
    than a silently unreachable implementation.

    One module per candidate, always. `windows/audio_comms.py` and
    `windows/audio_apm.py` are two modules for the two Windows audio
    candidates (§2.11.9's "one extra module"), rather than one module with
    two entry points, so that every implementation in the tree satisfies
    the same four-name contract (`services.Implementation`).
    """

    name: str
    module: str
    package: str = __package__

    @property
    def path(self) -> str:
        """The importable module path. `package` is `vori.platform` for
        everything real; a test points it at a fixture package so the walk
        can be exercised without the implementations existing."""
        return f"{self.package}.{self.module}"


def _c(name: str, module: str) -> Candidate:
    return Candidate(name, module)


#: service → target key → ordered candidates. An empty tuple (or a target
#: with no row and no `*` row) is a **declared absence**, reported as
#: §2.8's `no implementation for <target> in this release`.
#:
#: There is no `*` row anywhere in this table on purpose. An OS service has
#: no portable fallback: guessing that an unknown target can run the Linux
#: implementation is exactly the "defaulted wider" failure this seam
#: exists to prevent. A new target is a new row.
#:
#: Targets: `darwin-arm64`, `windows-x64`, `windows-arm64`, `linux-x64` (§4).
#: An Intel Mac reads as `darwin-x64`, has no rows, and is honestly absent everywhere —
#: it is not a target (§11).
CANDIDATES: dict[str, dict[str, tuple[Candidate, ...]]] = {
    S.KEEP_AWAKE: {
        "darwin-arm64": (_c("caffeinate", "darwin.keepawake"),),
        "windows-x64": (_c("set_thread_execution_state", "windows.keepawake"),),
        "windows-arm64": (_c("set_thread_execution_state", "windows.keepawake"),),
        "linux-x64": (_c("systemd_inhibit", "linux.keepawake"),),
        "linux-arm64": (_c("systemd_inhibit", "linux.keepawake"),),
    },
    S.AUTOSTART: {
        "darwin-arm64": (_c("launchd", "darwin.autostart"),),
        "windows-x64": (_c("run_key", "windows.autostart"),),
        "windows-arm64": (_c("run_key", "windows.autostart"),),
        "linux-x64": (_c("xdg_autostart", "linux.autostart"),),
        "linux-arm64": (_c("xdg_autostart", "linux.autostart"),),
    },
    S.DEVICE_CHANGES: {
        # The CoreAudio poller stays as it is: `devices.py:1-25` explains
        # why CoreAudio directly and not PortAudio, and that reason is
        # untouched by this seam.
        "darwin-arm64": (_c("coreaudio", "darwin.devices"),),
        "windows-x64": (_c("immnotification", "windows.devices"),),
        "windows-arm64": (_c("immnotification", "windows.devices"),),
        "linux-x64": (_c("pipewire", "linux.devices"),),
        "linux-arm64": (_c("pipewire", "linux.devices"),),
    },
    S.SECRETS: {
        # One candidate name on every target because it is one library;
        # which backend it found is the implementation's own `id`, printed
        # by the report (`keyring.Windows.WinVaultKeyring`).
        "darwin-arm64": (_c("keyring", "darwin.secrets"),),
        "windows-x64": (_c("keyring", "windows.secrets"),),
        "windows-arm64": (_c("keyring", "windows.secrets"),),
        "linux-x64": (_c("keyring", "linux.secrets"),),
        "linux-arm64": (_c("keyring", "linux.secrets"),),
    },
    S.FILE_LOCK: {
        "darwin-arm64": (_c("flock", "darwin.lock"),),
        "windows-x64": (_c("msvcrt", "windows.lock"),),
        "windows-arm64": (_c("msvcrt", "windows.lock"),),
        "linux-x64": (_c("flock", "linux.lock"),),
        "linux-arm64": (_c("flock", "linux.lock"),),
    },
    S.MIC_PERMISSION: {
        "darwin-arm64": (_c("tcc_helper", "darwin.mic"),),
        "windows-x64": (_c("consent_store", "windows.mic"),),
        "windows-arm64": (_c("consent_store", "windows.mic"),),
        # Not a missing implementation: `no_prompt` is our answer, given by
        # our implementation, because desktop Linux has no OS-level
        # microphone authorization to read (§2.11.6, FR-12's last line).
        "linux-x64": (_c("no_prompt", "linux.mic"),),
        "linux-arm64": (_c("no_prompt", "linux.mic"),),
    },
    S.TERMINAL: {
        "darwin-arm64": (_c("pty", "darwin.terminal"),),
        # The module exists and declares itself unavailable with FR-13's
        # sentence, rather than the row being empty: the Shell screen shows
        # that sentence, not a generic "no implementation" (T2.3).
        "windows-x64": (_c("declared_absent", "windows.terminal"),),
        "windows-arm64": (_c("declared_absent", "windows.terminal"),),
        "linux-x64": (_c("pty", "linux.terminal"),),
        "linux-arm64": (_c("pty", "linux.terminal"),),
    },
    S.AUDIO: {
        "darwin-arm64": (_c("coreaudio_vpio", "darwin.audio"),),
        # OS canceller first, bundled AEC3 second, on both targets that
        # have the choice — availability, not quality (§2.11.9). Which one
        # is live is decided by `verify()`, never assumed: a machine with
        # no AEC APO opens the stream fine and cancels nothing.
        "windows-x64": (_c("wasapi_comms", "windows.audio_comms"),
                        _c("wasapi_apm", "windows.audio_apm")),
        "windows-arm64": (_c("wasapi_comms", "windows.audio_comms"),
                          _c("wasapi_apm", "windows.audio_apm")),
        "linux-x64": (_c("pipewire_echocancel", "linux.audio_echocancel"),
                      _c("pipewire_apm", "linux.audio_apm")),
        "linux-arm64": (_c("pipewire_echocancel", "linux.audio_echocancel"),
                        _c("pipewire_apm", "linux.audio_apm")),
    },
}

#: How many times a candidate's `verify()` is given before the selector
#: moves on. Two, not one: `session._start_aec` already relaunches once
#: because macOS 26's voice-processing unit comes up dead, pass-through or
#: working at random per launch (`darwin/audio.py`'s `self_check` is the
#: measurement that
#: found it). Two, not five: a failing self-check costs about a second of
#: audio each time, and a candidate that needs three goes is a candidate
#: that should be reported as unreliable rather than retried into looking
#: fine.
VERIFY_ATTEMPTS = 2

#: Re-entrant, and held across the whole selection rather than just around
#: the cache. Two threads arriving at `choose("audio")` at once must not
#: both open the device — the loser's unit would be a second process
#: holding the microphone, which looks exactly like the failure the
#: self-check is for. Re-entrant because an implementation may legitimately
#: select another service while it builds: the audio unit asks
#: `device_changes` what the current pair is (§2.11.7).
_lock = threading.RLock()
_chosen: dict[str, Selection] = {}


# ---------------------------------------------------------------------------
# Choosing
# ---------------------------------------------------------------------------

def choose(service: str, *, table: dict | None = None,
           target: str | None = None,
           overrides: dict[str, str] | None = None) -> Selection:
    """Select the implementation of `service` for this machine.

    Memoised: services are process-wide singletons — one device poller, one
    wake assertion, one audio unit — and callers arrive at different times
    (the vault file lock is taken during bootstrap, the audio unit during
    `VoiceSession.start`). The cache is what makes "selected once, reported
    once" true anyway.

    The three keyword arguments exist for tests and take the call off the
    cache entirely: a test's fixture table must never become the process's
    answer.

    Raises `services.UnknownService` for a name nothing mints, and
    `SelectionRefused` for an override that cannot be honoured or an
    implementation module that raises on import. Never raises because a
    machine lacks something — that answer is an `Absent` in `Selection.slot`.
    """
    S.check_service(service)
    direct = table is not None or target is not None or overrides is not None
    if direct:
        return _select(service,
                       CANDIDATES if table is None else table,
                       target_key() if target is None else target,
                       overrides or {})

    with _lock:
        hit = _chosen.get(service)
        if hit is not None:
            return hit
        check_namespace()
        sel = _select(service, CANDIDATES, target_key(),
                      overrides_for(S.SERVICES))
        _chosen[service] = sel
        return sel


def reselect(service: str, **kw) -> Selection:
    """Forget one service's memoised selection and choose again.

    Not `reset()`, which drops every service, and not a second `choose()`,
    which would hand back the object already in the cache. This exists for
    one shape of caller, and audio is the only service with it today: an
    implementation that *is* a live device, which the session tears down
    itself and then needs back.

    `session._start_aec` is that caller. The reprobe path stops the unit
    before it refreshes PortAudio (`session.py`'s teardown stage), and what
    brings speaker mode back has to be a fresh build — with `verify()`'s
    retry, because a relaunched voice-processing unit comes up dead,
    pass-through or working at random and a device change is a relaunch.

    **The caller owns stopping what it held.** This function does not touch
    the previous selection's object: it cannot know whether that object is
    still bound to an `Ears` somewhere, and closing something still in use
    is worse than leaving it to the one place that knows.
    """
    S.check_service(service)
    with _lock:
        _chosen.pop(service, None)
    return choose(service, **kw)


def use(service: str, **kw):
    """`choose(service).slot` — the implementation, or an `Absent`.

    The ordinary call. Narrow with `capability.is_absent()` where there is
    a degraded path, and `capability.require(slot, door=…)` where there is
    not.
    """
    return choose(service, **kw).slot


def choose_all(**kw) -> dict[str, Selection]:
    """Select every service, audio first.

    Audio leads because the coupling probe and the self-check both need it,
    and because a session with no audio should say so before it spends
    thirty seconds loading Whisper (§2.8 item 4). The rest follow in
    `SERVICES` order, which is the order the report prints.
    """
    order = (S.AUDIO,) + tuple(s for s in S.SERVICES if s != S.AUDIO)
    return {s: choose(s, **kw) for s in order}


def selections() -> dict[str, Selection]:
    """Every selection made so far, for the start-up report (§2.10, T2.10).
    A copy: the report must not be able to edit what was chosen."""
    with _lock:
        return dict(_chosen)


def reset() -> None:
    """Forget every selection. For tests, and for nothing else — a session
    that re-selects mid-flight would leave the previous implementation's
    threads and streams running with nobody holding them."""
    with _lock:
        _chosen.clear()


# ---------------------------------------------------------------------------
# The walk
# ---------------------------------------------------------------------------

def _select(service: str, table: dict, target: str,
            overrides: dict[str, str]) -> Selection:
    # `CFG.LOCAL_AUDIO = False` is an install-time declaration that this
    # machine has no local audio hardware, ever — checked before the
    # candidate walk even starts, so a headless box never imports
    # `sounddevice` or shells out to `pactl` on the way to an answer it
    # already knows (bullet 1).
    if service == S.AUDIO and not CFG.LOCAL_AUDIO:
        # Lazy: `platform.audio` pulls in numpy for its dataclasses, and
        # this seam's own contract (module docstring, above) is that
        # `vori.platform.select` imports cleanly with none of that on a
        # machine that has never built an audio stack at all.
        from .audio import NO_LOCAL_AUDIO_REASON
        return Selection(service, Absent(service, NO_LOCAL_AUDIO_REASON))

    row: tuple[Candidate, ...] = tuple(row_for(table.get(service, {}), target))
    wanted = overrides.get(service)

    if wanted == OFF:
        return Selection(service, Absent(service, DISABLED_BY_OVERRIDE),
                         overridden=True)

    if wanted is not None:
        return _forced(service, table, target, row, wanted)

    tried: list[Tried] = []
    for cand in row:
        module, why = _load(cand, service)
        if module is None:
            tried.append(Tried(cand.name, why))
            continue
        ok = _usable(module, cand)
        if not ok:
            tried.append(Tried(cand.name, ok.reason))
            continue
        built, why = _build(module, cand, service)
        if built is None:
            tried.append(Tried(cand.name, why))
            continue
        tried.append(Tried(cand.name))
        return Selection(service, built, name=cand.name,
                         id=_id_of(built, cand.name), tried=tuple(tried))

    return Selection(service, Absent(service, nothing_worked(target, tried)),
                     tried=tuple(tried))


def _forced(service: str, table: dict, target: str,
            row: tuple[Candidate, ...], wanted: str) -> Selection:
    """An override names one implementation. It runs, or start-up refuses.

    No fallback and no second candidate: the operator named one thing.
    """
    cand = next((c for c in row if c.name == wanted), None)
    if cand is None:
        raise SelectionRefused(
            f"VORI_BACKENDS asks for {service}={wanted}, which is not an "
            f"implementation of {service} on {target}. "
            f"{elsewhere(table, service, wanted, target)}")

    module, why = _load(cand, service)
    if module is None:
        raise SelectionRefused(
            f"VORI_BACKENDS asks for {service}={wanted}, which cannot be "
            f"used on this machine: {why}")
    ok = _usable(module, cand)
    if not ok:
        raise SelectionRefused(
            f"VORI_BACKENDS asks for {service}={wanted}, which cannot be "
            f"used on this machine: {ok.reason}"
            + (f" ({ok.hint})" if ok.hint else ""))
    built, why = _build(module, cand, service)
    if built is None:
        raise SelectionRefused(
            f"VORI_BACKENDS asks for {service}={wanted}, which cannot be "
            f"used on this machine: {why}")
    return Selection(service, built, name=cand.name,
                     id=_id_of(built, cand.name), overridden=True,
                     tried=(Tried(cand.name),))


def _load(cand: Candidate, service: str):
    """Import a candidate's module and check it is filed under its own name.

    The import itself is `capability.import_implementation` — shared with
    the inference selector, because "not built yet" and "that is a broken
    build" are one distinction and must stay one sentence each.
    """
    module, why = import_implementation(cand.path, service, cand.name)
    if module is None:
        return None, why
    claimed_service = getattr(module, "service", None)
    claimed_id = getattr(module, "id", None)
    if claimed_id != cand.name or claimed_service != service:
        raise SelectionRefused(
            f"{cand.path} is filed in the table as {service}={cand.name} but "
            f"calls itself {claimed_service}={claimed_id}. One of the two is "
            f"wrong, and a mismatch here is an implementation nothing can "
            f"reach.")
    return module, ""


def _usable(module, cand: Candidate) -> Availability:
    """`module.available()`, with its contract enforced."""
    fn = getattr(module, "available", None)
    if fn is None:
        raise SelectionRefused(
            f"{cand.path} has no available(); every implementation module "
            f"answers whether it can run here (services.Implementation)")
    result = fn()
    if not isinstance(result, Availability):
        raise SelectionRefused(
            f"{cand.path}.available() returned {result!r}; it must return a "
            f"capability.Availability, so an unavailable implementation "
            f"always carries the reason")
    return result


def _build(module, cand: Candidate, service: str):
    """Build the implementation and let it prove itself. `(obj, "")` or
    `(None, why-not)`.

    `verify()` is optional and audio is the only service that has one. It
    gets `VERIFY_ATTEMPTS` goes, because the failure it catches is
    intermittent by nature; a candidate that never passes is not available
    and the next one is tried.
    """
    last = ""
    for attempt in range(VERIFY_ATTEMPTS):
        try:
            built = module.build()
        except Exception as e:
            last = f"build failed: {e!r}"
            continue
        verify = getattr(built, "verify", None)
        if verify is None:
            return built, ""
        try:
            verdict = verify()
        except Exception as e:
            last = f"verify raised: {e!r}"
            _discard(built)
            continue
        if not isinstance(verdict, Availability):
            raise SelectionRefused(
                f"{cand.path}'s verify() returned {verdict!r}; it must "
                f"return a capability.Availability")
        if verdict:
            return built, ""
        last = verdict.reason
        _discard(built)
        if attempt + 1 < VERIFY_ATTEMPTS:
            last = f"{last} (retried once)"
    return None, last or "did not come up"


def _discard(built) -> None:
    """Close an implementation that failed to prove itself.

    A rejected audio candidate has an open stream and a helper process
    behind it; leaving it running while the next candidate opens its own is
    two processes holding one microphone, which is a failure mode that
    looks exactly like the one we were testing for.
    """
    for name in ("stop", "close"):
        fn = getattr(built, name, None)
        if fn is None:
            continue
        try:
            fn()
        except Exception:
            pass
        return


def _id_of(built, fallback: str) -> str:
    """What the report prints. The object's own `id` where it has one — the
    secrets implementation discovers which backend it found and says so —
    and the candidate name otherwise."""
    got = getattr(built, "id", None)
    return got if isinstance(got, str) and got else fallback
