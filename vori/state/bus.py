"""The event bus: components announce, subscribers learn, nobody blocks.

Two event classes, per the spec's §2.4:

- MILESTONE — agent created/finished/crashed, permission asked/answered,
  settings changed, session transitions. The snapshotter's diet. Never
  dropped: on overflow they spill into an unbounded side list and a single
  complaint is logged, because losing a milestone means state on disk lies.
- STREAM — transcript lines, output-buffer growth, partial updates. The
  relay's diet. On overflow the oldest are dropped first; a client that
  reconnects re-syncs from a snapshot anyway.

`publish` is enqueue-and-return — it never runs a callback on the caller's
thread, so a publish from the session thread costs a queue append and
nothing more. Each subscriber gets its own bounded queue and daemon thread;
an exception in one subscriber is caught at its thread boundary, reported
as one honest line, and neither the publisher nor the other subscribers
ever feel it.
"""

from __future__ import annotations

import collections
import threading
from dataclasses import dataclass, field

MILESTONE = "milestone"
STREAM = "stream"

# Urgent-class refs: the relay forwards these immediately, never batched.
URGENT_KINDS = {"permission_ask", "error", "session_drop"}


@dataclass(frozen=True)
class Event:
    kind: str            # e.g. "agent_finished", "line", "permission_ask"
    cls: str             # MILESTONE | STREAM
    slice: str           # which slice this concerns
    payload: dict = field(default_factory=dict)


class _Subscriber:
    def __init__(self, name: str, classes: set[str], callback, maxlen: int,
                 complain) -> None:
        self.name = name
        self.classes = classes
        self.callback = callback
        self._q: collections.deque[Event] = collections.deque()
        self._spill_warned = False
        self._maxlen = maxlen
        self._cv = threading.Condition()
        self._complain = complain
        self._stop = False
        self._thread = threading.Thread(
            target=self._loop, name=f"bus-{name}", daemon=True
        )
        self._thread.start()

    def offer(self, ev: Event) -> None:
        with self._cv:
            if len(self._q) >= self._maxlen:
                if ev.cls == MILESTONE:
                    # milestones are never dropped — grow past the bound,
                    # complain once
                    if not self._spill_warned:
                        self._spill_warned = True
                        self._complain(
                            f"[state] subscriber {self.name!r} is behind; "
                            "milestone queue growing past its bound"
                        )
                else:
                    # shed the oldest STREAM event to make room
                    for i, old in enumerate(self._q):
                        if old.cls == STREAM:
                            del self._q[i]
                            break
                    else:
                        # queue is all milestones — grow rather than drop
                        pass
            self._q.append(ev)
            self._cv.notify()

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not self._q and not self._stop:
                    self._cv.wait()
                if self._stop and not self._q:
                    return
                ev = self._q.popleft()
            try:
                self.callback(ev)
            except Exception as e:  # noqa: BLE001 — the isolation boundary
                self._complain(
                    f"[state] subscriber {self.name!r} failed on "
                    f"{ev.kind}: {e.__class__.__name__}: {e}"
                )

    def stop(self, join: bool = True) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify()
        if join:
            self._thread.join(timeout=2.0)

    def drain(self, timeout: float = 2.0) -> bool:
        """Tests only: wait until the queue is empty and the callback idle."""
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._cv:
                if not self._q:
                    return True
            time.sleep(0.005)
        return False


class Bus:
    def __init__(self, complain=None, queue_bound: int = 2048) -> None:
        self._subs: list[_Subscriber] = []
        self._lock = threading.Lock()
        self._complain = complain or (lambda msg: None)
        self._bound = queue_bound

    def subscribe(self, name: str, classes: set[str], callback) -> _Subscriber:
        sub = _Subscriber(name, set(classes), callback, self._bound, self._complain)
        with self._lock:
            self._subs.append(sub)
        return sub

    def publish(self, ev: Event) -> None:
        with self._lock:
            subs = list(self._subs)
        for s in subs:
            if ev.cls in s.classes:
                s.offer(ev)

    def stop(self) -> None:
        with self._lock:
            subs = list(self._subs)
            self._subs.clear()
        for s in subs:
            s.stop()
