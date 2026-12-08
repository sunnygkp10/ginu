"""Startup sequence (storage spec §6) — the only thing server startup calls.

Order is load-bearing: dependency check → home writable → cross-process
lock → open-or-create → classify (repair dirty BEFORE any migration can
commit on top of it) → schema check → index ensure. A vault that exists
but cannot be opened refuses to start and says exactly why — never
silently start fresh (hard rule 4).
"""
from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..capability import is_absent, reason_of, target_key
from ..platform import select as platform_select
from ..platform import services as platform_services
from . import git, paths, vault as vault_mod
from .schema import CURRENT_SCHEMA
from .vault import Vault, commit_message

logger = logging.getLogger(__name__)


class BootstrapRefused(RuntimeError):
    """Startup must not proceed; the message is user-facing and names the
    evidence and the path."""


class VaultLockHeld(BootstrapRefused):
    """A second vori is already running against this vault.

    Its own class, and the only refusal with one, because it is the only
    refusal the session cannot work around. A corrupt vault or a newer
    schema leaves a usable text-mode session with `session.vault` saying
    why (onboarding design §5.4); this one means someone else owns the
    store, so the right answer is to stop with a reason the supervisor can
    show rather than to run half a session against a vault we do not hold.

    A subclass, so every existing `except BootstrapRefused` still catches
    it and nothing that handled the old message stops handling it."""


@dataclass
class BootReport:
    vault: Vault
    head: str
    schema: int
    status: str                      # ok | recovered
    recovered_files: list[str] = field(default_factory=list)
    migrated_from: int | None = None
    _lock_fd: int | None = None      # held for the process lifetime
    _lock: object | None = None      # the FileLock handle behind that fd


def _entry_point_is_a_test() -> bool:
    """A test either runs a `test_*.py` script directly or executes under
    pytest; either way it must not silently boot against the real vault
    (one that forgets to set `VORI_HOME` itself would write fixtures into it)."""
    return Path(sys.argv[0]).name.startswith("test_") or "pytest" in sys.modules


def _guard_against_real_home() -> None:
    """The one choke point every caller passes through (this module's own
    docstring: "the only thing server startup calls"). A test that forgets
    to set `VORI_HOME` must refuse loudly here, at the write door, rather
    than boot against ~/.vori — resolving the real path in `paths.home()`
    is fine on its own (`scripts/test_storage_paths_git.py` asserts exactly
    that); booting a test against it is not. `VORI_ALLOW_REAL_HOME=1` is the
    explicit escape hatch for anything that ever needs the real store on
    purpose."""
    if "VORI_HOME" in os.environ:
        return
    if os.environ.get("VORI_ALLOW_REAL_HOME") == "1":
        return
    if not _entry_point_is_a_test():
        return
    raise BootstrapRefused(
        f"a test tried to boot against the real vault at {paths.home()}. "
        "Set VORI_HOME to a scratch directory before calling "
        "bootstrap.start(), or VORI_ALLOW_REAL_HOME=1 if this is "
        "deliberate.")


def _check_git() -> None:
    v = git.version()
    if v is None:
        raise BootstrapRefused(
            "git was not found on PATH. Ginu needs git ≥ "
            f"{'.'.join(map(str, git.MIN_VERSION))} "
            "(macOS: `brew install git` · Debian/Ubuntu: `apt install git` · "
            "Fedora: `dnf install git`).")
    if v < git.MIN_VERSION:
        raise BootstrapRefused(
            f"git {v[0]}.{v[1]} is too old; Ginu needs ≥ "
            f"{'.'.join(map(str, git.MIN_VERSION))}.")


