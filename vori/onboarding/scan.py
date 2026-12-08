"""The context scanner — what the other CLIs already know about you
(onboarding design §9.1, §9.2).

The scan is **a table, never a walk**. `SOURCES` names every file shape
vori will look at; nothing else on disk is opened, not to check it, not
to classify it, not to decide whether to skip it. That is the whole
design: a scanner that walked `~/.claude` and skipped what it did not
like would still have read your credentials to find out they were
credentials.

`NEVER` is therefore documentation of what the table deliberately leaves
out — session transcripts (ON-24), `.credentials.json`, `auth.json`,
`settings.json` and the rest (ON-23) — and the thing
`scripts/test_context_scan.py` asserts against with an `open` spy over a
fixture home that contains every one of those names.

Read-only by construction: this module imports nothing that writes, and
every read goes through the builtin `open` so a spy can see all of it.
`Path.read_text` is deliberately not used — it reaches `io.open`
directly, which a `builtins.open` spy does not see, and a test that
cannot observe a read is not a test.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import engine_memory
from ..memory import notes
from ..storage import schema, secrets

#: An item bigger than this is not a memory note, whatever it says
#: (§9.2). 256 KB is far above any hand-written instruction file and far
#: below anything that would poison an index.
MAX_BYTES = 256 * 1024


@dataclass(frozen=True)
class Source:
    """One shape of file, in one place, belonging to one CLI.

    `glob` is relative to the CLI's own home for `scope == "user"`, and to
    a folder the user explicitly chose for `scope == "project"`. There is
    no implied "current project" (ON-18 as the working copy resolves it):
    a project's files are scanned because someone pointed at the folder.
    """
    cli: str
    scope: str            # "user" | "project"
    kind: str             # "instructions" | "rules" | "memory"
    glob: str


#: Derived from the per-engine declarations (`vori/engine_memory.py`), which
#: every registered engine must carry — so a new CLI's files reach this
#: screen by being declared once, not by being remembered here too (ON-19).
SOURCES: tuple[Source, ...] = tuple(
    Source(cli, s.scope, s.kind, s.glob)
    for cli, s in engine_memory.scan_rows())

#: Names the table does not produce and the test proves are never opened.
#: This tuple is not consulted at scan time — it cannot be, because
#: consulting it would mean having found the file first. It is the
#: contract, written down where the contract is easy to check.
NEVER: tuple[str, ...] = (
    "~/.claude.json", ".credentials.json", "auth.json", "config.toml",
    "settings.json", "settings.local.json", "history.jsonl", "*.sqlite",
    "sessions/", "*.jsonl",
)


@dataclass
class Item:
    """One candidate file, as the screen shows it (§9.2)."""
    id: str
    cli: str
    scope: str
    kind: str
    path: str
    rel: str              # the path relative to the home or folder it came from
    title: str
    bytes: int
    sha256: str
    project_hint: str = ""
    frontmatter: dict = field(default_factory=dict)
    status: str = "new"            # new | imported | changed | blocked
    blocked_reason: str = ""
    destination: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id, "cli": self.cli, "scope": self.scope,
            "kind": self.kind, "path": self.path, "rel": self.rel,
            "title": self.title,
            "bytes": self.bytes, "sha256": self.sha256,
            "project_hint": self.project_hint,
            "status": self.status, "blocked_reason": self.blocked_reason,
            "destination": self.destination,
        }


# ── identity ─────────────────────────────────────────────────────────────

def item_id(cli: str, scope: str, path: str) -> str:
    """Stable across runs: the same file is the same id next time, so a
    selection made on one screen still means something on the next."""
    h = hashlib.sha256(f"{cli}\0{scope}\0{path}".encode()).hexdigest()
    return h[:32]


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# ── the walk that isn't one ──────────────────────────────────────────────

def _expand(base: str, glob: str) -> list[str]:
    """The absolute paths one `SOURCES` row produces under one base.

    `Path.glob` matches names; it opens nothing. A base that does not
    exist yields nothing rather than raising — a missing `~/.kiro` is the
    normal case, not an error.
    """
    root = Path(base)
    if not root.is_dir():
        return []
    try:
        if any(ch in glob for ch in "*?["):
            found = [p for p in root.glob(glob) if p.is_file()]
        else:
            p = root / glob
            found = [p] if p.is_file() else []
    except OSError:
        return []
    return sorted(str(p.resolve()) for p in found)


def _read(path: str) -> str | None:
    """The file's text, or None when it cannot be read as text."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


