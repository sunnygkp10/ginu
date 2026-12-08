"""Extension item migrations (Extensions design §2.2.5–§2.2.7).

`NNNN_<name>.py` files in this package each expose two pure functions:

    def item(kind: str, env: dict, body: str) -> tuple[dict, str]: ...
    def pack(doc: dict) -> dict: ...

One set of steps per schema version, not one per kind — a step that does
not touch a kind returns it unchanged. Steps chain one hop at a time
(`for version in range(declared + 1, goal + 1)`), the same walk the vault
runner in `vori/storage/migrations/__init__.py` does, so the person
writing hop 3 reasons about the shape at 2 and nothing older. The runner
owns the number: it stamps `schema_version` after each hop, so a step
never has to.

A missing hop is refused loudly and never skipped — skipping toward the
goal is guessing at a format, the one thing the read rule forbids.

This runner is in-memory and has two callers that must never drift: the
install path (migrate first, then install) and `envelope.read()` (bring an
older on-disk item forward for this read, write nothing). The on-disk
migration proper is a vault migration that walks `extensions/**` and calls
the same `item()` functions, so it is one commit, revertible, under git.

The modified-preserving rule (§2.2.7): a migration changes how a file is
written, never what it says, so it never asks. It reads `modified`
*before* it rewrites, and then either re-bases `source.origin_hash` to the
migrated bytes (item was unmodified — it stays unmodified) or leaves
`origin_hash` alone (item was modified — it stays modified, and
`source.origin_schema` records which format the baseline hash refers to).
That one branch is the whole of the interaction between migration and the
modified rule, and it is what keeps a format upgrade from flipping every
installed item to "modified".
"""
from __future__ import annotations

import copy
import importlib.util
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .. import envelope
from ..envelope import EXT_SCHEMA, EnvelopeRefused

#: Where `NNNN_<name>.py` steps are discovered. A test seam: point it at a
#: temp directory holding a fixture step to prove the chain.
MIGRATIONS_DIR: Path = Path(__file__).parent

_STEP_FILE = re.compile(r"^(\d{4})_(.+)\.py$")


class MissingMigrationHop(EnvelopeRefused):
    """The chain needs a step this build does not ship. An `EnvelopeRefused`
    because the outcome is the same as a newer item: unreadable, named,
    nothing written."""


class MigrationFailed(RuntimeError):
    """A step raised. The input was not touched — `item()` returns a
    complete migrated pair or nothing (§2.2.6 rule 3)."""


@dataclass(frozen=True)
class Step:
    version: int
    name: str
    item: Callable[[str, dict, str], tuple[dict, str]]
    pack: Callable[[dict], dict]


def _load_step(path: Path) -> Step:
    m = _STEP_FILE.match(path.name)
    assert m, path
    spec = importlib.util.spec_from_file_location(f"vori_ext_migration_{path.stem}", path)
    assert spec and spec.loader, path
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for fn in ("item", "pack"):
        if not callable(getattr(mod, fn, None)):
            raise MigrationFailed(
                f"migration {path.stem} does not define `{fn}()`; every step "
                f"exposes both `item()` and `pack()`")
    return Step(version=int(m.group(1)), name=path.stem, item=mod.item, pack=mod.pack)


def discover(directory: Path | None = None) -> list[Step]:
    """`NNNN_<name>.py` files in `directory` (default `MIGRATIONS_DIR`),
    sorted by version. Two files claiming one version is a build error."""
    where = MIGRATIONS_DIR if directory is None else directory
    steps: list[Step] = []
    for f in sorted(where.glob("[0-9][0-9][0-9][0-9]_*.py")):
        if _STEP_FILE.match(f.name):
            steps.append(_load_step(f))
    seen: dict[int, str] = {}
    for s in steps:
        if s.version in seen:
            raise MigrationFailed(
                f"two migrations claim version {s.version:04d}: "
                f"{seen[s.version]} and {s.name}")
        seen[s.version] = s.name
    return sorted(steps, key=lambda s: s.version)


def _by_version(available: list[Step] | None) -> dict[int, Step]:
    return {s.version: s for s in (discover() if available is None else available)}


