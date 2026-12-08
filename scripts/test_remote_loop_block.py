#!/usr/bin/env python3
"""A phone's query must not stall the aiortc event loop.
The drop analysis left one hypothesis untested and explicitly
marked INFERRED: `StateServer.attach_remote_peer` feeds every inbound frame
into `handle_message` INLINE, on the peer's asyncio loop thread, and
`Registry._run` blocks there on `future.result(timeout=...)` — 10 s for a
query, 30 s for a command. On a WebSocket each client owns a thread and
that block costs nothing but its own connection. On the remote path it is
the loop that drives SCTP, ICE consent and the audio tracks.

This file is that hypothesis made falsifiable. A ticker coroutine records
`loop.time()` every 10 ms; a query whose handler sleeps is delivered the
way `MacPeer._on_message` delivers one; the largest gap between ticks is
the stall. Below `HANDLER_S` and the loop kept running; at or above it, a
single phone query froze everything else on that loop for that long.

  1. THE STALL. The unfixed inline path blocks the loop for the whole
     handler duration.
  2. THE FIX. Dispatch that blocks belongs on a worker thread; `have` and
     `ping` — which only touch in-memory state — stay inline, because
     making them async would reorder them against the frames around them.
  3. ORDER SURVIVES. Answers still come back, and `have`'s hello still
     precedes anything the relay pushes after it.

Run:  uv run scripts/test_remote_loop_block.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.state import fixtures, runtime, schema  # noqa: E402
from vori.state.registry import Registry  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []

#: How long the handler blocks. Long enough to dwarf scheduler noise, short
#: enough that the test stays a test.
HANDLER_S = 2.0
#: The ticker's period. A stall shows up as a gap many times this.
TICK_S = 0.01
#: The gap that counts as "the loop was blocked". Generous: a loaded CI box
#: can lose tens of milliseconds to nothing in particular.
STALL_S = 0.5


def ok(msg: str) -> None:
    print(f"{GREEN}  ok{OFF}  {msg}")


def bad(msg: str) -> None:
    _fails.append(msg)
    print(f"{RED}FAIL{OFF}  {msg}")


class StubPeer:
    """The two things `attach_remote_peer` touches on a `MacPeer`: a
    `send` it can call from the loop, and an `on_closed` it can wrap."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.on_closed = lambda: None

    def send(self, frame: dict) -> bool:
        self.sent.append(frame)
        return True

    def send_bytes(self, payload: bytes) -> bool:
        return True


def _server() -> StateServer:
    CFG.STATE_STORE = True
    runtime.reset()
    rt = runtime.get()
    writers = {name: rt.claim(name) for name in schema.SLICES}
    for name, make in fixtures.ALL.items():
        data = schema.to_json(make())
        data.pop("schema_version", None)
        writers[name].update(lambda d, _d=data: d.update(_d))
    srv = StateServer(rt, Relay(rt), port=0)
    registry = Registry()

    @registry.query("slow.thing")
    def _slow(_params):
        time.sleep(HANDLER_S)
        return {"done": True}

    srv.attach_registry(registry)
    return srv


def measure(srv: StateServer, message: dict) -> tuple[float, StubPeer]:
    """Deliver `message` the way `MacPeer._on_message` does — from the loop
    thread — and return the worst gap the ticker saw while it ran."""
    peer = StubPeer()
    gaps: list[float] = []
    done = threading.Event()

    async def main() -> None:
        on_state_message = srv.attach_remote_peer(peer)
        ticker = asyncio.ensure_future(tick())
        await asyncio.sleep(0.1)                  # let the ticker settle
        loop = asyncio.get_running_loop()
        # `_on_message` is a synchronous aiortc callback: it runs ON the
        # loop, not awaited by it. `call_soon` reproduces that exactly.
        loop.call_soon(on_state_message, 1, json.dumps(message).encode())
        await asyncio.sleep(HANDLER_S + 1.0)
        ticker.cancel()

    async def tick() -> None:
        last = asyncio.get_running_loop().time()
        while True:
            await asyncio.sleep(TICK_S)
            now = asyncio.get_running_loop().time()
            gaps.append(now - last)
            last = now

    def run() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(main())
        finally:
            loop.close()
            done.set()

    threading.Thread(target=run, daemon=True).start()
    done.wait(timeout=HANDLER_S + 20.0)
    return (max(gaps) if gaps else 0.0), peer


def main() -> int:
    srv = _server()

    print("\n-- 1. a query must not block the loop --")
    worst, peer = measure(srv, {"type": "query", "id": "q1",
                                "name": "slow.thing", "params": {}})
    print(f"     handler slept {HANDLER_S:.1f}s; worst loop gap "
          f"{worst * 1000:.0f} ms")
    if worst >= STALL_S:
        bad(f"a {HANDLER_S:.0f}s query stalled the event loop for "
            f"{worst:.2f}s — SCTP, ICE consent and audio all stop here")
    else:
        ok(f"loop kept ticking through a {HANDLER_S:.0f}s query "
           f"(worst gap {worst * 1000:.0f} ms)")

    print("\n-- 2. the answer still comes back --")
    results = [f for f in peer.sent if f.get("type") == "result"]
    if len(results) == 1 and results[0].get("id") == "q1" \
            and results[0].get("ok") is True:
        ok("one result frame, right id, ok")
    else:
        bad(f"expected one ok result for q1, got {results!r}")

    print("\n-- 3. ping still answers inline, in order --")
    worst_ping, ping_peer = measure(srv, {"type": "ping", "t": 7})
    pongs = [f for f in ping_peer.sent if f.get("type") == "pong"]
    if len(pongs) == 1 and pongs[0].get("t") == 7:
        ok("pong returned with the caller's t")
    else:
        bad(f"expected one pong with t=7, got {pongs!r}")
    if worst_ping < STALL_S:
        ok(f"ping cost the loop nothing (worst gap "
           f"{worst_ping * 1000:.0f} ms)")
    else:
        bad(f"a ping stalled the loop for {worst_ping:.2f}s")

    print("\n-- 4. `have` still answers with a hello --")
    worst_have, have_peer = measure(srv, {"type": "have", "versions": {}})
    hellos = [f for f in have_peer.sent if f.get("type") == "hello"]
    if len(hellos) == 1 and hellos[0].get("root"):
        ok("hello returned with a populated root")
    else:
        bad(f"expected one hello with a root, got {len(hellos)} frames")
    if worst_have < STALL_S:
        ok(f"have cost the loop nothing (worst gap "
           f"{worst_have * 1000:.0f} ms)")
    else:
        bad(f"a have stalled the loop for {worst_have:.2f}s")

    print()
    if _fails:
        print(f"{RED}{len(_fails)} failed{OFF}")
        for f in _fails:
            print(f"  - {f}")
        return 1
    print(f"{GREEN}all passed{OFF}")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("VORI_TEST", "1")
    sys.exit(main())
