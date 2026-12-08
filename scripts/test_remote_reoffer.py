#!/usr/bin/env python3
"""A phone that rebuilt its side gets answered — it does not wait for ours.
The drops, reconciled against the signalling server's own log, came down to two
clocks the Mac had never been made to notice were racing:

  - The phone tore its peer connection down and posted a fresh offer 28.8 s
    and 28.1 s BEFORE the Mac's data channel closed. The Mac would not even
    LOOK at that offer, because `_session_loop` polled only when it held no
    peer — and its peer takes aioice's consent freshness to die,
    CONSENT_INTERVAL(5) x CONSENT_FAILURES(6), measured at 29.8 s and 29.1 s.
  - The phone's `pollAnswer` budget is 30 attempts at 1 s.

Thirty against thirty. The first reconnect was answered on its thirtieth and
final poll; the second was answered 13 s after the phone had stopped
listening, and the session never came back. This file holds the two changes
that take the Mac out of that race:

  1. AN OFFER PREEMPTS. A fresh offer while a peer is attached means the
     paired device rebuilt — the Mac drops its own peer and answers, within
     a poll cadence rather than within half a minute.
  2. SILENCE IS A SIGNAL. A state-dialect phone pings every 10 s, so the Mac
     can notice a dead one long before consent freshness does. Frame-dialect
     phones have no heartbeat and are never subject to the deadline.
  3. A CONNECTION STILL COMING UP IS NEVER KILLED — `idle_s` is None until
     the phone's first frame, and None is not "quiet".

Run:  uv run scripts/test_remote_reoffer.py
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
from vori.remote import log as remote_log  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402
from vori.state import fixtures, runtime, schema  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return bool(cond)


def wait_for(cond, timeout: float = 15.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


class PhoneLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever,
                         name="fake-phone", daemon=True).start()

    def run(self, coro, timeout: float = 30.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call(self, fn, *args) -> None:
        self.loop.call_soon_threadsafe(fn, *args)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


class StatePhone(FakePhone):
    """vori-web's dialect: nothing on open."""

    def send_hello(self) -> None:
        pass


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def _state_server() -> StateServer:
    CFG.STATE_STORE = True
    runtime.reset()
    rt = runtime.get()
    writers = {name: rt.claim(name) for name in schema.SLICES}
    for name, make in fixtures.ALL.items():
        data = schema.to_json(make())
        data.pop("schema_version", None)
        writers[name].update(lambda d, _d=data: d.update(_d))
    return StateServer(rt, Relay(rt), port=0)


def _events(what: str) -> list[dict]:
    return [r for r in remote_log.read() if r.get("event") == what]


