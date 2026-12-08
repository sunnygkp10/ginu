#!/usr/bin/env python3
"""B2 of the remote audio starvation analysis: `peer_backlog` used to carry
SCTP internals only, and its own docstring says it decides nothing — the
Mac had no way to see an RTP packet actually get lost. This is the one
thing B2 adds: `RTCPeerConnection.getStats()`'s `outbound-rtp.packetsSent`
and `remote-inbound-rtp.packetsLost`/`fractionLost` land in the same row.

A fake `RTCPeerConnection` whose `getStats()` is a real coroutine, so the
fire-and-forget scheduling in `RemoteController._refresh_rtp_loss` runs for
real rather than being asserted by inspection. Diagnostic only — this does
not exercise B1's pacing, `scripts/test_remote_sender.py` does that.

Run:  python scripts/test_remote_rtp_loss.py
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.remote import log as rlog  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
FAILS: list[str] = []


def check(cond: bool, good: str, wrong: str) -> None:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        FAILS.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")


class _Stat:
    def __init__(self, **kw) -> None:
        self.__dict__.update(kw)


class FakePC:
    """Stands in for `aiortc.RTCPeerConnection`: `getStats()` really is a
    coroutine here, the same shape `_refresh_rtp_loss` awaits in
    production — aiortc's own `RTCRtpSender.getStats()` merges
    `outbound-rtp` (from what it sent) with `remote-inbound-rtp` (from the
    phone's RTCP receiver reports) into one report, keyed by id."""

    def __init__(self, packets_sent: int, packets_lost: int,
                 fraction_lost: float) -> None:
        self._packets_sent = packets_sent
        self._packets_lost = packets_lost
        self._fraction_lost = fraction_lost

    async def getStats(self) -> dict:
        return {
            "outbound-rtp_1": _Stat(type="outbound-rtp", kind="audio",
                                    packetsSent=self._packets_sent),
            "remote-inbound-rtp_1": _Stat(
                type="remote-inbound-rtp", kind="audio",
                packetsLost=self._packets_lost,
                fractionLost=self._fraction_lost),
        }


class FakePeer:
    def __init__(self, pc, remote_sender=None) -> None:
        self._pc = pc
        self._channel = None
        self.channel_state = "open"
        # design §3.4, build L8: duck-typed the same way
        # `vori/state/server.py` attaches the real thing — `None` is
        # exactly what a frame-dialect peer looks like here.
        self.remote_sender = remote_sender


class FakeSender:
    """Stands in for `PeerSender`: only `note_rtp_loss` is under test
    here, so this records what it was called with and nothing else."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    def note_rtp_loss(self, fraction: float) -> None:
        self.calls.append(fraction)


def _bare_controller() -> RemoteController:
    """`_log_peer_backlog`/`_refresh_rtp_loss` touch four attributes and
    nothing from `__init__` — a real controller needs a base URL, a
    secret file and a executor thread that this test has no use for."""
    controller = RemoteController.__new__(RemoteController)
    controller._rtp_loss = {}
    controller._rtp_loss_pending = False
    controller._rtp_loss_prev = {}
    controller._backlog_logged_at = 0.0
    return controller


def main() -> int:
    print(f"\n{BOLD}B2: the Mac's own RTP loss lands in peer_backlog{OFF}\n")

    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "remote-log.jsonl")
        was_path, was_on = CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG
        CFG.REMOTE_LOG_PATH = path
        CFG.REMOTE_LOG = True
        os.environ["VORI_REMOTE_LOG_PATH"] = path
        try:
            async def run() -> None:
                controller = _bare_controller()
                peer = FakePeer(FakePC(packets_sent=500, packets_lost=37,
                                       fraction_lost=0.074))

                # First row: the fetch has only just been scheduled, not
                # resolved — this row is expected to carry no loss figures.
                controller._log_peer_backlog(peer)
                await asyncio.sleep(0)
                await asyncio.sleep(0)   # let the scheduled fetch resolve

                # Second row, past the 1 Hz throttle: the cache filled by
                # the first row's fetch is what this one reads back.
                controller._backlog_logged_at = 0.0
                controller._log_peer_backlog(peer)

            asyncio.run(run())

            rows = [r for r in rlog.read(path) if r.get("event") == "peer_backlog"]
            check(len(rows) == 2,
                  "two peer_backlog rows were written",
                  f"expected 2 peer_backlog rows, got {len(rows)}: {rows!r}")
            first = rows[0] if rows else {}
            last = rows[-1] if rows else {}
            check("packets_sent" in first and first.get("packets_sent") is None,
                  "the first row (fetch still in flight) carries no loss "
                  "figures rather than blocking on them",
                  f"the first row was {first!r}")
            check(last.get("packets_sent") == 500
                  and last.get("packets_lost") == 37
                  and abs(last.get("fraction_lost", -1) - 0.074) < 1e-6,
                  "packets_sent/packets_lost/fraction_lost from "
                  "getStats() land in the next row",
                  f"the second row was {last!r}")
        finally:
            CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG = was_path, was_on
            os.environ.pop("VORI_REMOTE_LOG_PATH", None)

    print(f"\n{BOLD}build L8: Δpackets_lost/Δpackets_sent, not the "
          f"cumulative fraction, reaches the sender{OFF}\n")

    async def run_delta() -> None:
        controller = _bare_controller()
        sender = FakeSender()
        peer = FakePeer(FakePC(packets_sent=500, packets_lost=10,
                                fraction_lost=0.02), remote_sender=sender)

        # First sample: nothing to diff against yet, so nothing is sent —
        # a lone cumulative fraction (10/500) would be a stale audio leg's
        # entire history graded as this tick's loss.
        controller._refresh_rtp_loss(peer)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        check(sender.calls == [],
              "the first RTP sample has nothing to diff against, and "
              "calls the sender with nothing",
              f"expected no calls yet, got {sender.calls!r}")

        # Second sample: 40 more packets sent, 4 more lost THIS TICK —
        # Δlost/Δsent = 4/40 = 0.1, not 14/540 ≈ 0.026 (the cumulative
        # figure `_rtp_loss` itself still carries for `peer_backlog`).
        peer._pc._packets_sent = 540
        peer._pc._packets_lost = 14
        controller._rtp_loss_pending = False
        controller._refresh_rtp_loss(peer)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        check(len(sender.calls) == 1 and abs(sender.calls[0] - 0.1) < 1e-9,
              "the delta since the last tick — not the cumulative "
              "fraction — is what reaches the sender (0.1, not ~0.026)",
              f"got {sender.calls!r}")

        # Third sample: `packets_sent` did not move (no audio this tick) —
        # no division by zero, and no call at all, nothing new to grade.
        controller._rtp_loss_pending = False
        controller._refresh_rtp_loss(peer)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        check(len(sender.calls) == 1,
              "a tick with no new packets sent adds no call — Δsent≤0 is "
              "left alone rather than raising or reporting a fake 0 %",
              f"got {sender.calls!r}")

    asyncio.run(run_delta())

    n = 6
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — {RED}{len(FAILS)} FAILED{OFF}" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
