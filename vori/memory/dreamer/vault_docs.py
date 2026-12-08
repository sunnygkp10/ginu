"""Turns the vault's own products/, projects/, profile/ prose into
extraction input (memory design's brief for `mem/9`).

These are two different shapes of document, and they get two different
treatments:

- **Thin** — `product.md`, `project.md`, `profile.md`. Short, single-
  paragraph, no internal headings in the real vault. One file is already
  one fact, so this module turns each straight into a `Note` candidate,
  no model call, feeding `propose()` (via `jobs.extraction`) exactly like
  a user- or dreamer-authored candidate would.
- **Thick** — `research.md`, `requirements.md`, `design.md`, `tasks.md`
  and anything else under a product/project that isn't one of the thin
  three. These are headed working documents (thousands of words, several
  `##` sections) — precisely the shape the note-format rule says is
  "probably several notes". Splitting that by hand is the extractor's
  job, not this module's, so `thick_records` only trims and labels; the
  content joins `PassScope.log_records` under a new "docs" kind and rides
  through the SAME capped model call as sessions/agents/awareness
  (`vori/memory/model.py`'s `_KIND_SHARES`/`_MAX_PROMPT_CHARS`) rather
  than getting its own uncapped path.

`memory/products/<slug>` and `memory/projects/<slug>` (learned facts
*about* a thing) and top-level `products/<slug>`/`projects/<slug>` (the
thing's own record) are deliberately different trees — see memory spec
§2. The scope this module mints, `f"{top}/{slug}"`, is a *memory* scope;
`Note.path` resolves it into the first tree, never the second.
"""
from __future__ import annotations

import re

from ...storage.schema import parse_frontmatter
from ...storage.vault import Vault
from ..notes import Note, new_note

#: files short and prose-only enough to become one candidate directly,
#: with no model call
_THIN_NAMES = ("project.md", "product.md", "profile.md")

#: a thin file's body over this length probably isn't "one fact" any
#: more (note format §1: "if a body wants headings, it is probably
#: several notes") — skip rather than write an oversized note. The
#: dreamer errs toward doing nothing over doing something wrong.
_THIN_MAX_CHARS = 1500

#: a thick doc contributes at most this many leading characters (per
#: changed file) to the extractor's "docs" bucket — the opening section
#: is consistently where these documents state what/why, and capping per
#: file keeps one huge design doc from starving every other file sharing
#: the kind's slice of the extractor's budget
_THICK_HEAD_CHARS = 4000

_SENTENCE_RE = re.compile(r".{1,100}?[.!?](?=\s|$)")


def _first_sentence(text: str, limit: int = 100) -> str:
    text = text.strip()
    m = _SENTENCE_RE.match(text)
    return (m.group(0) if m else text[:limit]).strip()


def _slug_scope(path: str) -> tuple[str, str] | None:
    """`products/<slug>/...` or `projects/<slug>/...` -> (top, slug)."""
    parts = path.split("/")
    if len(parts) < 2 or parts[0] not in ("products", "projects"):
        return None
    return parts[0], parts[1]


def _thin_note(vault: Vault, path: str) -> Note | None:
    name = path.rsplit("/", 1)[-1]
    try:
        content = vault.read(path)
    except OSError:
        return None
    meta, body = parse_frontmatter(content)

    if name == "profile.md":
        # drop the H1 first — stripping trailing whitespace before this
        # regex would eat the newline it anchors on, leaving "# profile"
        # unmatched and un-empty
        body = re.sub(r"^#[^\n]*\n*", "", body).strip()
        if not body:
            return None
        scope, kind = "about-me", "fact"
        title = _first_sentence(body) or "Profile"
    else:
        loc = _slug_scope(path)
        if loc is None:
            return None
        top, slug = loc
        scope, kind = f"{top}/{slug}", "fact"
        label = str(meta.get("name") or slug)
        if name == "product.md":
            body = str(meta.get("description") or "").strip()
            title = f"{label}: {_first_sentence(body)}" if body else ""
        else:  # project.md
            body = body.strip()
            title = f"{label}: {_first_sentence(body)}" if body else ""

    if not body or not title or len(body) > _THIN_MAX_CHARS:
        return None
    try:
        return new_note(scope=scope, kind=kind, title=title, body=body,
                        actor="dreamer", ref=path)
    except Exception:
        return None


def thin_candidates(vault: Vault, changes: list[tuple[str, str]]):
    """`project.md` / `product.md` / `profile.md` -> one `Note` each."""
    for status, path in changes:
        if status == "D" or not path.endswith(_THIN_NAMES):
            continue
        note = _thin_note(vault, path)
        if note is not None:
            yield note


def thick_records(vault: Vault, changes: list[tuple[str, str]]) -> list[str]:
    """research/requirements/design/tasks (and anything else under a
    product/project that isn't a thin file) -> lines for the extractor's
    "docs" bucket. A header line names the file and its memory scope so
    the model has somewhere concrete to point candidates at."""
    out: list[str] = []
    for status, path in changes:
        if status == "D" or path.endswith(_THIN_NAMES) or not path.endswith(".md"):
            continue
        loc = _slug_scope(path)
        if loc is None:
            continue
        try:
            content = vault.read(path)
        except OSError:
            continue
        _, body = parse_frontmatter(content)
        excerpt = body.strip()[:_THICK_HEAD_CHARS]
        if not excerpt:
            continue
        top, slug = loc
        out.append(f"### {path} (scope {top}/{slug})")
        out.extend(ln for ln in excerpt.splitlines() if ln.strip())
    return out
