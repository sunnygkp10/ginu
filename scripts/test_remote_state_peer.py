#!/usr/bin/env python3
"""remote-web-ui task 5: a MacPeer in state mode speaks the state dialect.

Against a fake data channel, no network: in state mode the peer sends no
frame-mode hello on open, reports connected the moment the channel is open,
and hands every inbound frame — text or binary — to `on_state_message` in
the state server's opcode vocabulary instead of dropping it as an unknown
type. Frame mode, the default, still sends its hello and still gates.

Run:  uv run scripts/test_remote_state_peer.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.remote.rtc import MacPeer  # noqa: E402
from vori.state import ws  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"


def check(fails: list, cond: bool, good: str, wrong: str) -> None:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")


class FakeChannel:
    """What aiortc hands `_on_datachannel`: an open channel with `on` and
    `send`. Inbound is driven by calling the registered handler directly.
    `close()` fires the registered `close` handler synchronously — real
    aiortc delivers it asynchronously, but the causal chain this fixture
    exists to prove (a local close leads to the same `close` event a
    remote one does) does not depend on the ordering."""

    def __init__(self, label: str = "vori") -> None:
        self.label = label
        self.readyState = "open"
        self.sent: list = []
        self.handlers: dict = {}

    def on(self, event: str, cb) -> None:
        self.handlers[event] = cb

    def send(self, data) -> None:
        self.sent.append(data)

    def close(self) -> None:
        self.readyState = "closed"
        cb = self.handlers.get("close")
        if cb is not None:
            cb()


def main() -> int:
    fails: list = []

    print(f"\n{BOLD}state mode{OFF}\n")
    peer = MacPeer(protocol_version=1, state_mode=True)
    got: list = []
    connected: list = []
    peer.on_state_message = lambda op, payload: got.append((op, payload))
    peer.on_connected = lambda: connected.append(True)
    ch = FakeChannel()
    peer._on_datachannel(ch)
    check(fails, ch.sent == [], "no frame-mode hello goes out on open",
          f"something was sent on open: {ch.sent!r}")
    check(fails, connected == [True], "connected fires the moment the channel is open",
          f"on_connected fired {len(connected)} times")
    check(fails, peer.connected, "…and the property agrees without any hello",
          "peer.connected is False with an open channel")

    have = json.dumps({"type": "have", "versions": {}})
    ch.handlers["message"](have)
    check(fails, got == [(ws.TEXT, have.encode())],
          "an inbound text frame reaches on_state_message as ws.TEXT bytes",
          f"got {got!r}")
    ch.handlers["message"](b"\x01\x02abc")
    check(fails, got[-1] == (ws.BINARY, b"\x01\x02abc"),
          "an inbound binary frame reaches it as ws.BINARY",
          f"got {got[-1]!r}")
    # Neither of those is a frame-mode type — in frame mode both would have
    # been dropped, which is exactly the point.
    check(fails, peer.hello is None, "the frame-mode hello state is never touched",
          f"peer.hello = {peer.hello!r}")

    peer.on_state_message = lambda op, payload: (_ for _ in ()).throw(RuntimeError("boom"))
    ch.handlers["message"]("{}")
    check(fails, True, "a handler that raises does not kill the pump", "")

    check(fails, peer.send_bytes(b"\x00\x01") and ch.sent[-1] == b"\x00\x01",
          "send_bytes puts raw bytes on the channel",
          f"sent = {ch.sent!r}")
    ch.readyState = "closed"
    check(fails, not peer.send_bytes(b"x") and not peer.connected,
          "a closed channel: send_bytes is False, connected is False",
          "send_bytes/connected lied about a closed channel")

    print(f"\n{BOLD}frame mode, the default, is untouched{OFF}\n")
    peer2 = MacPeer(protocol_version=1)
    dropped: list = []
    peer2.on_state_message = lambda op, payload: dropped.append(payload)
    ch2 = FakeChannel()
    peer2._on_datachannel(ch2)
    hello = json.loads(ch2.sent[0]) if ch2.sent else None
    check(fails, hello == {"type": "hello", "role": "mac", "protocol_version": 1},
          "the frame-mode hello still goes out on open",
          f"sent on open: {ch2.sent!r}")
    check(fails, not peer2.connected, "…and connected waits for the phone's hello",
          "connected was True before any hello")
    ch2.handlers["message"](json.dumps({"type": "have", "versions": {}}))
    check(fails, dropped == [], "a state-protocol frame in frame mode never reaches the state hook",
          f"on_state_message got {dropped!r}")

    print(f"\n{BOLD}the control channel (state-sync T8){OFF}\n")
    peer3 = MacPeer(protocol_version=1, state_mode=True)
    inbound: list = []
    connects: list = []
    ctl_events: list = []
    peer3.on_state_message = lambda op, payload: inbound.append((op, payload))
    peer3.on_connected = lambda: connects.append(True)
    peer3.on_ctl = ctl_events.append
    bulk = FakeChannel()
    peer3._on_datachannel(bulk)
    check(fails, not peer3.send_ctl({"type": "pong"}),
          "send_ctl answers False before the phone opens one",
          "send_ctl claimed a channel that does not exist")

    ctl = FakeChannel("vori-ctl")
    peer3._on_datachannel(ctl)
    check(fails, ctl_events == [True] and connects == [True],
          "a second channel is the control channel, not a second connect",
          f"on_ctl={ctl_events!r} on_connected={connects!r}")
    check(fails, peer3.send_ctl({"type": "pong", "t": 1})
          and json.loads(ctl.sent[-1])["type"] == "pong" and bulk.sent == [],
          "a pong goes out on ctl and never touches bulk",
          f"ctl={ctl.sent!r} bulk={bulk.sent!r}")
    check(fails, peer3._channel is bulk,
          "…and the bulk channel is still the bulk channel",
          "the control channel replaced the bulk one")

    # The idle check reads `_last_inbound`, and a phone that pings on `ctl`
    # must not read as silent — REMOTE_PEER_IDLE_S would close a live peer.
    peer3._last_inbound = None
    ctl.handlers["message"](json.dumps({"type": "ping", "t": 1}))
    check(fails, peer3.idle_s is not None and inbound
          and json.loads(inbound[-1][1])["type"] == "ping",
          "a frame on ctl counts as the phone speaking, and reaches the server",
          f"idle_s={peer3.idle_s!r} inbound={inbound!r}")

    closed: list = []
    peer3.on_closed = lambda: closed.append(True)
    ctl.handlers["close"]()
    check(fails, closed == [] and ctl_events == [True, False]
          and not peer3.send_ctl({"type": "pong"}),
          "losing ctl is a fallback to bulk, never a dropped peer",
          f"on_closed={closed!r} on_ctl={ctl_events!r}")

    print(f"\n{BOLD}a channel close is survivable (state-sync T11){OFF}\n")
    import asyncio                                   # noqa: PLC0415
    from vori.config import CFG                      # noqa: PLC0415

    class FakePc:
        def __init__(self, state: str = "connected") -> None:
            self.connectionState = state

    async def _reopen_cases() -> None:
        was = CFG.REMOTE_CHANNEL_REOPEN_S
        CFG.REMOTE_CHANNEL_REOPEN_S = 0.2
        try:
            # A replacement inside the window: no close, ever, and the
            # audio hand-off is NOT re-run — the audio never stopped.
            peer = MacPeer(protocol_version=1, state_mode=True)
            peer._pc = FakePc()
            deaths, connects = [], []
            peer.on_closed = lambda: deaths.append(True)
            peer.on_connected = lambda: connects.append(True)
            first = FakeChannel()
            peer._on_datachannel(first)
            first.handlers["close"]()
            check(fails, deaths == [] and peer._reopen_deadline is not None,
                  "a channel close on a live peer starts a wait, not a drop",
                  f"on_closed={deaths!r}")
            second = FakeChannel()
            peer._on_datachannel(second)
            await asyncio.sleep(CFG.REMOTE_CHANNEL_REOPEN_S + 0.15)
            check(fails, deaths == [] and connects == [True]
                  and peer._channel is second and peer.send({"a": 1}),
                  "a replacement inside the window keeps the session and the "
                  "audio hand-off is not re-run",
                  f"on_closed={deaths!r} on_connected={connects!r}")

            # Nothing arrives: the old path runs, one window late.
            peer2 = MacPeer(protocol_version=1, state_mode=True)
            peer2._pc = FakePc()
            deaths2 = []
            peer2.on_closed = lambda: deaths2.append(True)
            ch = FakeChannel()
            peer2._on_datachannel(ch)
            ch.handlers["close"]()
            await asyncio.sleep(CFG.REMOTE_CHANNEL_REOPEN_S + 0.15)
            check(fails, deaths2 == [True],
                  "a window that lapses with no replacement is a drop",
                  f"on_closed={deaths2!r}")

            # ICE has already gone: no window at all.
            peer3 = MacPeer(protocol_version=1, state_mode=True)
            peer3._pc = FakePc("failed")
            deaths3 = []
            peer3.on_closed = lambda: deaths3.append(True)
            ch3 = FakeChannel()
            peer3._on_datachannel(ch3)
            ch3.handlers["close"]()
            check(fails, deaths3 == [True] and peer3._reopen_deadline is None,
                  "a channel close on a peer ICE gave up on is immediate",
                  f"on_closed={deaths3!r}")
        finally:
            CFG.REMOTE_CHANNEL_REOPEN_S = was

    asyncio.run(_reopen_cases())

    print(f"\n{BOLD}the Mac's own stuck-bulk detector (state-sync T13){OFF}\n")

    async def _stuck_reopen_cases() -> None:
        was = CFG.REMOTE_CHANNEL_REOPEN_S
        CFG.REMOTE_CHANNEL_REOPEN_S = 0.2
        try:
            # ctl_idle_s is CTL-specific — the whole reason it exists
            # separately from idle_s is that a wedged bulk stream must not
            # read as "the phone went quiet" while pings still arrive on
            # the other channel.
            peer = MacPeer(protocol_version=1, state_mode=True)
            peer._pc = FakePc()
            bulk = FakeChannel()
            peer._on_datachannel(bulk)
            check(fails, peer.ctl_idle_s is None,
                  "ctl_idle_s is None before the phone opens vori-ctl",
                  f"ctl_idle_s={peer.ctl_idle_s!r}")
            bulk.handlers["message"](json.dumps({"type": "ping", "t": 1}))
            check(fails, peer.ctl_idle_s is None and peer.idle_s is not None,
                  "a message on bulk updates idle_s but never ctl_idle_s",
                  f"ctl_idle_s={peer.ctl_idle_s!r} idle_s={peer.idle_s!r}")
            ctl = FakeChannel("vori-ctl")
            peer._on_datachannel(ctl)
            ctl.handlers["message"](json.dumps({"type": "ping", "t": 2}))
            check(fails, peer.ctl_idle_s is not None,
                  "…and a message on ctl sets ctl_idle_s",
                  f"ctl_idle_s={peer.ctl_idle_s!r}")

            # No channel at all: a no-op, never a crash.
            peer_none = MacPeer(protocol_version=1, state_mode=True)
            peer_none.reopen_bulk_channel()
            check(fails, True,
                  "reopen_bulk_channel with no bulk channel is a no-op", "")

            # A live peer: reopen_bulk_channel closes the CURRENT bulk
            # channel and that drives the SAME wait T11 already has — no
            # separate mechanism, no Mac-initiated createDataChannel.
            deaths: list = []
            peer2 = MacPeer(protocol_version=1, state_mode=True)
            peer2._pc = FakePc()
            peer2.on_closed = lambda: deaths.append(True)
            first = FakeChannel()
            peer2._on_datachannel(first)
            peer2.reopen_bulk_channel()
            check(fails, first.readyState == "closed",
                  "reopen_bulk_channel closes the Mac's own end of the bulk channel",
                  f"readyState={first.readyState!r}")
            check(fails, deaths == [] and peer2._reopen_deadline is not None,
                  "…which starts T11's reopen wait, not an immediate drop",
                  f"on_closed={deaths!r} reopen_deadline={peer2._reopen_deadline!r}")

            # The replacement comes from the PHONE's own T11 exchange
            # (PairGate's tryChannelReopen reacting to its channel dying) —
            # here just the hand-off: a replacement inside the window
            # keeps the peer, exactly as a self-inflicted ping-miss close
            # already does.
            second = FakeChannel()
            peer2._on_datachannel(second)
            await asyncio.sleep(CFG.REMOTE_CHANNEL_REOPEN_S + 0.15)
            check(fails, deaths == [] and peer2._channel is second,
                  "a replacement inside the window keeps the session, "
                  "through the same path as T11",
                  f"on_closed={deaths!r} channel_is_second={peer2._channel is second}")
        finally:
            CFG.REMOTE_CHANNEL_REOPEN_S = was

    asyncio.run(_stuck_reopen_cases())

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}one peer, two dialects, chosen once{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
