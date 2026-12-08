"""What both seams share when they choose an implementation.

platform-independence builds two seams, not one. `vori/inference/` picks a
backend for each of the seven model roles from the hardware present;
`vori/platform/` picks an implementation for each of the eight OS services
from the target it is running on. They probe different things, their
candidate tables are their own, and neither can select for the other.

Three things are not their own, and this module holds exactly those three.
Each is here because a second copy of it is not a duplicate — it is a
disagreement waiting to happen, in a place where a disagreement reads to
the user as a lie.

1. **`VORI_BACKENDS` is one variable whose namespace spans both seams.**
   `VORI_BACKENDS="stt=ct2,audio=wasapi_apm"` names a role and a service in
   one string. Two private parsers cannot tell an unknown key from the
   other seam's key, so a typo (`audi=wasapi_apm`) would be silently
   dropped by both and the session would start with the implementation the
   operator thought they had replaced — defaulting wider on a typo, which
   is the failure ADR 0035 exists to forbid.

2. **Absence has one shape.** `Absent(capability, reason)` is the value
   that sits in a slot with no implementation behind it, in either seam.
   The start-up report (§2.10) prints roles and services in one object with
   one spelling of absence; a consumer that has to know which seam an
   absence came from before it can read it is a consumer with two code
   paths for one fact.

3. **The target key is one string.** `f"{os}-{arch}"`, normalised once
   (`x64`, never `x86_64` or `AMD64`), because both candidate tables key on
   it and the report prints it once. A second normaliser is how
   `windows-AMD64` becomes a target nothing has a row for.

Nothing else belongs here. Hardware probing, weight fetching, the
self-check retry, the candidate tables and the Protocols themselves all
stay in the seam that owns them: this module is the vocabulary, not the
selector.

There is one exception, and it is still vocabulary rather than policy:
`import_implementation`, `nothing_worked` and `elsewhere` at the foot of
this file. Each is a *sentence* the user reads — "not built yet", "that is
a broken build", "there are none on linux-x64" — and the distinction
`import_implementation` draws between a module that is missing and a module
that is broken is the subtle one in both walks. Two copies of those would
drift, and the day they did, one seam would be calling a missing
implementation what the other calls a broken build. Each selector still
owns its own walk; it just does not own its own wording.

**A slot holds an implementation or an `Absent` — never `None`.** Design
§2.8 writes `Selection(role, backend | None, …)`; both seams have gone the
other way, deliberately, and this is the record of why. `None` carries no
reason, and FR-8 requires every absence to be reportable: the panel line,
the Settings row and the JSON entry all need the sentence that says what is
missing and what the person can do about it. `None` also disappears into an
`if not slot:` written for something else. `Absent` is truthy on purpose,
so the only way to test for it is to mean it. The inference seam's
`Selection` adds a read-only `backend` property that *is* `None` when the
slot is absent, because §2.8's shape is what T1.4's done-condition and the
start-up report both quote — but it is a second reading of the slot, never
a second place to put a value. The `Absent` is still what sits there.

This module imports nothing from `vori` and nothing OS-specific. It must
stay importable on a machine with no inference runtime, no audio stack and
no vori configuration built yet — the file lock is taken before `CFG`
exists, and it selects an implementation like everything else.

**The convergence is closed.** `vori/inference/roles.py` (T1.1) landed on
the same day as this file and minted its own `Absent`, `RoleAbsent` and
the rest of this vocabulary, because both seams needed it and neither
could edit the other. `roles.py` now deletes its own absence section and
re-exports these instead: `RoleAbsent = CapabilityAbsent`, and `Absent`
here is the only `Absent` there is — `Absent.role` is a read-only alias
for `Absent.capability`, kept for callers already written against the
inference seam. An `isinstance` check written against either seam sees an
absence produced by the other.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import platform as _platform  # stdlib; `vori/platform/` does not shadow it
import sys
import sysconfig as _sysconfig
from dataclasses import dataclass, field
from typing import TypeVar

__all__ = [
    # absence
    "ABSENT", "Absent", "CapabilityAbsent", "is_absent", "reason_of",
    "require", "no_implementation", "WEIGHTS_NOT_FETCHED",
    "DISABLED_BY_OVERRIDE",
    # can it run here
    "Availability",
    # the target
    "ANY", "detect_target", "target_key", "row_for", "windows_machine",
    # the override
    "OVERRIDE_ENV", "OFF", "SelectionRefused", "parse_overrides",
    "overrides_for", "known_capabilities", "check_namespace",
    # what a selection is
    "Tried", "Selection",
    # the walk, shared by both selectors
    "import_implementation", "nothing_worked", "elsewhere",
]


# ---------------------------------------------------------------------------
# Absence
# ---------------------------------------------------------------------------

#: The one word. The report's key, the panel's prefix, the Settings row's
#: state. One spelling, because the copy, the JSON and the log line are all
#: read by the same person.
ABSENT = "absent"


def no_implementation(target: str) -> str:
    """§2.8's exact wording for a capability with no candidate at all here.

    A function rather than a format string because the target is always
    interpolated and the sentence must not drift between the selector, the
    report and the Settings row that quotes it.
    """
    return f"no implementation for {target} in this release"


#: §2.8: a candidate that exists and would run, but whose weights are not on
#: disk yet. Absent *for now*, and the fetcher is the remedy.
WEIGHTS_NOT_FETCHED = "weights not fetched"

#: `VORI_BACKENDS=addressing=none`, `terminal=none`. The operator asked for
#: this capability to be off. A declared absence like any other, so nothing
#: downstream needs a special case for it.
DISABLED_BY_OVERRIDE = "disabled by configuration"


class CapabilityAbsent(RuntimeError):
    """`require()` was called at a door that cannot degrade, and the
    capability was absent. Carries the reason, so the refusal explains
    itself rather than making the reader go and find out."""


@dataclass(frozen=True)
class Absent:
    """A capability with no implementation on this machine, and why.

    Not an error and not a falsy stand-in: this is the honest value that
    sits in the slot. Callers above either seam narrow it explicitly —
    `is_absent(slot)` for the ones that can degrade, `require(slot,
    door=…)` for the ones that cannot.

    `reason` is mandatory and non-empty. An absence with no reason is the
    hole FR-8 exists to close: the user is told a capability is missing and
    given nothing to do about it.

    **`Absent` refuses, it does not pretend.** Reading it is always safe —
    `bool()`, `str()`, `.reason`, `repr()` — because reporting an absence
    must never raise. Reaching through it for a method the real
    implementation would have had raises `CapabilityAbsent` instead of
    quietly doing nothing, because a silent no-op is the "proceeded with a
    weaker capability than the record asked for" case ADR 0035 names.
    """

    capability: str
    reason: str

    def __post_init__(self) -> None:
        if not self.capability.strip():
            raise ValueError("an absence must name the capability it is about")
        if not self.reason.strip():
            raise ValueError(
                f"an absent {self.capability} must say why; an unexplained "
                "absence is not reportable (FR-8)"
            )

    @property
    def role(self) -> str:
        """Alias for `capability`, for callers already written against the
        inference seam's `Absent(role, reason)` — one class, two names for
        the field it was minted under."""
        return self.capability

    def as_report(self) -> dict[str, str]:
        """§2.10's shape: `{"absent": "<reason>"}` — the whole entry for
        this capability in the start-up report."""
        return {ABSENT: self.reason}

    def __str__(self) -> str:
        """`absent: <reason>` — the one-line form the start-up panel and the
        session log use."""
        return f"{ABSENT}: {self.reason}"

    def __getattr__(self, name: str):
        # Dunders must still miss the ordinary way: copy, pickle and the
        # interpreter itself probe for them and expect AttributeError.
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        # Read the fields out of __dict__ rather than through attribute
        # access: a half-built instance (copy, unpickle) has neither, and
        # reaching for them here would recurse into this method forever.
        held = object.__getattribute__(self, "__dict__")
        what = held.get("capability") or "this capability"
        raise CapabilityAbsent(
            f"{what}.{name} was called, but {what} is absent on this "
            f"machine — {held.get('reason', 'no reason recorded')}"
        )


_T = TypeVar("_T")


def is_absent(slot: object) -> bool:
    """True when this slot holds a declared absence.

    The only correct test. `if slot:` is not, because `Absent` is
    deliberately truthy — a declared absence must not vanish into a
    falsiness check that was written for `None`.
    """
    return isinstance(slot, Absent)


def reason_of(slot: object) -> str | None:
    """The reason a slot is absent, or `None` when it holds something."""
    return slot.reason if isinstance(slot, Absent) else None


def require(slot: _T | Absent, *, door: str) -> _T:
    """Return the implementation, or refuse at `door` with the reason.

    For the call sites that genuinely cannot degrade. Most cannot use this:
    FR-2's whole point is that a missing capability is survivable, so the
    normal shape is `if is_absent(slot): <the degraded path>`. Reach for
    `require()` only where proceeding would mean proceeding with a wider or
    weaker capability than the caller asked for.
    """
    if isinstance(slot, Absent):
        raise CapabilityAbsent(
            f"{door}: {slot.capability} is absent — {slot.reason}")
    return slot


# ---------------------------------------------------------------------------
# Can this implementation run here
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Availability:
    """Can this implementation run on this machine, and if not, why not.

    §2.8 writes this as `bool | str` — `True`, or the reason it is not. It
    is a record instead because every call site would otherwise have to
    write `r is True` before narrowing a `str`, and because a bare `False`,
    which that shape permits, is an unavailable implementation with no
    reason: the same unreportable hole `Absent` refuses. `ok=False` with an
    empty reason raises here rather than surfacing as a blank Settings row.

    `hint` is the remedy where there is one — "install gnome-keyring",
    "run the weights fetch" — and is separate from `reason` because the
    report prints the reason and the surface offers the hint.
    """

    ok: bool
    reason: str = ""
    hint: str = ""

    def __post_init__(self) -> None:
        if not self.ok and not self.reason.strip():
            raise ValueError(
                "an unavailable implementation must say why — a bare False "
                "is not reportable (FR-8)"
            )

    @classmethod
    def yes(cls, hint: str = "") -> "Availability":
        return cls(True, "", hint)

    @classmethod
    def no(cls, reason: str, hint: str = "") -> "Availability":
        return cls(False, reason, hint)

    def __bool__(self) -> bool:
        return self.ok


# ---------------------------------------------------------------------------
# The target
# ---------------------------------------------------------------------------

#: The candidate tables' wildcard row: "every target that has no row of its
#: own". An empty list there is a declared absence, not an oversight.
ANY = "*"

_OS = {
    "darwin": "darwin",
    "linux": "linux",
    "win32": "windows",
    "cygwin": "windows",
}

_ARCH = {
    "arm64": "arm64",
    "aarch64": "arm64",
    "x86_64": "x64",
    "amd64": "x64",
    "x64": "x64",
    "i386": "x86",
    "i686": "x86",
}


def windows_machine() -> str:
    """The arch this *process* can load, on Windows.

    `platform.machine()` reports the host's arch, not the process's — Prism
    happily runs our x64 build on an ARM64 host and `machine()` still
    answers ``ARM64``, so `detect_target()` would look up `windows-arm64`
    and find nothing, while the bundled x64 binaries would run perfectly.
    (macOS's Rosetta is not this bug: it patches `uname()` so an emulated
    process already reads its own arch, not the host's — this seam is
    Windows-only.)

    `sysconfig.get_platform()` instead reports the interpreter's own build
    target — `win-amd64`, `win-arm64`, `win32` — which is exactly the set
    of binaries this process can load, emulated or not. A native ARM64
    interpreter still reports `win-arm64`, so a real arm64 machine still
    resolves to `windows-arm64` (ADR 0035: refuse, don't default wider).
    """
    plat = _sysconfig.get_platform()
    if plat.startswith("win-"):
        return plat[len("win-"):]
    if plat == "win32":
        return "x86"
    return plat


def detect_target() -> tuple[str, str]:
    """`(os, arch)` for this machine, normalised.

    Anything unrecognised passes through verbatim rather than being mapped
    to the nearest thing we do know: a machine we have never heard of must
    read as a target with no implementations — which every table answers
    honestly — and never as a target we happen to have a row for. That is
    the same refusal ADR 0035 asks of an id that will not resolve, applied
    to the machine itself.
    """
    os_name = _OS.get(sys.platform, sys.platform)
    if sys.platform == "win32":
        machine = windows_machine().lower()
    else:
        machine = (_platform.machine() or "").lower()
    return os_name, _ARCH.get(machine, machine or "unknown")


def detect_host_arch() -> str:
    """The arch of the *machine*, normalised the same way `detect_target()`
    normalises the process's — for the start-up report's "process on host"
    line, and nothing that selects anything.

    The two differ only under emulation: an x64 build under Windows' Prism
    (where `platform.machine()` answers the host's arch — the very reason
    `windows_machine()` exists) or under macOS's Rosetta (where `uname()`
    is patched to the process's arch, so the host is asked through
    `sysctl.proc_translated`). Best effort, never raising: a probe that
    fails reports the process's own arch, which reads as "native".
    """
    _, proc = detect_target()
    try:
        if sys.platform == "win32":
            host = (_platform.machine() or "").lower()
            return _ARCH.get(host, host or proc)
        if sys.platform == "darwin":
            import subprocess
            out = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"],
                                 capture_output=True, text=True, timeout=2)
            if out.stdout.strip() == "1":
                return "arm64"
    except Exception:
        pass
    return proc


def target_key(os_name: str | None = None, arch: str | None = None) -> str:
    """`f"{os}-{arch}"` — both candidate tables' key, and the report's
    `target`. `windows-arm64` is a distinct key the tables can gain without
    touching either selector (§2.8)."""
    if os_name is None or arch is None:
        detected_os, detected_arch = detect_target()
        os_name = detected_os if os_name is None else os_name
        arch = detected_arch if arch is None else arch
    return f"{os_name}-{arch}"


def row_for(table: dict, target: str):
    """The row for `target`, falling back to the `ANY` row, else `()`.

    One lookup rule for both seams' tables, so "no row" and "an empty row"
    stay the same answer — a declared absence — wherever they are read.
    """
    if target in table:
        return table[target]
    return table.get(ANY, ())


# ---------------------------------------------------------------------------
# The override
# ---------------------------------------------------------------------------

#: The environment variable behind `CFG.BACKENDS`. Read from the
#: environment here, not through `CFG`, for two reasons: the vault file
#: lock is selected and taken before configuration exists, and this module
#: must stay importable with nothing else in the tree built (T2.1's done
#: condition). When `CFG.BACKENDS` lands it is `_env("BACKENDS", "")` —
#: literally this string — so a test overrides the environment, never the
#: `CFG` field.
OVERRIDE_ENV = "VORI_BACKENDS"

#: `VORI_BACKENDS=addressing=none`: turn this capability off deliberately.
OFF = "none"


class SelectionRefused(RuntimeError):
    """Selection could not honour what it was asked for, and refuses rather
    than choosing something else.

    Raised at start-up, where the operator is present to read it. Every
    case is a stated intention that cannot be met — never a machine that
    simply lacks something:

    - an override naming an implementation that is not a candidate, or is a
      candidate that is unavailable here (§2.8 item 3, FR-33);
    - a malformed `VORI_BACKENDS` entry, or a key that is neither a role
      nor a service;
    - an implementation module that is in the build and raises on import.

    A capability asked for by a name nothing mints is each seam's own
    `UnknownRole` / `UnknownService` — a `LookupError`, because it is a
    lookup that missed rather than a choice that could not be made.

    A machine with no implementation is `Absent`, which is neither of these
    and is not an error at all.
    """


def parse_overrides(raw: str | None = None) -> dict[str, str]:
    """`"stt=ct2,audio=wasapi_apm"` → `{"stt": "ct2", "audio": "wasapi_apm"}`.

    Malformed input refuses. An entry with no `=`, an empty key or value, or
    a key given twice is a typo in a line the operator typed on purpose;
    silently dropping it hands them a session that is not the one they asked
    for and says nothing about it.
    """
    if raw is None:
        raw = os.environ.get(OVERRIDE_ENV, "")
    out: dict[str, str] = {}
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        if "=" not in entry:
            raise SelectionRefused(
                f"{OVERRIDE_ENV} entry {entry!r} is not key=value")
        key, _, value = entry.partition("=")
        key, value = key.strip(), value.strip()
        if not key or not value:
            raise SelectionRefused(
                f"{OVERRIDE_ENV} entry {entry!r} is not key=value")
        if key in out:
            raise SelectionRefused(
                f"{OVERRIDE_ENV} names {key!r} twice ({out[key]!r} and "
                f"{value!r}); one of them would be ignored")
        out[key] = value
    return out


def overrides_for(keys, raw: str | None = None) -> dict[str, str]:
    """The overrides belonging to one seam.

    Keys outside `keys` are left alone — they are the other seam's, and
    this function has no standing to judge them. `check_namespace()` is
    what refuses a key that is nobody's.
    """
    keys = set(keys)
    return {k: v for k, v in parse_overrides(raw).items() if k in keys}


def known_capabilities() -> tuple[str, ...] | None:
    """Every legal `VORI_BACKENDS` key, or `None` if the whole namespace is
    not knowable yet.

    Each half is minted in the module that owns it — `roles.ROLES` and
    `services.SERVICES`, one constructor each (ADR 0035 step 1) — and
    assembled here rather than re-listed, so the two can never disagree.
    The imports are deferred: both seams import this module at module
    scope, and a module-scope import back would be a cycle.

    `None` when either seam's module is not importable — during this
    project that is the ordinary state, since the two seams land in
    different phases.
    """
    try:
        from .inference.roles import ROLES
    except Exception:
        return None
    try:
        from .platform.services import SERVICES
    except Exception:
        return None
    return tuple(ROLES) + tuple(SERVICES)


def check_namespace(raw: str | None = None) -> None:
    """Refuse a `VORI_BACKENDS` key that belongs to neither seam.

    Skipped, deliberately and silently, while `known_capabilities()` is
    partial: a half-known namespace cannot tell a typo from the other
    seam's key, and guessing there is exactly the failure this check
    exists to prevent. Refusing a legal key is worse than missing a typo.
    """
    known = known_capabilities()
    if known is None:
        return
    for key in parse_overrides(raw):
        if key not in known:
            raise SelectionRefused(
                f"{OVERRIDE_ENV} names {key!r}, which is neither a role nor "
                f"a service; known keys are {', '.join(sorted(known))}")


# ---------------------------------------------------------------------------
# What a selection is
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Tried:
    """One candidate the selector considered. `why` is empty for the one it
    chose, and the reason it moved on for every other."""

    name: str
    why: str = ""


@dataclass(frozen=True)
class Selection:
    """What a seam chose for one capability, and what it passed over.

    `slot` is the live object or an `Absent` — the value callers hold. The
    rest is for the report: `id` is what gets printed (an implementation
    that discovers its own identity at runtime, like `keyring`'s backend,
    supplies it; everything else prints the candidate name), and `tried` is
    §2.10's `candidates_tried` with the reason each one was passed over.
    """

    capability: str
    slot: object
    name: str = ""
    id: str = ""
    overridden: bool = False
    tried: tuple[Tried, ...] = field(default_factory=tuple)

    @property
    def absent(self) -> bool:
        return is_absent(self.slot)

    @property
    def reason(self) -> str:
        return reason_of(self.slot) or ""

    def describe(self) -> str:
        """The panel's one line: `coreaudio_vpio (override)`, or
        `absent: no implementation for windows-x64 in this release`."""
        if self.absent:
            return str(self.slot)
        return f"{self.id or self.name}{' (override)' if self.overridden else ''}"


# ---------------------------------------------------------------------------
# The walk's shared sentences
# ---------------------------------------------------------------------------

def import_implementation(path: str, capability: str, name: str):
    """Import a candidate's module. `(module, "")`, or `(None, why-not)`.

    Shared by both selectors because the distinction it draws is the subtle
    one. A module that is not in the tree is **not built yet** — an honest
    absence, and during this project the ordinary state of half the
    candidate table. A module that is in the tree and raises on import is a
    **broken build**, which refuses: an implementation module must import
    cleanly on its own target even when the library it wraps is missing,
    with that check inside `available()`. Only one of those two is the
    user's problem, and a seam that called them by each other's name would
    send them to the wrong remedy.
    """
    try:
        spec = importlib.util.find_spec(path)
    except ModuleNotFoundError:
        spec = None
    except ImportError as e:
        raise SelectionRefused(
            f"{capability}: the {name} implementation ({path}) could not be "
            f"looked up: {e}")
    if spec is None:
        return None, f"not built yet ({path})"
    try:
        return importlib.import_module(path), ""
    except Exception as e:
        raise SelectionRefused(
            f"{capability}: the {name} implementation ({path}) is in this "
            f"build and failed to import: {e!r}. That is a broken build, not "
            f"a missing capability — an implementation module must import "
            f"cleanly even where its OS library is absent, with that check "
            f"inside available().")


def nothing_worked(target: str, tried) -> str:
    """The reason an absent capability gives when it *had* candidates.

    Distinguished from an empty row on purpose: "there is no implementation
    for this target" and "there are two and neither one worked on your
    machine" have different remedies, and only the second one has anything
    the person can act on.
    """
    if not tried:
        return no_implementation(target)
    detail = "; ".join(f"{t.name} — {t.why}" for t in tried if t.why)
    return f"no working implementation on this machine: {detail}"


def _named(candidate) -> str:
    """A candidate's name, whether the table holds records or bare strings."""
    return getattr(candidate, "name", candidate)


def elsewhere(table: dict, capability: str, wanted: str, target: str,
              also=()) -> str:
    """The half-sentence a refused override gets: is the name real but foreign?

    Naming a Windows implementation on a Mac is a different mistake from
    naming something that does not exist, and a message that does not
    distinguish them sends the reader looking in the wrong place. Either
    way it ends with what *is* selectable here, because that is the line
    they need next.

    `also` is for names that are reachable but not in the walk — the
    inference seam's fixture, which only an override can select.
    """
    here = [_named(c) for c in row_for(table.get(capability, {}), target)]
    here += [n for n in also if n not in here]
    known = (f"Known here: {', '.join(here)}." if here
             else f"There are none on {target}.")
    for other, row in (table.get(capability) or {}).items():
        if other == target or not any(_named(c) == wanted for c in row):
            continue
        if other == ANY:
            # Only the inference tables have a wildcard row; reaching here
            # means the name is the one every target *without* its own row
            # uses, and this target has one.
            return (f"It is the implementation for every target that has no "
                    f"row of its own, and {target} has one. {known}")
        return f"It is the {other} implementation; this machine is {target}. {known}"
    return known
