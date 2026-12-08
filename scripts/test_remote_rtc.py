#!/usr/bin/env python3
"""remote-build-plan.md remote/13: the Mac peer — answer, data channel, hello.

The whole Mac-side stack in one process, against the harnesses this repo
owns: `FakeServer` (remote/4) standing in for EC2, `FakePhone` (remote/12)
standing in for the browser, and the real `RemoteController` + `MacPeer`
between them. What the plan's Verify clause names, verbatim:

- pairing completes and the hellos cross — the phone holds the Mac's
  `hello`, the Mac holds the phone's, columns and capability recorded;
- a `text` message from the phone reaches the callback registered on the
  Mac's peer;
- a `session` message sent from the Mac arrives at the fake phone;
- a fake phone speaking `protocol_version: 99` gets the real
  `version_mismatch` error (wire §7 — a specific message, not the bland
  refusal) and a closed channel.

Everything here drives the controller exactly the way the session does —
`open()`, hooks, `off()` — never the loop internals directly.

Run:  uv run scripts/test_remote_rtc.py
"""
from __future__ import annotations

import asyncio
import os
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_phone import FakePhone  # noqa: E402
from fake_remote_server import FakeServer  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402

# This file's FakePhone speaks the frame dialect (a `hello`, never `have`) —
# pin it explicitly now that REMOTE_STATE_CLIENT defaults on
# (config.py). Without this the Mac would wait for a `have` that never
# arrives and every check below would time out.
CFG.REMOTE_STATE_CLIENT = False

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return cond


