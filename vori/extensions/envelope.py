"""The extension item envelope (Extensions design §2.1, §2.2).

Every item in every area — agent, skill, trigger, integration, workflow,
surface, vocabulary entry — carries one set of common keys: top-level YAML
in a `.yaml` file, or frontmatter in a `.md` file. The area chooses its
body and its own extra keys; no area chooses its envelope. This module
knows nothing about the areas: it takes `kind` as data and never assumes
how many kinds exist (§2.2.9 — Work adopts it by registering two more).

`EXT_SCHEMA` is **which format the file is written in**. It is its own
integer, deliberately not `vori/storage/schema.py`'s `CURRENT_SCHEMA`:
that number covers products, projects, memory and profile too, and an
item lifted into a bundle needs a number that travels with it (§2.2.1).
It bumps only on a change an old reader would misread, never on an
additive field.

The read rule (§2.2.3) runs in `read()` before anything validates the
bytes, because every extension model is `extra="allow"` and a genuinely
incompatible file would otherwise load cleanly and mean the wrong thing:
older than `EXT_SCHEMA` → brought forward in memory by the migration
runner; equal → loaded; newer → `EnvelopeRefused`, never guessed at.

`modified` is derived, never stored: `body_hash(file) != source.origin_hash`,
or `None` when there is no origin to compare against. `None` is not
`False` — "never edited" and "nothing to compare against" are different
facts and must never render the same way (SR-5, SR-8, SR-9). `body_hash`
drops `source`, `created` and `updated` before hashing so that recording
provenance never itself reads as an edit.
"""
from __future__ import annotations

import copy
import hashlib
import re
from collections.abc import Collection
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from ..storage.schema import parse_frontmatter, render_frontmatter, utcnow

#: The extension item format this build reads and writes (§2.2.1).
#: Bump only on a change an old reader would misread.
EXT_SCHEMA = 1

#: The kinds the design names (§2.1). `validate_common` takes the set as a
#: parameter so Work can register `product`/`project` without editing here.
KINDS: frozenset[str] = frozenset({
    "agent", "skill", "trigger", "integration", "workflow", "surface", "vocab",
    "pack",
})

#: `lane`: a workflow an agent proposed and the user accepted (workflow
#: redesign plan §5.3); the block carries the task label, when it was
#: proposed and the hash that was reviewed. Never settable by a proposal.
SOURCE_KINDS: frozenset[str] = frozenset({"repo", "file", "paste", "voice", "vori", "lane"})
#: Source kinds that arrive from somewhere addressable; the rest have no url.
_URL_SOURCE_KINDS: frozenset[str] = frozenset({"repo", "file"})

AUTO_UPDATE_VALUES: frozenset[str] = frozenset({"inherit", "on", "off"})

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")
SLUG_MAX = 60
NAME_MAX = 80
USE_WHEN_MAX = 200
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

#: The common keys, in the order they are written. Anything else on the
#: envelope is an area's own field and is carried through untouched.
COMMON_FIELDS: tuple[str, ...] = (
    "schema_version", "kind", "slug", "name", "version", "use_when",
    "enabled", "system", "products", "source", "auto_update",
    "created", "updated",
)

#: Provenance is not content: these never take part in `body_hash`.
_HASH_EXCLUDED: frozenset[str] = frozenset({"source", "created", "updated"})

_MD_SUFFIXES = (".md", ".markdown")
_YAML_SUFFIXES = (".yaml", ".yml")


class EnvelopeRefused(RuntimeError):
    """The file cannot be read as an extension item; the message is
    user-facing, names both versions, and says what to do — the voice
    `BootstrapRefused` uses (`vori/storage/bootstrap.py:116-119`)."""


