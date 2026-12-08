"""The store: slices with a shared root, single writer each.

A slice is a named dict with a monotonic version. Exactly one component may
write each slice — enforced here, not promised in prose: writes carry the
writer token handed out at registration, and a wrong token raises in tests
or logs one line in production (`strict=False`). Everyone else reads
snapshots, which are deep copies — a reader can never mutate live state or
watch it change under its feet mid-render.

The store is pure in-memory bookkeeping: no I/O, no imports from the rest
of vori, no knowledge of persistence or clients. The snapshotter and the
relay learn about changes from the bus, not from here.
"""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field


class SingleWriterViolation(RuntimeError):
    """A component wrote a slice it isn't registered to write."""


@dataclass
class _Slice:
    name: str
    data: dict = field(default_factory=dict)
    version: int = 0
    writer_token: object = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class Store:
    def __init__(self, strict: bool = False, complain=None) -> None:
        # strict=True raises on a single-writer violation (tests);
        # strict=False logs one line and drops the write (a live session
        # must never die of bookkeeping). `complain` is the log seam.
        self._slices: dict[str, _Slice] = {}
        self._lock = threading.Lock()
        self._strict = strict
        self._complain = complain or (lambda msg: None)

    def register(self, name: str, initial: dict | None = None) -> object:
        """Create a slice and return its writer token — keep it private."""
        with self._lock:
            if name in self._slices:
                raise ValueError(f"slice {name!r} already registered")
            token = object()
            self._slices[name] = _Slice(
                name=name, data=copy.deepcopy(initial or {}), writer_token=token
            )
            return token

    def mutate(self, name: str, token: object, fn) -> int:
        """Apply fn(data) under the slice lock; bump and return the version."""
        s = self._slices.get(name)
        if s is None:
            raise KeyError(f"no slice {name!r}")
        if token is not s.writer_token:
            if self._strict:
                raise SingleWriterViolation(f"wrong writer for slice {name!r}")
            self._complain(f"[state] dropped a write to {name!r} from a non-writer")
            return s.version
        with s.lock:
            fn(s.data)
            s.version += 1
            return s.version

    def snapshot(self, name: str) -> tuple[dict, int]:
        """An immutable-by-copy view: (data, version)."""
        s = self._slices.get(name)
        if s is None:
            raise KeyError(f"no slice {name!r}")
        with s.lock:
            return copy.deepcopy(s.data), s.version

    def version(self, name: str) -> int:
        s = self._slices.get(name)
        return 0 if s is None else s.version

    def root(self) -> dict[str, int]:
        """The summary of slices and their versions — the sync anchor."""
        with self._lock:
            names = list(self._slices)
        return {n: self._slices[n].version for n in names}

    def names(self) -> list[str]:
        with self._lock:
            return list(self._slices)
