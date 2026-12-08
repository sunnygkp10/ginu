"""Inline review comments: the on-disk half.
A comment belongs to ONE review, not to the conversation and not to memory.
It lives at `<home>/run/review-comments/<review key>.json`, keyed by the same
identity `review_queue` uses (the task label, or `vori:<scope>/<file>`), so a
restart cannot eat what was typed and "Not now" is honest: the user comes back to
their notes. Accept and abandon delete the file (the review was decided); defer,
the idle timeout and a restart leave it; the chip's × and the 24-hour TTL
remove it. It is never read by the dreamer and never written to the vault.

`ReviewManager` (`review.py`) is the only writer. This module is pure file and
text mechanics — load, save, expire, shift on rewrite, drift check — with no
knowledge of leases or the outbound queue.

Drift (§3.1): while a review is open the lease holds the files, so lines move
only when the review rewrites them (`shift`). After a defer the file can move,
so on reopen `check_drift` re-reads each comment's quote at its lines. A miss
is searched for nearby; a unique hit is re-pinned AND tagged `moved`, never
silently; no hit leaves the comment `anchored: False`, shown unanchored. It is
never pinned somewhere it cannot be shown to belong.
"""

from __future__ import annotations

import json
import os
import re
import time
from urllib.parse import quote as _urlquote

from .state.disk import write_json_atomic
from .storage import paths

# Same window as a parked chip (review_queue.TTL_S) — the file ages out with it.
TTL_S = 24 * 60 * 60

QUOTE_MAX = 120
TEXT_MAX = 4000
NEARBY = 25          # lines either side searched for a drifted quote


def directory() -> str:
    return str(paths.home() / "run" / "review-comments")


def _path(key: str) -> str:
    return os.path.join(directory(), _urlquote(key, safe="") + ".json")


def load(key: str, now: float | None = None) -> dict | None:
    """The saved state for one review, or None. A file past the TTL is
    deleted rather than returned."""
    p = _path(key)
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("comments"), list):
        return None
    now = time.time() if now is None else now
    if now - float(data.get("saved_at", now)) > TTL_S:
        delete(key)
        return None
    return data


def save(key: str, comments: list[dict], next_n: int) -> None:
    """Persist one review's comments. An empty list removes the file — there
    is nothing left to keep."""
    if not comments:
        delete(key)
        return
    try:
        write_json_atomic(_path(key), {"key": key, "saved_at": time.time(),
                                       "next_n": next_n, "comments": comments})
    except OSError:
        pass        # best effort: the comments still live in memory


def delete(key: str) -> bool:
    try:
        os.unlink(_path(key))
        return True
    except OSError:
        return False


def expire(keep: str = "", now: float | None = None) -> list[str]:
    """Delete every file past the TTL (except `keep`, the open review) and
    return the keys that went. Run beside `review_queue.expire()`."""
    now = time.time() if now is None else now
    gone: list[str] = []
    d = directory()
    try:
        names = os.listdir(d)
    except OSError:
        return gone
    for name in names:
        if not name.endswith(".json"):
            continue
        full = os.path.join(d, name)
        try:
            with open(full, encoding="utf-8") as f:
                data = json.load(f)
            saved = float(data.get("saved_at"))
            key = str(data.get("key", ""))
        except (OSError, ValueError, TypeError, AttributeError):
            continue    # malformed: left alone, not read as ancient
        if key != keep and now - saved > TTL_S:
            try:
                os.unlink(full)
                gone.append(key)
            except OSError:
                pass
    return gone


def make(n: int, *, kind: str, path: str, start: int, end: int, text: str,
         quote: str) -> dict:
    return {"id": f"cm_{n}", "kind": kind, "path": path,
            "start": int(start), "end": int(end),
            "quote": (quote or "")[:QUOTE_MAX], "text": (text or "").strip(),
            "created": time.time(), "status": "open",
            "anchored": True, "edited": False, "moved": False}


def shift(comments: list[dict], path: str, start: int, end: int,
          new_len: int) -> None:
    """A rewrite replaced lines start..end of `path` with `new_len` lines.
    A comment wholly below shifts by the delta; one overlapping the span is
    tagged `edited` (its quote may no longer be what is there); one wholly
    above is untouched."""
    delta = new_len - (end - start + 1)
    for c in comments:
        if c["path"] != path or not c.get("anchored", True):
            continue
        if c["start"] > end:
            c["start"] += delta
            c["end"] += delta
        elif c["end"] >= start:
            c["edited"] = True


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _span_has(lines: list[str], start: int, end: int, quote: str) -> bool:
    if start < 1 or end < start or end > len(lines):
        return False
    return quote in _norm(" ".join(lines[start - 1:end]))


def check_drift(comments: list[dict], read) -> None:
    """Re-check every comment's quote against the file as it is now.
    `read(path) -> str`. Mutates in place: `anchored`, and `moved` when a
    unique nearby hit re-pinned it."""
    cache: dict[str, list[str]] = {}
    for c in comments:
        q = _norm(c.get("quote", ""))
        if not q:
            c["anchored"] = True        # nothing to check against
            continue
        lines = cache.setdefault(c["path"], read(c["path"]).splitlines())
        if _span_has(lines, c["start"], c["end"], q):
            c["anchored"] = True
            continue
        width = c["end"] - c["start"]
        hits = [s for s in range(max(1, c["start"] - NEARBY),
                                 c["start"] + NEARBY + 1)
                if s != c["start"] and _span_has(lines, s, s + width, q)]
        if len(hits) == 1:
            c["start"], c["end"] = hits[0], hits[0] + width
            c["anchored"], c["moved"] = True, True
        else:
            c["anchored"] = False       # absent or ambiguous: never guess