class EnvelopeInvalid(ValueError):
    """`write()` was handed an envelope that fails the common checks.
    `problems` carries the same list `validate_common` would return."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


# ── stamps ───────────────────────────────────────────────────────────────

def _stamp(v: Any) -> Any:
    """yaml parses an unquoted ISO stamp into a datetime; the contract is
    the UTC Z string `utcnow()` mints, so coerce rather than reject."""
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return v


def _coerce_stamps(env: dict[str, Any]) -> dict[str, Any]:
    for f in ("created", "updated"):
        if f in env:
            env[f] = _stamp(env[f])
    src = env.get("source")
    if isinstance(src, dict) and "installed_at" in src:
        src["installed_at"] = _stamp(src["installed_at"])
    return env


# ── the two file forms ───────────────────────────────────────────────────

def _format_for(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in _MD_SUFFIXES:
        return "md"
    if suffix in _YAML_SUFFIXES:
        return "yaml"
    raise EnvelopeRefused(
        f"{path} is not an extension item: items are `.md` (frontmatter + "
        f"body) or `.yaml` (top-level keys), not `{path.suffix or 'no suffix'}`.")


def split(text: str, fmt: str | None = None) -> tuple[dict[str, Any], str]:
    """File text → (envelope, body). `fmt` is `"md"` or `"yaml"` when the
    caller knows the file's form; without it a frontmatter fence means
    markdown and anything else is one YAML document with an empty body.
    Stamps are coerced to the Z string.
    """
    if fmt == "md" or (fmt is None and text.startswith("---\n")):
        meta, body = parse_frontmatter(text)
        return _coerce_stamps(dict(meta)), body
    data = yaml.safe_load(text) if text.strip() else {}
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise EnvelopeRefused(
            "This item is not a mapping at the top level, so it has no "
            "envelope to read.")
    return _coerce_stamps(data), ""


def _ordered(env: dict[str, Any]) -> dict[str, Any]:
    """Common keys first in their canonical order, then the area's own
    keys in the order they were given. Unknown keys are never dropped."""
    out: dict[str, Any] = {k: env[k] for k in COMMON_FIELDS if k in env}
    for k, v in env.items():
        if k not in out:
            out[k] = v
    return out


def render(env: dict[str, Any], body: str, fmt: str = "md") -> str:
    """The bytes `write()` puts on disk for this envelope and body."""
    ordered = _ordered(env)
    if fmt == "md":
        return render_frontmatter(ordered, body)
    if body.strip():
        raise EnvelopeInvalid(
            ["body: a `.yaml` item has no body; put area fields on the envelope"])
    return yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True,
                          default_flow_style=False)


# ── hashing and the modified rule ────────────────────────────────────────

def _canonical(env: dict[str, Any], body: str) -> str:
    """One rendering for hashing, regardless of file form or key order:
    provenance keys dropped, keys sorted, body trailing-space-normalised.
    Reordering keys by hand is not an edit; changing a value is."""
    meta = {k: v for k, v in env.items() if k not in _HASH_EXCLUDED}
    fm = yaml.safe_dump(meta, sort_keys=True, allow_unicode=True,
                        default_flow_style=False)
    return f"{fm}\n---\n{body.rstrip()}\n"


def body_hash(text: str) -> str:
    """Hash the file with `source`, `created` and `updated` removed and
    the rest re-rendered canonically. Hashing is always done at the
    file's own declared schema — the bytes as they are (§2.2.5)."""
    env, body = split(text)
    return "sha256:" + hashlib.sha256(_canonical(env, body).encode()).hexdigest()


def hash_pair(env: dict[str, Any], body: str) -> str:
    """`body_hash` for an envelope and body already in memory."""
    return "sha256:" + hashlib.sha256(_canonical(env, body).encode()).hexdigest()


def is_modified(env: dict[str, Any], current_body: str) -> bool | None:
    """`None` when there is nothing to compare against — no `source`, or
    a source that never recorded an `origin_hash`. Otherwise whether the
    item's content differs from what was installed.

    `None` is not `False`. A screen that shows them the same way is wrong.
    """
    src = env.get("source")
    if not isinstance(src, dict):
        return None
    origin = src.get("origin_hash")
    if not isinstance(origin, str) or not origin:
        return None
    return hash_pair(env, current_body) != origin


