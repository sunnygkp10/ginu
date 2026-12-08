"""Logs (storage spec §11): unbounded, append-only data Git handles badly.

One writer per file, JSON Lines (agents/*.log stays raw text). The
catalogue at `logs/index.json` is the logs-side equivalent of the vault
index — lists come from it, nothing walks `logs/`. It is refreshed on
append (throttled) and by the janitor, from file stats only.
Retention (§16 defaults): sessions 90d,
transcripts 30d, awareness 30d, dreamer passes kept forever, agents last
20 files by mtime. The janitor runs at startup and on the dreamer's
schedule, never mid-session.
"""
from __future__ import annotations

import atexit
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from . import paths

_DAY = 86400
#: kind → ("age", seconds) | ("count", n) | None (keep forever)
RETENTION: dict[str, tuple[str, int] | None] = {
    "sessions": ("age", 90 * _DAY),
    "machine": ("age", 90 * _DAY),
    # Per-utterance normalisation levels and duck/unduck edges
    # (vori/storage/audio_events.py) — diagnostic, not conversation, so it
    # ages out like machine rather than being kept forever.
    "audio": ("age", 30 * _DAY),
    "transcripts": ("age", 30 * _DAY),
    "awareness": ("age", 30 * _DAY),
    "agents": ("count", 20),
    "dreamer": None,
    "memory": None,
    # Extensions run records (task 38 `triggerrun`): one file per run under
    # <kind>s/<slug>/<run_id>.jsonl. "triggers" is live today; "workflows"
    # is pre-declared so task 65 reuses this row untouched.
    "triggers": ("age", 30 * _DAY),
    "workflows": ("age", 30 * _DAY),
    # Durable drop rows from the feedback outbox (vori/feedback.py): rare,
    # but a firehose file all the same, so it ages out like machine/sessions
    # rather than being kept forever.
    "feedback": ("age", 90 * _DAY),
    # Workflow proposal audit rows (workflow redesign plan §5.3, G12): who
    # proposed, replaced, withdrew, accepted or rejected what, by hash.
    # Rare, and the record of who let an agent's definition in — kept.
    "proposals": None,
}

_last_index_write = 0.0


def _file(rel: str) -> Path:
    p = paths.logs() / rel
    if ".." in Path(rel).parts or Path(rel).is_absolute():
        raise ValueError(f"bad log path: {rel}")
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def append(rel: str, record: dict[str, Any] | str) -> None:
    """Append one record to `logs/<rel>`. Dicts become JSON lines; strings
    are written raw (agent output)."""
    line = json.dumps(record, separators=(",", ":")) if isinstance(record, dict) else str(record).rstrip("\n")
    path = _file(rel)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    _note_append(rel, path)


def tail(rel: str, n: int = 100) -> list[str]:
    """Last n lines, read from the end — a multi-GB transcript must not
    be slurped whole."""
    p = paths.logs() / rel
    if not p.exists():
        return []
    lines: list[bytes] = []
    with open(p, "rb") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        buf = b""
        while pos > 0 and len(lines) <= n:
            step = min(65536, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + buf
            lines = buf.split(b"\n")
        out = [ln for ln in lines if ln.strip()]
    return [ln.decode("utf-8", "replace") for ln in out[-n:]]


# The catalogue is held in memory and updated one file at a time on append:
# walking 13k trigger-run records and rewriting a 1.6 MB index every few
# seconds was real CPU in the dreamer's catch-up pass. The full walk is the
# janitor's job (startup and the dreamer schedule) and the cold-start
# fallback when there is no catalogue on disk yet.
_cat: dict[str, Any] | None = None
_cat_root: Path | None = None
_cat_dirty = False
_FLUSH_EVERY_S = 30.0
_lock = threading.Lock()


def _stamp(st: os.stat_result) -> dict[str, Any]:
    return {"bytes": st.st_size,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime))}


def _load_cat(root: Path) -> dict[str, Any]:
    """The in-memory catalogue for `root`: the one on disk if there is one,
    else a single full walk. Caller holds `_lock`."""
    global _cat, _cat_root, _cat_dirty
    if _cat is None or _cat_root != root:
        try:
            files = json.loads((root / "index.json").read_text(encoding="utf-8"))["files"]
            if not isinstance(files, dict):
                raise ValueError
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            files = _scan(root)
            _cat_dirty = True
        _cat, _cat_root = files, root
    return _cat


def _scan(root: Path) -> dict[str, Any]:
    files: dict[str, Any] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name == "index.json":
            continue
        files[p.relative_to(root).as_posix()] = _stamp(p.stat())
    return files


def _write_cat(root: Path) -> None:
    """Write the in-memory catalogue. Caller holds `_lock`."""
    global _cat_dirty, _last_index_write
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / "index.tmp"
    tmp.write_text(json.dumps({"files": _cat}, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, root / "index.json")
    _cat_dirty = False
    _last_index_write = time.time()


def _note_append(rel: str, path: Path) -> None:
    global _cat_dirty
    root = paths.logs()
    try:
        st = path.stat()
    except OSError:
        return
    with _lock:
        cat = _load_cat(root)
        cat[Path(rel).as_posix()] = _stamp(st)
        _cat_dirty = True
        if time.time() - _last_index_write >= _FLUSH_EVERY_S:
            _write_cat(root)


def flush() -> None:
    """Write the catalogue if it has unwritten changes (also runs at exit)."""
    with _lock:
        if _cat is not None and _cat_dirty and _cat_root is not None:
            try:
                _write_cat(_cat_root)
            except OSError:
                pass


atexit.register(flush)


def index() -> dict[str, Any]:
    with _lock:
        if _cat is not None and _cat_root == paths.logs():
            return {"files": dict(_cat)}
    try:
        return json.loads((paths.logs() / "index.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"files": {}}


def _touch_index() -> None:
    """Rebuild logs/index.json from a full walk of file stats. The janitor's
    job; the append path updates the catalogue incrementally instead."""
    global _cat, _cat_root
    root = paths.logs()
    with _lock:
        _cat, _cat_root = _scan(root), root
        _write_cat(root)


def janitor(now: float | None = None) -> list[str]:
    """Apply RETENTION; returns the deleted rel paths. Startup and
    dreamer-schedule only (§11)."""
    now = time.time() if now is None else now
    root = paths.logs()
    removed: list[str] = []
    for kind, rule in RETENTION.items():
        d = root / kind
        if rule is None or not d.is_dir():
            continue
        entries = sorted((p for p in d.rglob("*") if p.is_file()),
                         key=lambda p: p.stat().st_mtime)
        mode, limit = rule
        if mode == "age":
            doomed = [p for p in entries if now - p.stat().st_mtime > limit]
        else:  # count — keep the newest `limit`
            doomed = entries[:-limit] if len(entries) > limit else []
        for p in doomed:
            rel = p.relative_to(root).as_posix()
            p.unlink(missing_ok=True)
            removed.append(rel)
    _touch_index()
    return removed
