"""state/3 — the event bus: isolation, overflow policy, publish cost.

    python scripts/test_state_bus.py
"""

from __future__ import annotations

import pathlib
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.state.bus import Bus, Event, MILESTONE, STREAM  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe event bus (state/3)\033[0m\n")
    complaints: list[str] = []
    bus = Bus(complain=complaints.append, queue_bound=50)

    # 1. delivery, class filtering
    got: list[Event] = []
    sub = bus.subscribe("collector", {MILESTONE}, got.append)
    bus.publish(Event("agent_finished", MILESTONE, "agents", {"label": "x"}))
    bus.publish(Event("line", STREAM, "conversation", {"text": "hi"}))
    sub.drain()
    check(len(got) == 1 and got[0].kind == "agent_finished",
          "a milestone subscriber sees milestones, not stream events")

    # 2. a failing subscriber hurts nobody
    bomb = bus.subscribe("bomb", {MILESTONE}, lambda ev: 1 / 0)
    calm: list[Event] = []
    calm_sub = bus.subscribe("calm", {MILESTONE}, calm.append)
    bus.publish(Event("settings_changed", MILESTONE, "settings"))
    bomb.drain(); calm_sub.drain()
    check(len(calm) == 1, "a raising subscriber never starves its peers")
    check(any("bomb" in c for c in complaints), "…and is complained about by name")

    # 3. publish is enqueue-and-return, bounded cost under a slow subscriber
    slow = bus.subscribe("slow", {STREAM}, lambda ev: time.sleep(0.05))
    start = time.monotonic()
    for i in range(500):
        bus.publish(Event("line", STREAM, "conversation", {"i": i}))
    per_publish = (time.monotonic() - start) / 500
    check(per_publish < 0.001,
          f"publish returns in <1 ms even with a slow subscriber ({per_publish*1e6:.0f} µs)")

    # 4. overflow: stream sheds oldest, milestones survive a flood
    kept: list[Event] = []
    stopper = threading.Event()
    def gated(ev: Event) -> None:
        stopper.wait()          # hold the queue full until released
        kept.append(ev)
    g = bus.subscribe("gated", {MILESTONE, STREAM}, gated)
    bus.publish(Event("permission_ask", MILESTONE, "permissions", {"id": 1}))
    for i in range(300):        # far past the bound of 50
        bus.publish(Event("line", STREAM, "conversation", {"i": i}))
    bus.publish(Event("agent_crashed", MILESTONE, "agents", {"label": "y"}))
    stopper.set()
    g.drain(timeout=5.0)
    kinds = [e.kind for e in kept]
    check("permission_ask" in kinds and "agent_crashed" in kinds,
          "both milestones survive a 300-event stream flood past a bound of 50")
    stream_seen = [e.payload["i"] for e in kept if e.kind == "line"]
    check(len(stream_seen) < 300 and stream_seen == sorted(stream_seen)
          and stream_seen[-1] == 299,
          f"stream flood shed oldest first, order kept ({len(stream_seen)} of 300 delivered)")

    bus.stop()
    n = 6
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
