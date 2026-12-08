"""The snapshotter: the present, on disk, and nothing else.

Subscribes to MILESTONE events only — stream content (transcript lines,
tails, partials) reaches connected clients but never disk; the transcript
file remains the durable record of the past. One JSON per slice under
CFG.STATE_DIR, overwritten in place through the atomic helper, plus a
manifest naming what's there — disk stays at kilobytes forever.

Debounced per slice (~500 ms): a milestone storm costs one write, and the
write happens on the snapshotter's own thread, never the publisher's.
Defense in depth: even though no writer puts secrets in a slice, the
schema's redact/mono marks are applied again on the way out — two
mistakes have to align before a credential touches disk.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import fields as dc_fields

from ..config import CFG
from . import schema
from .bus import MILESTONE
from .disk import write_json_atomic

DEBOUNCE_S = 0.5


# Conversation CONTENT is the transcript's business, not the snapshot's:
# the state files must be safe to keep even in incognito (state/16 gates the
# transcript, not the state dir), so what was said stays memory-only. Clients
# get it from the live store; disk gets the shape of the session, never the
# words.
_CONTENT_FIELDS: dict[str, set[str]] = {
    "conversation": {"lines", "partial", "speaking", "pending"},
}


def _excluded(slice_name: str) -> set[str]:
    cls = schema.SLICES.get(slice_name)
    if cls is None:
        return set()
    marked = {f.name for f in dc_fields(cls)
              if f.metadata.get("redact") or f.metadata.get("clock") == "mono"}
    return marked | _CONTENT_FIELDS.get(slice_name, set())


class Snapshotter:
    def __init__(self, rt, directory: str | None = None,
                 session_started: float = 0.0) -> None:
        self._rt = rt
        self.dir = os.path.expanduser(directory or CFG.STATE_DIR)
        os.makedirs(self.dir, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        self._session_started = session_started
        self._dirty: set[str] = set()
        self._cv = threading.Condition()
        self._stop = False
        self._sub = rt.bus.subscribe("snapshotter", {MILESTONE}, self._on_event)
        self._thread = threading.Thread(target=self._loop, name="snapshotter",
                                        daemon=True)
        self._thread.start()

    # -- intake ---------------------------------------------------------------

    def _on_event(self, ev) -> None:
        with self._cv:
            self._dirty.add(ev.slice)
            self._cv.notify()

    # -- the write loop -------------------------------------------------------

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not self._dirty and not self._stop:
                    self._cv.wait()
                if self._stop and not self._dirty:
                    return
            time.sleep(DEBOUNCE_S)          # let the storm finish
            with self._cv:
                batch, self._dirty = self._dirty, set()
            for name in sorted(batch):
                self._write(name)
            self._write_manifest()

    def _write(self, name: str) -> None:
        try:
            data, version = self._rt.snapshot(name)
        except KeyError:
            return
        drop = _excluded(name)
        clean = {k: v for k, v in data.items() if k not in drop}
        clean["schema_version"] = schema.SCHEMA_VERSION
        clean["_version"] = version
        try:
            write_json_atomic(os.path.join(self.dir, f"{name}.json"), clean)
        except Exception:
            pass        # a snapshot that can't be written is a slower restore,
            # not a fault worth a session

    def _write_manifest(self) -> None:
        try:
            write_json_atomic(os.path.join(self.dir, "manifest.json"), {
                "schema_version": schema.SCHEMA_VERSION,
                "session_started_at": self._session_started,
                "written_at": time.time(),
                "slices": self._rt.root(),
            })
            from . import boundary
            boundary.update_last_seen(time.time())
        except Exception:
            pass

    # -- lifecycle ------------------------------------------------------------

    def flush(self, timeout: float = 5.0) -> None:
        """Tests and shutdown: write everything dirty now."""
        with self._cv:
            batch, self._dirty = self._dirty, set()
        for name in sorted(batch or self._rt.store.names()):
            self._write(name)
        self._write_manifest()

    def stop(self) -> None:
        self.flush()
        with self._cv:
            self._stop = True
            self._cv.notify()
        self._sub.stop()
