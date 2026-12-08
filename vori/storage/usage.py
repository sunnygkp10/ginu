"""Incremental projection of session logs into ``state/usage.json``."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ..state.disk import write_json_atomic
from . import paths

_CHECKPOINT_VERSION = 1


def _usage_path() -> Path:
    return paths.state() / "usage.json"


def _checkpoint_path() -> Path:
    return paths.state() / "usage-checkpoint.json"


def _empty_checkpoint() -> dict:
    return {"version": _CHECKPOINT_VERSION, "files": {}}


def _load_checkpoint() -> dict:
    try:
        with _checkpoint_path().open(encoding="utf-8") as f:
            value = json.load(f)
        if (value.get("version") == _CHECKPOINT_VERSION
                and isinstance(value.get("files"), dict)):
            return value
    except (FileNotFoundError, json.JSONDecodeError, OSError, AttributeError):
        pass
    return _empty_checkpoint()


def _timestamp_ms(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    except (ValueError, OverflowError):
        return None


def _apply_line(raw: bytes, sessions: dict) -> None:
    try:
        row = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        # A killed writer can leave its final JSON object incomplete. It is
        # deliberately accounted for as skipped so later boots still advance.
        return
    session = row.get("session") if isinstance(row, dict) else None
    at_ms = _timestamp_ms(row.get("at")) if isinstance(row, dict) else None
    if not isinstance(session, str) or not session or at_ms is None:
        return
    aggregate = sessions.setdefault(session, {
        "started_ms": at_ms,
        "ended_ms": at_ms,
        "turns": 0,
    })
    aggregate["started_ms"] = min(aggregate["started_ms"], at_ms)
    aggregate["ended_ms"] = max(aggregate["ended_ms"], at_ms)
    if row.get("who") == "user":
        aggregate["turns"] += 1


def _read_appended(path: Path, offset: int, sessions: dict) -> int:
    with path.open("rb") as f:
        f.seek(offset)
        for raw in f:
            _apply_line(raw, sessions)
        return f.tell()


def _projection(files: dict) -> list[dict]:
    sessions: dict[str, dict] = {}
    for file_state in files.values():
        for session, contribution in file_state["sessions"].items():
            if session not in sessions:
                sessions[session] = dict(contribution)
                continue
            aggregate = sessions[session]
            aggregate["started_ms"] = min(
                aggregate["started_ms"], contribution["started_ms"])
            aggregate["ended_ms"] = max(
                aggregate["ended_ms"], contribution["ended_ms"])
            aggregate["turns"] += contribution["turns"]
    rows = [
        {"session": session, **aggregate}
        for session, aggregate in sessions.items()
    ]
    return sorted(rows, key=lambda row: (row["started_ms"], row["session"]))


def refresh() -> list[dict]:
    """Account for newly appended session-log bytes and rewrite the projection."""
    checkpoint = _load_checkpoint()
    session_files = sorted((paths.logs() / "sessions").glob("*.jsonl"))

    # Each file's byte offset is the incremental boundary; per-file aggregates
    # let retention remove a day without rescanning the days that remain. The
    # authoritative checkpoint is atomically replaced *before* usage.json: a
    # death between writes can leave a stale projection, but the next boot
    # regenerates it from the advanced aggregate without counting bytes twice.
    prior_files = checkpoint["files"]
    current_files = {}
    for path in session_files:
        file_state = prior_files.get(path.name, {"offset": 0, "sessions": {}})
        if path.stat().st_size < file_state["offset"]:
            file_state = {"offset": 0, "sessions": {}}
        file_state["offset"] = _read_appended(
            path, file_state["offset"], file_state["sessions"])
        current_files[path.name] = file_state

    checkpoint["files"] = current_files
    rows = _projection(current_files)
    write_json_atomic(str(_checkpoint_path()), checkpoint)
    write_json_atomic(str(_usage_path()), rows)
    return rows
