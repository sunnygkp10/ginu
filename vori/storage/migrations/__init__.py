"""Schema migrations (storage spec §8).

`NNNN_<name>.py` files in this package each expose `up(vault_path)`.
They are applied in order inside the caller's startup window, one commit
per migration with `.vori-schema` bumped **in the same commit**, so any
migration is revertible on its own. First failure stops the run, rolls
back that migration's working-tree changes, and leaves the vault at the
last successfully migrated version.

Development policy (§8): write a migration for every shape change; squash
to schema 1 and delete them at first release. Migrations are the one
exception to writing through `VaultWriter` — they touch files directly,
then the runner commits.
"""
from __future__ import annotations

import importlib
import pkgutil
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import git
from ..schema import CURRENT_SCHEMA
from ..vault import Vault, commit_message


class MigrationError(RuntimeError):
    """A migration failed; the vault is at the last good schema."""


@dataclass
class Migration:
    version: int
    name: str
    up: Callable[[Path], None]


def discover() -> list[Migration]:
    """`NNNN_<name>` modules of this package, sorted by version.

    Found through the import system, not a filename glob: a signed build
    ships sourceless `.pyc` (or a compiled `.so`), and only the module
    finder knows every suffix a module can wear.
    """
    out: list[Migration] = []
    for info in pkgutil.iter_modules(__path__):
        m = re.fullmatch(r"(\d{4})_.+", info.name)
        if not m:
            continue
        mod = importlib.import_module(f".{info.name}", package=__package__)
        out.append(Migration(version=int(m.group(1)), name=info.name, up=mod.up))
    return sorted(out, key=lambda x: x.version)


def apply_pending(vault: Vault, *, from_schema: int,
                  available: list[Migration] | None = None,
                  target: int | None = None) -> list[int]:
    """Bring the vault from `from_schema` to `target` (CURRENT_SCHEMA by
    default), one commit per step. Returns the versions applied.

    `available` is a test seam; production discovers from the package.
    """
    goal = CURRENT_SCHEMA if target is None else target
    by_version = {m.version: m for m in (discover() if available is None else available)}
    applied: list[int] = []
    for version in range(from_schema + 1, goal + 1):
        mig = by_version.get(version)
        if mig is None:
            raise MigrationError(
                f"vault schema {from_schema + len(applied)} needs migration "
                f"{version:04d} and this build does not have it")
        try:
            mig.up(vault.path)
            (vault.path / ".vori-schema").write_text(f"{version}\n", encoding="utf-8")
            git.add(vault.path)
            git.commit(vault.path, commit_message(
                f"migration: apply {mig.name}",
                actor="migration", source=mig.name,
                reason=f"schema-{version}"))
        except Exception as e:
            # roll back this migration's tree changes; schema stays N-1
            git.checkout_paths(vault.path, ["."])
            git.clean_paths(vault.path, ["."])
            raise MigrationError(
                f"migration {version:04d} ({mig.name}) failed: {e}; vault "
                f"left at schema {version - 1}") from e
        applied.append(version)
    return applied