_HEADING = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)


def _title(path: str, body: str, meta: dict) -> str:
    name = str(meta.get("name") or "").strip()
    if name:
        return name
    m = _HEADING.search(body)
    if m:
        return m.group(1).strip()
    return os.path.basename(path)


def _blocked(path: str, raw: str, size: int) -> str:
    """Why this item cannot be imported, or "" when it can."""
    if size > MAX_BYTES:
        return f"too large for a memory note ({size // 1024} KB)"
    label = secrets.match_label(raw)
    if label:
        return f"looks like it contains a {label}"
    return ""


# ── Claude's encoded project directories ─────────────────────────────────

def decode_project_dir(encoded: str, *, budget: int = 400) -> str:
    """`-Users-alex-code-ginu` → `/Users/alex/code/ginu`.

    Claude Code encodes a project's absolute path by replacing every
    separator with a hyphen, which is not reversible on its own: the
    hyphen in `ginu` looks exactly like the one in `code/voice`. So
    the decode is resolved **against the filesystem** — walk from the
    root taking one or more hyphen-separated tokens at a time, keeping
    only branches that exist — and gives up rather than guessing when no
    branch resolves.

    Returns "" when nothing on this machine matches. An undecodable
    folder is not a failure: its items still import, under the encoded
    name, which is visible on screen before anyone presses the button.
    """
    tokens = [t for t in encoded.split("-") if t]
    if not tokens:
        return ""
    spent = 0

    def walk(prefix: str, i: int) -> str:
        nonlocal spent
        if i == len(tokens):
            return prefix
        # Longest first: `ginu` beats `voice` when both exist.
        for take in range(len(tokens) - i, 0, -1):
            if spent >= budget:
                return ""
            spent += 1
            nxt = os.path.join(prefix, "-".join(tokens[i:i + take]))
            if not os.path.isdir(nxt):
                continue
            got = walk(nxt, i + take)
            if got:
                return got
        return ""

    return walk("/", 0)


# ── where an item would land (§9.3) ──────────────────────────────────────

SlugFor = Callable[[str], str]


def _default_slug_for(root: str) -> str:
    return notes.slugify(os.path.basename(root.rstrip("/"))) or "project"


@dataclass(frozen=True)
class Placement:
    """The vault seat an item takes: scope, note kind, title, tags."""
    scope: str
    kind: str
    title: str
    tags: tuple[str, ...]

    @property
    def path(self) -> str:
        return f"memory/{self.scope}/{notes.slugify(self.title)}.md"


#: Claude's auto-memory `type:` → (scope template, note kind, extra tags).
#: The table of §9.3, one row per memory type. `{slug}` is filled from the
#: item's project hint.
_MEMORY_TYPES = {
    "user": ("about-me", "fact", ()),
    "feedback": ("conventions", "convention", ("feedback", "project:{slug}")),
    "project": ("projects/{slug}", "fact", ("project",)),
    "reference": ("projects/{slug}", "fact", ("reference",)),
}


def placement(item: Item, *, slug_for: SlugFor | None = None) -> Placement:
    """Where this item lands, inside the existing vault schema (§9.3).

    No new scope, no new top-level directory, no ledger: an imported file
    is a memory note like any other, and the only thing that marks it as
    imported is its `source` (§9.3.2). `slug_for` is the seam project
    slug resolution plugs into (§9.3.1) — the importer passes one backed
    by the Work projects, and the default is the folder's own name.
    """
    slug_of = slug_for or _default_slug_for
    if item.kind == "memory" and item.cli == "claude":
        root = item.project_hint or item.path
        slug = slug_of(root) if item.project_hint else "imported"
        # An unrecognised type is treated as project knowledge: it is the
        # narrowest scope that is always legal, and a wrong guess there
        # costs one re-scope rather than a fact about the user.
        scope_t, kind, extra = _MEMORY_TYPES.get(
            str(item.frontmatter.get("type") or "").strip(),
            _MEMORY_TYPES["project"])
        tags = ["imported", item.cli] + [t.format(slug=slug) for t in extra]
        return Placement(scope_t.format(slug=slug), kind, item.title,
                         tuple(tags))

    # The path relative to where it was found, not the basename: a
    # project holding both CLAUDE.md and .claude/CLAUDE.md would otherwise
    # give two different files the same title, and therefore the same
    # destination.
    title = f"{item.cli} instructions: {item.rel or os.path.basename(item.path)}"
    tags = ["imported", item.cli, "instructions"]
    if item.scope == "project":
        slug = slug_of(item.project_hint or os.path.dirname(item.path))
        tags.append("project")
        return Placement(f"projects/{slug}", "convention", title, tuple(tags))
    return Placement("conventions", "convention", title, tuple(tags))