# ── the read rule and the file surface ───────────────────────────────────

def declared_schema(env: dict[str, Any]) -> int:
    """The format an envelope says it is written in. A file with no number
    predates numbering and can only be format 1; a number that is not an
    integer is refused rather than guessed at."""
    v = env.get("schema_version", 1)
    if isinstance(v, bool) or not isinstance(v, int):
        raise EnvelopeRefused(
            f"This item's schema_version is {v!r}, not a whole number, so "
            f"this build cannot tell which format it is written in.")
    return v


def refusal_for_newer(what: str, declared: int, reads: int = EXT_SCHEMA) -> str:
    return (f"{what} was made by a newer Ginu — it is written in format "
            f"{declared} and this build reads {reads}. Update Ginu and "
            f"open it again.")


def read(path: str | Path) -> tuple[dict[str, Any], str]:
    """Parse an item file and apply the read rule **before** any further
    validation: older → migrated forward in memory (never written back —
    a read is not a decision, §2.2.5); equal → loaded; newer → refused.

    Returns `(envelope, body)`. Keys the envelope does not know are kept.
    """
    p = Path(path)
    fmt = _format_for(p)
    text = p.read_text(encoding="utf-8")
    if fmt == "md" and not text.startswith("---\n"):
        raise EnvelopeRefused(
            f"{p} has no frontmatter, so it has no envelope to read.")
    env, body = split(text, fmt)
    declared = declared_schema(env)
    if declared > EXT_SCHEMA:
        raise EnvelopeRefused(refusal_for_newer(f"{p.name}", declared))
    if declared < EXT_SCHEMA:
        from . import migrations  # lazy: migrations imports this module
        env, body = migrations.migrate_item(str(env.get("kind", "")), env, body)
    return env, body


def write(path: str | Path, env: dict[str, Any], body: str = "") -> str:
    """Write an item at the current format. `updated` is rewritten on
    every save; `created` and `schema_version` are minted when absent.
    Refuses an envelope that fails the common checks — an area validates
    its own fields before calling this. Returns the text written."""
    p = Path(path)
    fmt = _format_for(p)
    out = copy.deepcopy(env)
    out["schema_version"] = EXT_SCHEMA
    now = utcnow()
    out.setdefault("created", now)
    out["updated"] = now
    problems = validate_common(out)
    if problems:
        raise EnvelopeInvalid(problems)
    text = render(out, body, fmt)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return text


# ── slugs ────────────────────────────────────────────────────────────────

def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:SLUG_MAX].rstrip("-")
    return s or "item"


def new_slug(name: str, existing: Collection[str]) -> str:
    """Slugify `name`; on collision with `existing`, suffix `-2`, `-3`, …
    The result always satisfies `SLUG_RE`, including the length cap."""
    base = slugify(name)
    if base not in existing:
        return base
    n = 2
    while True:
        suffix = f"-{n}"
        candidate = base[:SLUG_MAX - len(suffix)].rstrip("-") + suffix
        if candidate not in existing:
            return candidate
        n += 1


# ── validation ───────────────────────────────────────────────────────────

def _is_str(v: Any) -> bool:
    return isinstance(v, str)


def _is_bool(v: Any) -> bool:
    return isinstance(v, bool)