def _take_lock(lock_path: Path):
    """Exclusive, non-blocking, held for the process lifetime (§3.2).

    The kernel call is the platform seam's `FileLock` — `flock` on POSIX,
    `msvcrt.locking` on a one-byte region on Windows, both non-blocking —
    and the sentence the user reads is ours. Returns the handle; the
    caller keeps it alive for as long as it wants the vault.

    A machine with no file lock refuses the boot rather than starting
    unlocked. Two voris sharing one vault is the corruption the lock
    exists to prevent, and "we could not enforce it, so we carried on" is
    the defaulted-wider failure ADR 0035 forbids.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = platform_select.use(platform_services.FILE_LOCK)
    if is_absent(lock):
        platform = target_key()
        reason = reason_of(lock)
        logger.warning(f"Memory will be disabled on {platform}: no FILE_LOCK "
                      f"implementation ({reason})")
        raise BootstrapRefused(
            f"Ginu cannot lock the vault on this machine: {reason}. "
            "Two voris sharing one vault would corrupt it, so this build "
            "refuses to start rather than run unlocked.")
    try:
        return lock.acquire(str(lock_path))
    except platform_services.LockHeld:
        raise VaultLockHeld(
            "Another Ginu is already running against this vault.")


def _repair_dirty(vpath: Path, porcelain: str) -> list[str]:
    """§6.3 dirty → recovery commit; fall back to discarding one write."""
    files = [line[3:] for line in porcelain.splitlines() if line.strip()]
    try:
        git.add(vpath)
        git.commit(vpath, commit_message(
            "recovery: commit uncommitted changes found at startup",
            actor="recovery", reason="startup-repair"))
        return files
    except git.GitError:
        git.checkout_paths(vpath, ["."])
        git.clean_paths(vpath, ["."])
        # the write is lost; the caller logs it — still recovered, not fatal
        return files


def start(*, skip_lock: bool = False, seed: bool = True) -> BootReport:
    """Run the §6 sequence. Raises BootstrapRefused rather than guessing.

    `skip_lock` exists for tests that run several bootstraps in one
    process; production always takes the lock. `seed` reaches
    `vault.create()` on a genuinely fresh vault only — it opts a test
    fixture out of the three worked-example seeds (trigger, surface,
    workflow) so it can assert on an empty vault; a real vault is always
    seeded regardless.
    """
    _guard_against_real_home()
    _check_git()

    home = paths.home()
    home.mkdir(parents=True, exist_ok=True)
    if not os.access(home, os.W_OK):
        raise BootstrapRefused(f"{home} is not writable.")

    # The desk is not memory and never blocks boot: a failure here is
    # logged, and the next spawn that needs the desk calls ensure() again.
    try:
        from .. import desk
        desk.ensure()
    except Exception as e:
        logger.warning("desk not ready at boot: %s", e)

    lock = None if skip_lock else _take_lock(paths.lock_file())

    vpath = paths.vault()
    status = "ok"
    recovered: list[str] = []

    absent = not vpath.exists() or not any(vpath.iterdir())
    if absent:
        v = vault_mod.create(vpath, seed=seed)
    else:
        state, detail = vault_mod.classify(vpath)
        if state == "corrupt":
            raise BootstrapRefused(
                f"The vault at {vpath} cannot be opened: {detail}\n"
                "Restore it from a backup, or move the directory aside to "
                "start fresh. Ginu will not delete or re-initialise it.")
        if state == "dirty":
            recovered = _repair_dirty(vpath, detail)
            status = "recovered"
        v = Vault(vpath)

    schema = v.schema_version()
    migrated_from: int | None = None
    if schema > CURRENT_SCHEMA:
        raise BootstrapRefused(
            f"This vault was written by a newer Ginu (schema {schema}, "
            f"this build supports {CURRENT_SCHEMA}).")
    if schema < CURRENT_SCHEMA:
        from . import migrations
        migrations.apply_pending(v, from_schema=schema)
        migrated_from = schema
        schema = v.schema_version()

    # The six system agents, for a vault created before the Agents area
    # existed. A vault `create()` just laid down already has all six, so on
    # the ordinary path this writes nothing and commits nothing. Loud on
    # failure like every other step here, and safe to be: a half-written
    # seed is left in the working tree for the next boot's §6.3 dirty
    # repair to commit, and this run's role names fall back to the generic
    # words rather than to nothing.
    try:
        seeded = vault_mod.seed_system_agents(vpath)
        if seeded:
            git.add(vpath, seeded)
            git.commit(vpath, commit_message(
                "vori: add the six system agents",
                actor="vori", reason="seed-system-agents"))
    except Exception as e:
        raise BootstrapRefused(
            f"The vault at {vpath} is missing Ginu's own six agents and "
            f"they could not be written: {e}") from e

    return BootReport(vault=v, head=v.head(), schema=schema, status=status,
                      recovered_files=recovered, migrated_from=migrated_from,
                      _lock_fd=getattr(lock, "fd", None), _lock=lock)


def slice_fields(report: BootReport) -> dict:
    """The session slice's `vault` object (spec §13)."""
    from . import git as _git
    try:
        at = _git._run(report.vault.path, "log", "-1", "--format=%aI").strip()
    except Exception:
        at = ""
    return {"head": report.head, "schema": report.schema,
            "status": report.status, "last_commit_at": at}


def attention_items(report: BootReport) -> list[dict]:
    """Startup repairs the user should see once (§13): a recovery commit
    and any migration each raise one attention item. Shapes match the
    attention queue's report items."""
    out: list[dict] = []
    if report.status == "recovered":
        n = len(report.recovered_files)
        out.append({"kind": "report", "source": "vault",
                    "text": f"Ginu repaired the vault at startup — "
                            f"{n} file{'s' if n != 1 else ''} recovered",
                    "detail": ", ".join(report.recovered_files[:10])})
    if report.migrated_from is not None:
        out.append({"kind": "report", "source": "vault",
                    "text": f"the vault migrated from schema "
                            f"{report.migrated_from} to {report.schema}"})
    return out