def unique_title(title: str, scope: str, taken: set[str]) -> str:
    """A title whose slug is free in this scope — "…", "… (2)", "… (3)".

    The *title* is disambiguated rather than the path, because a note's
    path is derived from its title (`notes.Note.path`). A suffixed path
    under an unsuffixed title would make the two disagree the moment
    anything re-derived one from the other. Both the screen and the
    importer call this, so the destination shown is the destination
    written.
    """
    n, candidate = 1, title
    while f"memory/{scope}/{notes.slugify(candidate)}.md" in taken:
        n += 1
        candidate = f"{title} ({n})"
    return candidate


# ── the scan ─────────────────────────────────────────────────────────────

def scan(homes: dict[str, str], roots: list[str], *,
         known: dict[str, str] | None = None,
         slug_for: SlugFor | None = None) -> list[Item]:
    """Every candidate the table produces, with its status resolved.

    `homes` maps a CLI id to its user-level directory
    (`cli_discovery.Cli.home()`); `roots` are the folders the user chose.
    `known` maps an already-imported absolute source path to the hash of
    the content that was imported, which is what tells `imported` from
    `changed` (ON-22).
    """
    known = known or {}
    out: list[Item] = []
    seen: set[str] = set()

    for source in SOURCES:
        if source.scope == "user":
            base = homes.get(source.cli) or ""
            bases = [base] if base else []
        else:
            bases = list(roots)
        for base in bases:
            for path in _expand(base, source.glob):
                if path in seen:
                    continue
                seen.add(path)
                item = _item(source, base, path, known, slug_for)
                if item is not None:
                    out.append(item)

    return _resolve_destinations(_drop_index_only_memory(out), slug_for)


def _resolve_destinations(items: list[Item],
                          slug_for: SlugFor | None) -> list[Item]:
    """Give every item a destination no other item in this scan claims.

    Two of a CLI's auto-memory topics can carry the same `name` in two
    different projects and land in the same scope. Showing one
    destination twice would be a screen that cannot be believed, so the
    second one is resolved here, the same way the importer resolves it
    against what is already in the vault.
    """
    taken: set[str] = set()
    for item in items:
        place = placement(item, slug_for=slug_for)
        title = unique_title(place.title, place.scope, taken)
        item.destination = f"memory/{place.scope}/{notes.slugify(title)}.md"
        if item.status != "blocked":
            taken.add(item.destination)
    return items


def _item(source: Source, base: str, path: str,
          known: dict[str, str], slug_for: SlugFor | None) -> Item | None:
    raw = _read(path)
    item = Item(
        id=item_id(source.cli, source.scope, path),
        cli=source.cli, scope=source.scope, kind=source.kind, path=path,
        rel=_relative(path, base), title=os.path.basename(path),
        bytes=0, sha256="",
    )
    if source.kind == "memory":
        item.project_hint = _memory_project_hint(path)
    elif source.scope == "project":
        item.project_hint = base

    if raw is None:
        item.status = "blocked"
        item.blocked_reason = "unreadable"
        return item

    item.bytes = len(raw.encode())
    item.sha256 = content_sha256(raw)
    meta, body = schema.parse_frontmatter(raw)
    if source.kind == "memory" and isinstance(meta, dict):
        item.frontmatter = memory_frontmatter(meta)
    item.title = _title(path, body if source.kind == "memory" else raw,
                        item.frontmatter)
    item.destination = placement(item, slug_for=slug_for).path

    reason = _blocked(path, raw, item.bytes)
    if reason:
        item.status = "blocked"
        item.blocked_reason = reason
        return item

    was = known.get(path)
    if was is not None:
        item.status = "imported" if was == item.sha256 else "changed"
    return item