def validate_common(env: dict[str, Any], *, kinds: Collection[str] = KINDS) -> list[str]:
    """The field-level checks for the common envelope. Returns problems as
    `field: what is wrong` strings rather than raising, so an area's own
    validator can append its fields' problems to the same list."""
    problems: list[str] = []

    if "schema_version" not in env:
        problems.append("schema_version: required")
    else:
        v = env["schema_version"]
        if isinstance(v, bool) or not isinstance(v, int):
            problems.append("schema_version: must be a whole number")
        elif v < 1:
            problems.append(f"schema_version: {v} is not a format this build knows")

    kind = env.get("kind")
    if not kind:
        problems.append("kind: required")
    elif not _is_str(kind) or kind not in kinds:
        problems.append(f"kind: {kind!r} is not one of {', '.join(sorted(kinds))}")

    slug = env.get("slug")
    if not slug:
        problems.append("slug: required")
    elif not _is_str(slug) or not SLUG_RE.match(slug):
        problems.append(
            f"slug: {slug!r} must be lowercase letters, digits and hyphens, "
            f"start with a letter or digit, and be at most {SLUG_MAX} characters")

    name = env.get("name")
    if name is None or name == "":
        problems.append("name: required")
    elif not _is_str(name):
        problems.append("name: must be text")
    elif not 1 <= len(name) <= NAME_MAX:
        problems.append(f"name: must be 1–{NAME_MAX} characters, got {len(name)}")

    if "version" in env and not _is_str(env["version"]):
        problems.append("version: must be text (a label, never parsed)")

    use_when = env.get("use_when", "")
    if not _is_str(use_when):
        problems.append("use_when: must be text")
    elif len(use_when) > USE_WHEN_MAX:
        problems.append(f"use_when: at most {USE_WHEN_MAX} characters, got {len(use_when)}")
    elif "\n" in use_when.strip():
        problems.append("use_when: one line")

    for flag in ("enabled", "system"):
        if flag in env and not _is_bool(env[flag]):
            problems.append(f"{flag}: must be true or false")

    products = env.get("products", [])
    if not isinstance(products, list) or not all(_is_str(p) for p in products):
        problems.append("products: must be a list of product slugs")

    problems.extend(_validate_source(env.get("source")))

    auto = env.get("auto_update", "inherit")
    if auto not in AUTO_UPDATE_VALUES:
        problems.append(
            f"auto_update: {auto!r} must be one of {', '.join(sorted(AUTO_UPDATE_VALUES))}")

    for f in ("created", "updated"):
        v = env.get(f)
        if v is None:
            problems.append(f"{f}: required")
        elif not _is_str(v) or not STAMP_RE.match(v):
            problems.append(f"{f}: must be YYYY-MM-DDTHH:MM:SSZ, got {v!r}")

    return problems


def _validate_source(src: Any) -> list[str]:
    if src is None:
        return []
    if not isinstance(src, dict):
        return ["source: must be a map or null"]
    problems: list[str] = []
    kind = src.get("kind")
    if not kind:
        problems.append("source.kind: required inside the block")
    elif kind not in SOURCE_KINDS:
        problems.append(
            f"source.kind: {kind!r} must be one of {', '.join(sorted(SOURCE_KINDS))}")
    url = src.get("url")
    if kind in _URL_SOURCE_KINDS and not url:
        problems.append(f"source.url: required for a {kind} source")
    if url is not None and not _is_str(url):
        problems.append("source.url: must be text")
    for f in ("revision", "pack"):
        if f in src and src[f] is not None and not _is_str(src[f]):
            problems.append(f"source.{f}: must be text")
    if "pack" in src and src["pack"] and not SLUG_RE.match(str(src["pack"])):
        problems.append(f"source.pack: {src['pack']!r} is not a slug")
    oh = src.get("origin_hash")
    if oh is not None and (not _is_str(oh) or not oh.startswith("sha256:")):
        problems.append("source.origin_hash: must be a `sha256:…` body hash")
    ia = src.get("installed_at")
    if ia is not None and (not _is_str(ia) or not STAMP_RE.match(ia)):
        problems.append(f"source.installed_at: must be YYYY-MM-DDTHH:MM:SSZ, got {ia!r}")
    os_ = src.get("origin_schema")
    if os_ is not None and (isinstance(os_, bool) or not isinstance(os_, int)):
        problems.append("source.origin_schema: must be a whole number")
    return problems
