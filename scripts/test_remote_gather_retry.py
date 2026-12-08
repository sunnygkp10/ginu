#!/usr/bin/env python3
"""A zero-reflexive answer is retried before it is handed to a phone.

`rtc.py`'s `answer()` used to log `answer_no_reflexive` and return the
doomed SDP anyway the moment `trim_unreachable_candidates` counted zero
srflx/relay candidates — even though the module's own header comment says
that shape is exactly the one a phone off the LAN can never reach (no
IPv4 peer to name in its TURN CreatePermission). Since gathering zero
reflexive candidates is sometimes a transient hiccup rather than a wedged
TURN credential, `answer()` now rebuilds the RTCPeerConnection and tries
again, up to `MacPeer._GATHER_RETRIES` extra times, keeping the first
attempt that comes back with one.

Driven by a fake peer connection, not real network or a real TURN server:
`RTCPeerConnection` inside `vori.remote.rtc` is swapped for `_FakePC`,
which hands back a scripted SDP per attempt from a queue built by the
test. This exercises the retry/give-up logic in isolation from whatever a
real STUN/TURN round trip would need.

Run:  uv run scripts/test_remote_gather_retry.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.remote import log as rlog  # noqa: E402
from vori.remote import rtc  # noqa: E402
from vori.remote.rtc import MacPeer  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return bool(cond)


# A minimal offer with no candidates of its own — every case here turns
# on the answer's own candidate types, not on LAN membership.
OFFER_SDP = "\r\n".join([
    "v=0",
    "m=audio 9 UDP/TLS/RTP/SAVPF 111",
    "",
])


def _answer_sdp(*, reflexive: bool) -> str:
    """A one-candidate answer: a plain public host address, plus a srflx
    sibling when `reflexive` is True. Neither IPv6 nor private-v4, so
    `trim_unreachable_candidates` neither drops anything nor hits its
    fallback path — the only thing under test is the `reflexive` tally."""
    lines = [
        "v=0",
        "m=audio 51001 UDP/TLS/RTP/SAVPF 111",
        "a=candidate:1 1 udp 2130706431 203.0.113.4 51001 typ host",
    ]
    if reflexive:
        lines.append(
            "a=candidate:2 1 udp 1694498815 203.0.113.4 51002 typ srflx "
            "raddr 203.0.113.4 rport 51001")
    lines += ["a=end-of-candidates", ""]
    return "\r\n".join(lines)


NO_REFLEXIVE = _answer_sdp(reflexive=False)
HAS_REFLEXIVE = _answer_sdp(reflexive=True)


class _FakeLocalDescription:
    def __init__(self, sdp: str) -> None:
        self.sdp = sdp


class _FakePC:
    """Stands in for `aiortc.RTCPeerConnection`. Each instance is built
    with the SDP it will hand back — set by `_FakePCFactory` from a
    queue the test controls, one entry per attempt `answer()` makes."""

    instances: list["_FakePC"] = []

    def __init__(self, sdp: str, *, configuration=None) -> None:
        self._sdp = sdp
        self.iceGatheringState = "new"
        self.localDescription: _FakeLocalDescription | None = None
        self.closed = False
        _FakePC.instances.append(self)

    def on(self, event: str, cb) -> None:  # pragma: no cover - unused hook
        pass

    def addTrack(self, track) -> None:  # pragma: no cover - unused here
        pass

    async def setRemoteDescription(self, desc) -> None:
        pass

    async def createAnswer(self):
        return object()

    async def setLocalDescription(self, desc) -> None:
        self.iceGatheringState = "complete"
        self.localDescription = _FakeLocalDescription(self._sdp)

    async def close(self) -> None:
        self.closed = True


class _FakePCFactory:
    """`rtc.RTCPeerConnection` replacement: pops the next scripted SDP off
    a queue and hands back a `_FakePC` for it. One call per attempt,
    including the very first one made inside `MacPeer.__init__`."""

    def __init__(self, sdps: list[str]) -> None:
        self._queue = list(sdps)

    def __call__(self, *, configuration=None) -> _FakePC:
        sdp = self._queue.pop(0) if self._queue else NO_REFLEXIVE
        return _FakePC(sdp, configuration=configuration)


def _run_answer(sdps: list[str]) -> str:
    """Build a MacPeer against a scripted sequence of gather outcomes and
    return the SDP `answer()` settled on. `_FakePC.instances` records
    every peer connection built along the way, for the retry-count checks."""
    _FakePC.instances = []
    factory = _FakePCFactory(sdps)
    original = rtc.RTCPeerConnection
    rtc.RTCPeerConnection = factory
    try:
        peer = MacPeer(protocol_version=1,
                       turn={"urls": ["turn:example.invalid"],
                             "username": "u", "password": "p"})
        return asyncio.run(peer.answer(OFFER_SDP))
    finally:
        rtc.RTCPeerConnection = original


def _events(log_path: str, name: str) -> list[dict]:
    return [r for r in rlog.read(log_path) if r.get("event") == name]


def _with_log(fn) -> None:
    """Each test gets its own log file — sharing one across tests would
    let an earlier test's rows leak into a later test's assertions."""
    with tempfile.TemporaryDirectory() as td:
        log_path = os.path.join(td, "remote-log.jsonl")
        os.environ["VORI_REMOTE_LOG_PATH"] = log_path
        was_path, was_on, was_incognito = (
            CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG, CFG.INCOGNITO)
        CFG.REMOTE_LOG_PATH = log_path
        CFG.REMOTE_LOG = True
        CFG.INCOGNITO = False
        try:
            fn(log_path)
        finally:
            CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG, CFG.INCOGNITO = (
                was_path, was_on, was_incognito)
            os.environ.pop("VORI_REMOTE_LOG_PATH", None)


def test_recovers_after_one_retry(log_path: str) -> None:
    print(f"{BOLD}A zero-reflexive first attempt is retried, and the "
          f"recovered answer is the one returned{OFF}")
    sdp = _run_answer([NO_REFLEXIVE, HAS_REFLEXIVE])

    check("typ srflx" in sdp,
          "the SDP handed back is the second attempt's — the one with a "
          "reflexive candidate a phone off the LAN can actually use",
          f"the doomed first attempt was returned instead: {sdp!r}")
    check(len(_FakePC.instances) == 2,
          "exactly one retry ran — a rebuilt pc for attempt 2, then it "
          "stopped because that one succeeded",
          f"expected 2 peer connections built, got {len(_FakePC.instances)}")
    check(_FakePC.instances[0].closed,
          "the doomed first pc was torn down, not left running",
          "the stale first attempt's peer connection was never closed")

    recovered = _events(log_path, "answer_gather_recovered")
    check(len(recovered) == 1 and recovered[0].get("attempt") == 2,
          "the log names the recovery and which attempt it landed on",
          f"answer_gather_recovered rows: {recovered}")
    no_reflexive = _events(log_path, "answer_no_reflexive")
    check(not no_reflexive,
          "…and the give-up row does NOT fire, since this attempt was "
          "read as a distinguishing pair with recovery — recovering "
          "means it isn't a give-up",
          f"answer_no_reflexive fired despite recovering: {no_reflexive}")


def test_gives_up_after_bounded_attempts(log_path: str) -> None:
    print(f"\n{BOLD}Every attempt failing gives up, bounded, and says so{OFF}")
    total = MacPeer._GATHER_RETRIES + 1
    sdp = _run_answer([NO_REFLEXIVE] * total)

    check(len(_FakePC.instances) == total,
          f"the retry loop stopped at {total} attempts, not fewer and "
          f"not unboundedly more — a wedged TURN credential must not "
          f"hold a phone waiting",
          f"expected {total} peer connections built, got "
          f"{len(_FakePC.instances)}")
    check("typ srflx" not in sdp,
          "the last (still doomed) SDP is what gets returned — there is "
          "nothing better to fall back to",
          f"an unexpected reflexive candidate ended up in the answer: {sdp!r}")

    no_reflexive = _events(log_path, "answer_no_reflexive")
    check(len(no_reflexive) == 1 and no_reflexive[0].get("attempts") == total,
          "the give-up row fires with the attempt count, so \"failed "
          "every time\" reads straight off this one row",
          f"answer_no_reflexive rows: {no_reflexive}")
    recovered = _events(log_path, "answer_gather_recovered")
    check(not recovered,
          "…and no recovery row exists to contradict it",
          f"answer_gather_recovered fired despite never recovering: {recovered}")


def test_ordinary_case_makes_one_attempt(log_path: str) -> None:
    print(f"\n{BOLD}A first attempt that already has a reflexive "
          f"candidate never retries{OFF}")
    sdp = _run_answer([HAS_REFLEXIVE])

    check(len(_FakePC.instances) == 1,
          "exactly one peer connection was built — no retry cost paid "
          "on the common path",
          f"expected 1 peer connection built, got {len(_FakePC.instances)}")
    check("typ srflx" in sdp,
          "the reflexive candidate from the only attempt made it into "
          "the returned answer",
          f"the reflexive candidate is missing: {sdp!r}")

    check(not _events(log_path, "answer_gather_recovered"),
          "no recovery row — there was nothing to recover from",
          "answer_gather_recovered fired on the ordinary path")
    check(not _events(log_path, "answer_no_reflexive"),
          "no give-up row — the first attempt already succeeded",
          "answer_no_reflexive fired despite the first attempt succeeding")


def main() -> int:
    _with_log(test_recovers_after_one_retry)
    _with_log(test_gives_up_after_bounded_attempts)
    _with_log(test_ordinary_case_makes_one_attempt)

    print(f"\n{BOLD}summary{OFF}")
    if _fails:
        print()
        for f in _fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}a doomed gather is retried, bounded, and the log "
          f"tells the two outcomes apart{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