def wait_for(cond, timeout: float = 15.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return cond()


class PhoneLoop:
    """The phone's own thread + asyncio loop, alive across the whole test —
    `asyncio.run` would close the loop the peer connection lives on the
    moment `connect()` returned."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self.loop.run_forever, name="fake-phone", daemon=True)
        self._thread.start()

    def run(self, coro, timeout: float = 20.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call(self, fn, *args) -> None:
        self.loop.call_soon_threadsafe(fn, *args)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def test_happy_path(fails: list, base_url: str, secret_path: str) -> None:
    print(f"\n{BOLD}pairing completes, hellos cross, messages round-trip{OFF}\n")
    texts: list[str] = []
    connected_peers: list = []

    controller = RemoteController(
        base_url=base_url, secret_path=secret_path, offer_poll_s=0.2)

    def on_conn(peer) -> None:
        connected_peers.append(peer)
        peer.on("text", lambda msg: texts.append(msg.get("text", "")))

    controller.on_peer_connected = on_conn

    result = controller.open(2700)
    check(fails, result.ok, "the Mac registers a session",
          f"open() failed: {result.message}")

    phone = PhoneLoop()
    fp = FakePhone(base_url, columns=40)
    phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        answer_poll_interval_s=0.2, answer_giveup_s=15.0))

    check(fails, wait_for(lambda: connected_peers),
          "the data channel opened and the phone's hello passed the check",
          "the Mac never reported a connected peer")
    peer = connected_peers[0] if connected_peers else None

    check(fails,
          wait_for(lambda: any(m.get("type") == "hello" and m.get("role") == "mac"
                               for m in fp.received)),
          "the phone holds the Mac's hello (role: mac, version exchanged)",
          f"no Mac hello at the phone; received: {fp.received}")
    check(fails, peer is not None and peer.columns == 40,
          "the Mac recorded the phone's columns from its hello",
          f"peer.columns = {getattr(peer, 'columns', None)!r}, wanted 40")
    check(fails, peer is not None and peer.capability == {"display": True},
          "...and its capability",
          f"peer.capability = {getattr(peer, 'capability', None)!r}")
    check(fails, controller.status().startswith("remote is connected — "),
          "the lifecycle moved to CONNECTED on the hello, and status() "
          "reports the remaining time and expiry",
          f"status() read {controller.status()!r} after the handshake")
    check(fails, controller.indicator() == "connected",
          "...and the bar's field agrees",
          f"indicator() read {controller.indicator()!r}")

    phone.call(fp.send_text, "how's the migration going")
    check(fails, wait_for(lambda: texts == ["how's the migration going"]),
          "a text message from the phone reached the registered callback",
          f"texts = {texts}")

    sent = {"type": "session", "kind": "duration", "remaining_seconds": 100}
    controller._loop.call_soon_threadsafe(peer.send, sent)
    check(fails,
          wait_for(lambda: any(m.get("kind") == "duration"
                               and m.get("remaining_seconds") == 100
                               for m in fp.received)),
          "a session message from the Mac arrived at the fake phone",
          f"the duration message never arrived; received: {fp.received}")

    # `off()` returns as soon as the window is shut and the server has been
    # told. The peer itself is let go by `_session_loop`'s own `finally`,
    # on the remote thread, after `_off`'s `_kick_loop()` wakes it — so
    # "this controller is holding nothing" is a condition to wait for,
    # exactly like every other cross-thread fact in this file. Read the
    # instant `off()` returns it is a race the loop nearly always loses,
    # and `status()` is right to say "still holding a phone" until the
    # release lands: that string is the honest reading, not the bug.
    off = controller.off()
    released_after = time.monotonic()
    released = wait_for(lambda: controller.status() == "remote is off", 5.0)
    waited_ms = (time.monotonic() - released_after) * 1000
    check(fails, off.ok and released,
          f"off() ends the session cleanly with a peer attached — the peer "
          f"was released {waited_ms:.0f}ms after off() returned (timing-"
          f"dependent: this waits, it does not sample)",
          f"off() -> {off!r}; 5s after it returned status was still "
          f"{controller.status()!r}")
    controller.stop()
    phone.run(fp.close())
    phone.stop()


def test_extend_keeps_peer_connected(fails: list, base_url: str, secret_path: str) -> None:
    """The live-testing gap: `extend()` on a CONNECTED session
    must not tear down the live peer or force a re-pair — that's the whole
    point of it existing instead of just retrying `open()`."""
    print(f"\n{BOLD}extend() while connected leaves the peer exactly as attached{OFF}\n")
    connected_peers: list = []

    controller = RemoteController(
        base_url=base_url, secret_path=secret_path, offer_poll_s=0.2)
    controller.on_peer_connected = lambda peer: connected_peers.append(peer)

    result = controller.open(1800)
    check(fails, result.ok, "the Mac registers a session",
          f"open() failed: {result.message}")

    phone = PhoneLoop()
    fp = FakePhone(base_url, columns=40)
    phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        answer_poll_interval_s=0.2, answer_giveup_s=15.0))

    check(fails, wait_for(lambda: connected_peers),
          "the phone connects before we try to extend",
          "the Mac never reported a connected peer")
    peer = connected_peers[0]
    check(fails, peer.connected, "the peer is connected pre-extend",
          "the peer was never connected in the first place")

    extend_result = controller.extend(3600)
    check(fails, extend_result.ok, "extend() succeeds while CONNECTED",
          f"extend() failed: {extend_result.message}")

    # Give the loop a beat — if extend() were wired wrong (e.g. routed
    # through `_off`/`_open`) this is where a spurious teardown would show.
    time.sleep(0.5)
    check(fails, peer is connected_peers[0] and peer.connected,
          "the same peer object is still connected after extend() — no "
          "teardown, no re-pair, ever",
          "extend() dropped or replaced the live peer")
    check(fails, len(connected_peers) == 1,
          "on_peer_connected fired exactly once — extend() triggered no "
          "second handshake",
          f"on_peer_connected fired {len(connected_peers)} times")

    off = controller.off()
    check(fails, off.ok, "off() still ends the (now-extended) session cleanly",
          f"off() returned {off!r}")
    controller.stop()
    phone.run(fp.close())
    phone.stop()


def test_version_mismatch(fails: list, base_url: str, secret_path: str) -> None:
    print(f"\n{BOLD}a wrong protocol version gets the real error and a closed channel{OFF}\n")
    controller = RemoteController(
        base_url=base_url, secret_path=secret_path, offer_poll_s=0.2)
    result = controller.open(2700)
    check(fails, result.ok, "a fresh session opens",
          f"open() failed: {result.message}")

    phone = PhoneLoop()
    fp = FakePhone(base_url, protocol_version=99)
    phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        answer_poll_interval_s=0.2, answer_giveup_s=15.0))

    check(fails,
          wait_for(lambda: any(m.get("code") == "version_mismatch"
                               for m in fp.received)),
          "the phone received the version_mismatch error — a real message, "
          "not the bland refusal",
          f"no version_mismatch at the phone; received: {fp.received}")
    check(fails,
          wait_for(lambda: fp._dc is not None and fp._dc.readyState != "open"),
          "...and the channel was closed on it",
          f"the channel stayed {fp._dc.readyState if fp._dc else None!r}")
    check(fails, not controller.status().startswith("remote is connected"),
          "a mismatched phone never counts as connected",
          f"status() read {controller.status()!r} after a mismatched hello")

    controller.off()
    controller.stop()
    phone.run(fp.close())
    phone.stop()


def main() -> int:
    fails: list = []
    SECRET = "rtc-test-secret"
    with tempfile.TemporaryDirectory() as td:
        secret_path = _write_secret(td, SECRET)
        with FakeServer(secret=SECRET).start() as srv:
            test_happy_path(fails, srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            test_extend_keeps_peer_connected(fails, srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            test_version_mismatch(fails, srv.base_url, secret_path)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the Mac peer answers, shakes hands, and holds the version line{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
