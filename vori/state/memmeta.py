"""The memory-meta writer: an index at last, with provenance.

Phase 0's finding was blunt — no index, no provenance, and purge.py's
hardcoded list had already drifted. This module owns the memory_meta
slice: it enumerates the memory files (the notes, the primers), stamps
each with what it is and where its lines come from, and serves plain-text
search. Delete and edit-as-delete-plus-add are events — vori knows the
record changed rather than silently reading different facts next session
(spec §8.1).

Flat files remain the store; the graph stays unbuilt until flat files
actually fail.
"""

from __future__ import annotations

import glob
import os
import threading

from ..config import CFG
from ..storage import paths
from . import runtime

_lock = threading.Lock()
_writer = None
_rt = None

# What each file IS and where its lines come from — the provenance the
# survey found only informally (the scripts/-redirect, now stated
# once for every file).
_KINDS = {
    "session.md": ("session note",
                   "written during sessions, one line per event"),
    "continuity.md": ("continuity note",
                      "composed by Ginu's janitor from the session note"),
}

NOTES_DIR = str(paths.home() / "notes")
PRIMERS_DIR = str(paths.home() / "primers")


def _pen():
    rt = runtime.get()
    if rt is None:
        return None
    global _writer, _rt
    with _lock:
        if _writer is None or _rt is not rt:
            _writer = rt.claim("memory_meta", by="memmeta")
            _rt = rt
        return _writer


def _roots() -> list[str]:
    return [NOTES_DIR, PRIMERS_DIR]


def _read_lines(path: str) -> list[str] | None:
    """A memory file's lines, or None when it can't be read as text.
    The notes folder is a folder a person (or an agent) can drop anything
    into two PNGs landed there, and the UnicodeDecodeError
    from reading one took `_state_register_acts` down at boot, and with it
    every browser act wired after it: sign-in, and so remote pairing. A
    file that isn't text is not a memory file; it is skipped, never fatal."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return None


def _entry(path: str) -> dict | None:
    name = os.path.basename(path)
    kind, provenance = _KINDS.get(
        name, ("workspace primer", "written by the janitor per workspace")
        if path.startswith(os.path.expanduser(PRIMERS_DIR))
        else ("memory file", "unknown origin"))
    lines = _read_lines(path)
    if lines is None:
        if os.path.exists(path):
            return None             # not text — not a memory file
        return {"name": name, "kind": kind, "lines": 0, "updated_at": 0.0,
                "provenance": provenance}
    try:
        updated_at = os.path.getmtime(path)
    except OSError:
        updated_at = 0.0
    return {"name": name, "kind": kind, "lines": len(lines),
            "updated_at": updated_at, "provenance": provenance}


def _find(name: str) -> str | None:
    base = os.path.basename(name)         # no traversal via the act payload
    for root in _roots():
        candidate = os.path.join(root, base)
        if os.path.isfile(candidate):
            return candidate
    return None


def reindex(kind: str = "memory_changed") -> None:
    w = _pen()
    if w is None:
        return
    files = []
    for root in _roots():
        for path in sorted(glob.glob(os.path.join(root, "*"))):
            if os.path.isfile(path):
                entry = _entry(path)
                if entry is not None:
                    files.append(entry)
    incog = CFG.INCOGNITO

    def _apply(d):
        d.update(files=files, incognito=incog)
    w.update(_apply, kind=kind, payload={"files": len(files)})


def search(query: str, limit: int = 50) -> list[dict]:
    """Plain text, case-insensitive, across every indexed file."""
    q = (query or "").strip().lower()
    if not q:
        return []
    hits: list[dict] = []
    for root in _roots():
        for path in sorted(glob.glob(os.path.join(root, "*"))):
            if not os.path.isfile(path):
                continue
            for i, line in enumerate(_read_lines(path) or [], 1):
                if q in line.lower():
                    hits.append({"name": os.path.basename(path),
                                 "line": i, "text": line.strip()})
                    if len(hits) >= limit:
                        return hits
    return hits


def read_file(name: str) -> list[str] | None:
    path = _find(name)
    if path is None:
        return None
    return _read_lines(path)


def delete_line(name: str, line: int) -> tuple[bool, str]:
    """Remove one line (1-based). An event, never a silent shrink."""
    path = _find(name)
    if path is None:
        return False, f"no memory file {name!r}"
    lines = _read_lines(path)
    if lines is None:
        return False, f"{name!r} is not a readable text file"
    if not (1 <= line <= len(lines)):
        return False, f"line {line} is out of range (1–{len(lines)})"
    removed = lines.pop(line - 1)
    from .disk import write_text_atomic
    write_text_atomic(path, "\n".join(lines) + ("\n" if lines else ""))
    reindex(kind="memory_deleted")
    return True, f"deleted: {removed.strip()[:80]}"


def add_line(name: str, text: str) -> tuple[bool, str]:
    """Append one line — the second half of edit-as-delete-plus-add."""
    path = _find(name)
    if path is None:
        return False, f"no memory file {name!r}"
    text = " ".join((text or "").split())
    if not text:
        return False, "nothing to add"
    try:
        with open(path, encoding="utf-8") as f:
            existing = f.read()
    except (OSError, UnicodeDecodeError):
        return False, f"{name!r} is not a readable text file"
    from .disk import write_text_atomic
    write_text_atomic(path, existing.rstrip("\n") + "\n" + text + "\n")
    reindex(kind="memory_added")
    return True, "added"


def reset_for_tests() -> None:
    global _writer, _rt
    with _lock:
        _writer = None
        _rt = None
