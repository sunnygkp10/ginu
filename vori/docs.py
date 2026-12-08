"""The docs scope: authored pages shipped with the package, reachable over
`docs.list`/`docs.get` (the terminal and agents' tool calls), formerly also
rendered by the web app's About tab (dropped).

Pricing, the business model, the vision, the projects model: these are
authored pages, not facts. They live in `vori/docs_seed/`, shipped with
the package and edited in the repo through a normal PR, version-controlled
beside the code that renders them. There is no runtime copy of them
anywhere — not in the vault, not on first boot, nowhere — so there is
exactly one place to edit a page and no ambiguity about which copy is
live.

Two queries and nothing more: `docs.get {id}` and `docs.list {}`. The id
is a filename stem resolved INSIDE the shipped docs directory only —
normalised and rejected before the filesystem is touched, then verified
after resolution. That containment check does not get to relax just
because the directory ships inside the package rather than the vault:
a scoped query kills path traversal before it exists, same as before.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

from .storage.schema import parse_frontmatter

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")
_DOCS_DIR = Path(__file__).resolve().parent / "docs_seed"


class BadDocId(ValueError):
    pass


def normalize_id(raw: str) -> str:
    """A document id is a bare stem: lowercase letters, digits, `.`, `_`,
    `-`. Anything with a separator, a `..`, a leading `/` or `~`, or a
    dotfile shape is refused here, before any path is built."""
    s = (raw or "").strip().lower()
    if s.endswith((".md", ".yaml", ".yml")):
        s = s.rsplit(".", 1)[0]
    if not s or "/" in s or "\\" in s or ".." in s or s.startswith((".", "~", "/")):
        raise BadDocId(f"not a document id: {raw!r}")
    if not _ID_RE.match(s):
        raise BadDocId(f"not a document id: {raw!r}")
    return s


def _title_of(name: str, content: str) -> str:
    if name.endswith((".yaml", ".yml")):
        try:
            data = yaml.safe_load(content) or {}
            if isinstance(data, dict) and data.get("title"):
                return str(data["title"])
        except yaml.YAMLError:
            pass
        return name.rsplit(".", 1)[0]
    meta, body = parse_frontmatter(content)
    if isinstance(meta, dict) and meta.get("title"):
        return str(meta["title"])
    m = re.search(r"^#\s+(.+?)\s*$", body, re.M)
    if m:
        return m.group(1).strip()
    return name.rsplit(".", 1)[0]


class Docs:
    """Read-only view over the shipped docs directory."""

    root = _DOCS_DIR

    def _resolve(self, doc_id: str) -> tuple[Path, str] | None:
        """The file for an id, verified to lie inside the scope AFTER
        resolution (symlinks included) — not by string inspection alone."""
        stem = normalize_id(doc_id)
        root = self.root
        for ext in (".md", ".yaml", ".yml"):
            candidate = (root / f"{stem}{ext}").resolve()
            try:
                inside = candidate.is_relative_to(root)
            except AttributeError:      # py<3.9
                inside = str(candidate).startswith(str(root) + os.sep)
            if inside and candidate.is_file():
                return candidate, f"{stem}{ext}"
        return None

    def list(self) -> list[dict[str, str]]:
        out = []
        root = self.root
        if not root.is_dir():
            return out
        for p in sorted(root.iterdir()):
            if not p.is_file() or p.name.startswith(".") or not p.suffix in (".md", ".yaml", ".yml"):
                continue
            try:
                content = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            out.append({"id": p.stem, "title": _title_of(p.name, content)})
        return out

    def get(self, doc_id: str) -> dict[str, Any] | None:
        found = self._resolve(doc_id)
        if found is None:
            return None
        path, name = found
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        out: dict[str, Any] = {"id": path.stem, "title": _title_of(name, content),
                               "content": content, "kind": "yaml" if name.endswith((".yaml", ".yml")) else "markdown"}
        if out["kind"] == "yaml":
            # parsed server-side so the browser never needs a YAML library
            try:
                out["data"] = yaml.safe_load(content)
            except yaml.YAMLError as e:
                out["data"] = None
                out["error"] = f"{e.__class__.__name__}: {e}"
        return out


def register(reg, docs: Docs) -> None:
    from pydantic import BaseModel

    from .state.registry import HandlerError

    class GetParams(BaseModel):
        id: str

    @reg.query("docs.list")
    def docs_list(_p):
        return docs.list()

    @reg.query("docs.get", params=GetParams)
    def docs_get(p: GetParams):
        try:
            got = docs.get(p.id)
        except BadDocId as e:
            raise HandlerError("invalid", str(e))
        if got is None:
            raise HandlerError("not_found", f"no document {p.id!r}")
        return got
