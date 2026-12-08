"""The process-wide state runtime: one store, one bus, claimed writers.

Flag-off is byte-for-byte the old program: with `CFG.STATE_STORE` false,
`get()` returns None and every writer's first line is `rt = runtime.get();
if rt is None: return` — no store, no bus, no threads, nothing imported
beyond this module.

Flag-on, components *claim* their slice once (`rt.claim("agents", by="agents")`)
and get back a `Writer` whose `update()` mutates the slice and publishes the
event in one call. The claim is the single-writer rule made physical: a
second claim of the same slice raises, naming both the slice and whoever
got there first, and only the claimant holds the token.

Some slices legitimately have a second hand on them — Work folds its own
fields into memmeta's memory_meta slice, for instance. That caller wants
the same pen, not a fight over who owns it, so it calls `rt.share(name)`
instead of `rt.claim(name, ...)`: same Writer, same token, no contest. The
store only ever hands out one token per slice (`Runtime.__init__` parks
the Writer before anyone claims or shares anything) — `claim()` and
`share()` are two doors onto the one pen, and the ownership bookkeeping
is a discipline check on top of that, not the thing that makes writes
safe.

Tests call `reset()` between scenarios and may pass their own complain
seam; production wires `ui.event` at session start.
"""

from __future__ import annotations

import threading

from ..config import CFG
from . import schema
from .bus import Bus, Event, MILESTONE, STREAM  # noqa: F401 — re-exported
from .store import Store


class Writer:
    """The one pen for one slice. Hold it privately."""

    def __init__(self, rt: "Runtime", name: str, token: object) -> None:
        self._rt = rt
        self.slice = name
        self._token = token

    def update(self, fn, kind: str = "", cls: str = MILESTONE,
               payload: dict | None = None) -> int:
        """Mutate the slice; publish `kind` (if given) after the version bump.

        The event carries the new version so subscribers can order without
        re-reading the store.
        """
        version = self._rt.store.mutate(self.slice, self._token, fn)
        if kind:
            self._rt.bus.publish(Event(
                kind=kind, cls=cls, slice=self.slice,
                payload=dict(payload or {}, version=version),
            ))
        return version

    def publish(self, kind: str, cls: str = STREAM,
                payload: dict | None = None) -> None:
        """An event with no slice mutation — stream content (tail lines,
        transcript lines) whose durable form is bounded elsewhere."""
        self._rt.bus.publish(Event(
            kind=kind, cls=cls, slice=self.slice, payload=payload or {}))


class Runtime:
    def __init__(self, complain=None) -> None:
        self.store = Store(strict=False, complain=complain)
        self.bus = Bus(complain=complain)
        self._claims: dict[str, Writer] = {}
        self._lock = threading.Lock()
        for name, cls_ in schema.SLICES.items():
            token = self.store.register(name, schema.to_json(cls_()))
            # tokens parked until claimed
            self._claims[name] = Writer(self, name, token)
        self._claimed: dict[str, str] = {}   # slice -> who holds it

    def claim(self, name: str, by: str = "") -> Writer:
        """Ownership of one slice. `by` is a short label for the caller
        (module or component name) — kept so a double claim can name both
        sides, not just the slice, when it raises."""
        with self._lock:
            holder = self._claimed.get(name)
            if holder is not None:
                raise RuntimeError(
                    f"slice {name!r} already claimed by {holder!r} "
                    f"(second claim from {by!r})")
            self._claimed[name] = by
            return self._claims[name]

    def share(self, name: str) -> Writer:
        """The same Writer as claim(), for a second legitimate writer that
        isn't contesting ownership. Doesn't touch `_claimed`, so it never
        raises and never needs to run before or after the real claim() —
        it just hands out the one pen a second time, on purpose."""
        return self._claims[name]

    def snapshot(self, name: str):
        return self.store.snapshot(name)

    def root(self):
        return self.store.root()

    def stop(self) -> None:
        self.bus.stop()


_rt: Runtime | None = None
_lock = threading.Lock()
_complain = None


def set_complain(fn) -> None:
    """Wire the log seam (ui.event in production) before first use."""
    global _complain
    _complain = fn


def get() -> Runtime | None:
    """The runtime, or None when the flag is off. Lazy, thread-safe."""
    if not CFG.STATE_STORE:
        return None
    global _rt
    if _rt is None:
        with _lock:
            if _rt is None:
                _rt = Runtime(complain=_complain)
    return _rt


def reset() -> None:
    """Tests only: drop the runtime so the next get() builds fresh."""
    global _rt
    with _lock:
        if _rt is not None:
            _rt.stop()
        _rt = None