def main() -> int:
    SECRET = "reoffer-secret"
    CFG.REMOTE_STATE_CLIENT = True
    phone = PhoneLoop()

    with tempfile.TemporaryDirectory() as td:
        # A log of our own: `_path()` honours VORI_REMOTE_LOG_PATH as "named
        # on purpose", so these rows never touch the user's session's file.
        os.environ["VORI_REMOTE_LOG_PATH"] = "1"
        CFG.REMOTE_LOG = True
        CFG.REMOTE_LOG_PATH = os.path.join(td, "remote-log.jsonl")
        secret_path = _write_secret(td, SECRET)

        with FakeServer(secret=SECRET).start() as fake:
            print(f"\n{BOLD}1. a fresh offer preempts the peer we still hold{OFF}\n")
            CFG.REMOTE_OFFER_PREEMPTS = True
            CFG.REMOTE_PEER_IDLE_S = 0.0        # off for this half
            connected: list = []
            closed: list = []
            controller = RemoteController(
                base_url=fake.base_url, secret_path=secret_path,
                offer_poll_s=0.2)
            controller.state_server = _state_server()
            controller.on_peer_connected = lambda p: connected.append(p)
            controller.on_peer_closed = lambda p: closed.append(p)
            opened = controller.open(2700)
            check(opened.ok, "the Mac registers a session",
                  f"open() failed: {opened.message}")

            first = StatePhone(fake.base_url)
            phone.run(first.connect(
                token=opened.pairing.token, passcode=opened.pairing.passcode,
                answer_poll_interval_s=0.2, answer_giveup_s=15.0))
            check(wait_for(lambda: len(connected) == 1),
                  "the first phone is connected",
                  "the Mac never reported the first peer connected")
            credential = first._credential      # what a reload would reuse

            # The phone tore down and rebuilt — a NEW peer connection, the
            # same credential. The Mac's old peer is still fully attached and
            # will stay that way for ~30 s of consent freshness.
            before = time.monotonic()
            second = StatePhone(fake.base_url)
            answered = True
            try:
                phone.run(second.connect(
                    credential=credential, answer_poll_interval_s=0.2,
                    # deliberately shorter than the ~30 s the Mac's own peer
                    # takes to die: passing this by waiting it out is not
                    # passing it.
                    answer_giveup_s=8.0), timeout=25.0)
            except Exception as e:              # noqa: BLE001
                answered = False
                print(f"      (reconnect raised: {e})")
            took = time.monotonic() - before
            check(answered and wait_for(lambda: len(connected) == 2, 10.0),
                  f"the Mac answered the rebuilt phone in {took:.1f}s, while "
                  f"still holding a peer it had no evidence was dead",
                  "the rebuilt phone was never answered — the Mac is back to "
                  "waiting out its own consent freshness")
            check(bool(closed), "…and the superseded peer was closed",
                  "the old peer was never closed — two live peers")
            check(bool(_events("peer_superseded")),
                  "…and said so in the remote log",
                  "no peer_superseded row: the next investigation cannot see "
                  "this happening")
            # And the row says how long that peer had been alive, which is the
            # one number that tells a rebuild landing on a LIVE peer apart
            # from one landing on a handshake still in progress — the storm was
            # ten of the second kind, and `idle_s` is null for every one of
            # them because a peer that has not spoken has no idle time.
            # Diagnostic only, so this asserts the field is there and is a sane
            # duration, not a particular value.
            superseded = _events("peer_superseded")[-1]
            age = superseded.get("age_s")
            check(isinstance(age, (int, float)) and age >= 0.0,
                  f"…with how old that peer was (age_s={age!r}), so the next "
                  f"one is not reconstructed by subtracting timestamps",
                  f"the peer_superseded row carries no usable age_s "
                  f"({superseded!r}) — a superseded peer's age is still "
                  f"unrecorded")
            controller.off()
            phone.run(second.close())
            phone.run(first.close())

            print(f"\n{BOLD}2. a phone that stops speaking is noticed{OFF}\n")
            CFG.REMOTE_PEER_IDLE_S = 1.5
            connected2: list = []
            closed2: list = []
            controller2 = RemoteController(
                base_url=fake.base_url, secret_path=secret_path,
                offer_poll_s=0.2)
            controller2.state_server = _state_server()
            controller2.on_peer_connected = lambda p: connected2.append(p)
            controller2.on_peer_closed = lambda p: closed2.append(p)
            opened2 = controller2.open(2700)
            third = StatePhone(fake.base_url)
            phone.run(third.connect(
                token=opened2.pairing.token,
                passcode=opened2.pairing.passcode,
                answer_poll_interval_s=0.2, answer_giveup_s=15.0))
            check(wait_for(lambda: len(connected2) == 1),
                  "a phone is connected", "no peer connected")

            # Nothing said yet: `idle_s` is None, and None is not quiet.
            time.sleep(CFG.REMOTE_PEER_IDLE_S + 1.0)
            check(not closed2,
                  "a peer that has never spoken is not killed for being quiet",
                  "a silent-but-new peer was closed — a connection still "
                  "coming up would be torn down under load")

            # One frame arms it; then silence.
            phone.call(third.send, {"type": "ping", "t": 1})
            check(wait_for(lambda: bool(closed2),
                           CFG.REMOTE_PEER_IDLE_S + 6.0),
                  f"…but one that HAS spoken and then goes quiet is closed "
                  f"inside {CFG.REMOTE_PEER_IDLE_S:g}s + a poll cadence",
                  "a peer that stopped speaking was never closed — the mic "
                  "and speaker stay pointed at it for ~30 s")
            check(bool(_events("peer_idle_timeout")),
                  "…with the idle row in the log",
                  "no peer_idle_timeout row")
            controller2.off()
            phone.run(third.close())

    phone.stop()
    print()
    if _fails:
        print(f"{RED}{len(_fails)} failed{OFF}")
        for f in _fails:
            print(f"  - {f}")
        return 1
    print(f"{GREEN}all passed{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
