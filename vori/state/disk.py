"""Atomic file writes, once.

The codebase had grown five hand-rolled copies of the same tmp-then-rename
dance (tasks, rate, rhythm, coupling, owner). One helper, one behaviour:
write to a temp file in the same directory, `os.replace` over the target —
`rename(2)` is atomic on APFS, so a crash mid-write leaves the old file
intact and never a torn one.

The helper raises on failure. Whether a failed write is a fault or a shrug
is the caller's judgement — the note is a convenience, the task registry is
not — so error policy stays at the call sites, where it always lived.
"""

from __future__ import annotations

import json
import os
import tempfile


def write_text_atomic(path: str, text: str, mode: int = 0o600, *,
                      durable: bool = False) -> None:
    """`durable=True` fsyncs the temp file before the rename and fsyncs the
    directory after, so the write survives a crash right at that instant —
    not just torn-file-proof but power-loss-proof. Costs two syscalls, so it
    is opt-in: reserved for state a restart must not lose (a task registry,
    the session boundary), not the snapshotter's every-half-second slices.
    """
    path = os.path.expanduser(path)
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    # tempfile, not f"{path}.tmp": two concurrent writers with a fixed tmp
    # name interleave and one replaces the other's half-written file.
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            if durable:
                f.flush()
                os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        # Windows can't open a directory with os.open (PermissionError), and
        # NTFS journals its metadata, so the rename is already durable there.
        # Raising here would report failure for a write that had landed.
        if durable and os.name != "nt":
            dir_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(path: str, obj: object, *, indent: int | None = 2,
                      sort_keys: bool = False, mode: int = 0o600,
                      durable: bool = False) -> None:
    write_text_atomic(
        path, json.dumps(obj, indent=indent, sort_keys=sort_keys) + "\n",
        mode=mode, durable=durable,
    )