def memory_frontmatter(meta: dict) -> dict:
    """`type`, `name`, `description` from an auto-memory file's
    frontmatter. Claude Code writes `type` either at the top level or, in
    its newer shape, under `metadata:` — both seat the note the same way."""
    out = {k: meta[k] for k in ("type", "name", "description") if k in meta}
    nested = meta.get("metadata")
    if "type" not in out and isinstance(nested, dict) and "type" in nested:
        out["type"] = nested["type"]
    return out


def _relative(path: str, base: str) -> str:
    """Where the file sits inside the home or folder it came from."""
    try:
        return os.path.relpath(path, os.path.realpath(base))
    except ValueError:
        return os.path.basename(path)


def _memory_project_hint(path: str) -> str:
    """`.../projects/<encoded>/memory/<file>.md` → the decoded project
    directory, or "" when it does not decode on this machine."""
    parts = Path(path).parts
    try:
        i = len(parts) - 1 - list(reversed(parts)).index("projects")
    except ValueError:
        return ""
    if i + 1 >= len(parts):
        return ""
    return decode_project_dir(parts[i + 1])


def _drop_index_only_memory(items: list[Item]) -> list[Item]:
    """`MEMORY.md` is an index of the folder it sits in, and an index
    alone is not a note (§9.1). It names its group; it is imported only
    when the folder holds nothing else."""
    by_folder: dict[str, list[Item]] = {}
    for it in items:
        if it.kind == "memory":
            by_folder.setdefault(os.path.dirname(it.path), []).append(it)
    drop = set()
    for folder, group in by_folder.items():
        index = [i for i in group if os.path.basename(i.path).lower() == "memory.md"]
        if index and len(group) > len(index):
            drop.update(id(i) for i in index)
    return [i for i in items if id(i) not in drop]


# ── grouping for the screen ──────────────────────────────────────────────

def groups(items: list[Item]) -> list[dict]:
    """By CLI, then scope, with counts (ON-18).

    Claude's auto-memory folders get one group each, named for the
    project they belong to, because "47 files from claude" is not a thing
    anyone can decide about.
    """
    order: list[tuple] = []
    buckets: dict[tuple, list[Item]] = {}
    for it in items:
        key = (it.cli, it.scope, _discriminator(it))
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(it)

    out = []
    for key in order:
        cli, scope, disc = key
        rows = buckets[key]
        out.append({
            "key": f"{cli}:{scope}:{disc}",
            "cli": cli, "scope": scope,
            "label": _group_label(cli, scope, disc, rows),
            "count": len(rows),
            "items": [i.as_dict() for i in rows],
        })
    return out


def _discriminator(item: Item) -> str:
    """What splits one group of a CLI's files from another.

    Memory folders split by folder, not by decoded project: two folders
    that both fail to decode are still two different projects, and
    merging them — or merging either with the CLI's own instruction
    files — would put a checkbox next to a count that means nothing.
    """
    if item.kind != "memory":
        return ""
    return os.path.basename(os.path.dirname(os.path.dirname(item.path)))


def _group_label(cli: str, scope: str, disc: str, rows: list[Item]) -> str:
    if rows[0].kind == "memory":
        hint = rows[0].project_hint
        where = os.path.basename(hint.rstrip("/")) if hint else disc
        return f"auto-memory for {where} — {len(rows)} topics"
    if scope == "project":
        roots = sorted({os.path.basename(str(i.project_hint).rstrip("/"))
                        for i in rows if i.project_hint})
        where = ", ".join(roots) if roots else "chosen folders"
        return f"{cli} — {where}"
    return f"{cli} — your own files"


def never_matches(path: str) -> bool:
    """True when a path is one of the shapes the table promises never to
    open. Used by the test, not by the scan — see `NEVER`."""
    name = os.path.basename(path)
    for pattern in NEVER:
        p = pattern.lstrip("~/")
        if p.endswith("/"):
            if f"/{p.rstrip('/')}/" in path:
                return True
        elif fnmatch.fnmatch(name, p) or path.endswith("/" + p):
            return True
    return False