def _hops(what: str, declared: int, goal: int,
          steps: dict[int, Step]) -> list[Step]:
    """The steps a walk from `declared` to `goal` needs, in order. Refuses
    a newer input and a gap before anything runs, so nothing half-happens."""
    if declared > goal:
        raise EnvelopeRefused(envelope.refusal_for_newer(what, declared, goal))
    hops: list[Step] = []
    for version in range(declared + 1, goal + 1):
        step = steps.get(version)
        if step is None:
            raise MissingMigrationHop(
                f"{what} is written in format {declared} and needs migration "
                f"{version:04d} to reach format {goal}, and this build does not "
                f"have it. Nothing was changed.")
        hops.append(step)
    return hops


def migrate_item(kind: str, env: dict[str, Any], body: str, *,
                 to_schema: int = EXT_SCHEMA,
                 available: list[Step] | None = None) -> tuple[dict[str, Any], str]:
    """Bring one item from its declared `schema_version` to `to_schema`,
    one hop at a time. Returns a new `(envelope, body)`; the input is not
    mutated. Equal → returned as a copy, unchanged. Newer → refused.

    `available` is a test seam; production discovers from `MIGRATIONS_DIR`.
    """
    declared = envelope.declared_schema(env)
    what = f"{kind or 'item'}:{env.get('slug', '?')}"
    hops = _hops(what, declared, to_schema, _by_version(available))

    cur_env, cur_body = copy.deepcopy(env), body
    if not hops:
        return cur_env, cur_body

    # §2.2.7 — read `modified` before anything is rewritten, at the
    # item's own declared schema, where origin_hash was recorded.
    was_modified = envelope.is_modified(cur_env, cur_body)

    for step in hops:
        try:
            nxt_env, nxt_body = step.item(kind, copy.deepcopy(cur_env), cur_body)
        except Exception as e:
            raise MigrationFailed(
                f"migration {step.name} failed on {what}: {e}; "
                f"the item was left at format {cur_env.get('schema_version', declared)}") from e
        if not isinstance(nxt_env, dict) or not isinstance(nxt_body, str):
            raise MigrationFailed(
                f"migration {step.name} returned {type(nxt_env).__name__}, "
                f"{type(nxt_body).__name__} for {what}; a step returns (dict, str)")
        nxt_env["schema_version"] = step.version
        cur_env, cur_body = nxt_env, nxt_body

    src = cur_env.get("source")
    if isinstance(src, dict) and was_modified is not None:
        if was_modified:
            # the baseline hash now refers to older bytes; say which format
            src.setdefault("origin_schema", declared)
        else:
            src["origin_hash"] = envelope.hash_pair(cur_env, cur_body)
            src["origin_schema"] = to_schema
    return cur_env, cur_body


def migrate_pack(doc: dict[str, Any], *, to_schema: int = EXT_SCHEMA,
                 available: list[Step] | None = None) -> dict[str, Any]:
    """Bring a bundle document's own envelope forward through `pack()`
    hops. Returns a new dict; the input is not mutated.

    Items inside the bundle each carry their own `schema_version` and are
    migrated one by one through `migrate_item` by the install path, so a
    bundle whose items are at mixed formats still reads correctly and a
    single unmigratable item never fails the pack (§2.2.6 rule 2).
    """
    declared = envelope.declared_schema(doc)
    what = f"pack {doc.get('name') or doc.get('slug') or '?'}"
    hops = _hops(what, declared, to_schema, _by_version(available))
    cur = copy.deepcopy(doc)
    for step in hops:
        try:
            nxt = step.pack(copy.deepcopy(cur))
        except Exception as e:
            raise MigrationFailed(
                f"migration {step.name} failed on {what}: {e}; the pack was "
                f"left at format {cur.get('schema_version', declared)}") from e
        if not isinstance(nxt, dict):
            raise MigrationFailed(
                f"migration {step.name} returned {type(nxt).__name__} for "
                f"{what}; `pack()` returns a dict")
        nxt["schema_version"] = step.version
        cur = nxt
    return cur
