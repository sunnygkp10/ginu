#!/usr/bin/env python3
"""A peer that reaches WebRTC-connected but never completes the
application handshake must explain itself, not just fall off the
unclaimed timeout as a bare `"reason": "unclaimed_timeout"` row.
This was the actual shape of the live pairing failure: `rtc.py`
answered the phone's offer, the data channel opened (`peer_state` went
`connecting` -> `connected`), and then nothing — no `peer_connected`, no
`lifecycle` leaving WAITING — until the 120s unclaimed timeout killed the
session. Reconstructing that took cross-referencing two separate log
events by hand. `controller.py`'s session loop now recognises the
combination itself (ENDING, reason `unclaimed_timeout`, a peer object
still attached) and writes one `handshake_incomplete` row naming the
transport state, the channel state, the dialect, and whether a hello ever
arrived.

Forced to the frame dialect on purpose (`CFG.REMOTE_STATE_CLIENT = False`):
in the state dialect `on_connected` fires the moment the channel opens
(remote-web-ui R1 — there is no further handshake to get stuck on), so a
silent phone can only produce this failure shape in frame mode today. The
diagnostic itself is dialect-agnostic — it fires off the lifecycle/peer
combination, not the dialect — this is just where it is exercisable.

Does NOT touch `UNCLAIMED_TIMEOUT_S` (120s in production, `lifecycle.py`)
— `RemoteLifecycle` takes a shorter one here exactly the way every other
test that needs to wait out a real deadline already does.

Run:  uv run scripts/test_remote_handshake_diagnosis.py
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
from vori.remote import log as rlog  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402
from vori.remote.lifecycle import RemoteLifecycle  # noqa: E402

CFG.REMOTE_STATE_CLIENT = False  # see the module docstring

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
    """The phone's own thread + asyncio loop, alive across the whole
    test — same shape as test_remote_rtc.py's."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self.loop.run_forever, name="fake-phone", daemon=True)
        self._thread.start()

    def run(self, coro, timeout: float = 20.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


class SilentPhone(FakePhone):
    """Completes pairing and the whole WebRTC exchange — offer, answer,
    ICE, the data channel opens — then sends nothing at all. Neither a
    frame-mode `hello` nor a state-mode `have`: the shape a dialect
    mismatch, or any handshake bug, produces at the wire."""

    def send_hello(self) -> None:
        pass


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def main() -> int:
    fails: list = []
    SECRET = "stuck-handshake-secret"
    with tempfile.TemporaryDirectory() as td:
        secret_path = _write_secret(td, SECRET)
        log_path = os.path.join(td, "remote-log.jsonl")
        os.environ["VORI_REMOTE_LOG_PATH"] = log_path
        was_path, was_on = CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG
        CFG.REMOTE_LOG_PATH = log_path
        CFG.REMOTE_LOG = True
        try:
            with FakeServer(secret=SECRET).start() as srv:
                print(f"\n{BOLD}a stuck handshake explains itself, not a bare timeout{OFF}\n")

                # Short enough to actually wait out in a test; the real
                # 120s constant (lifecycle.py) is untouched.
                lifecycle = RemoteLifecycle(unclaimed_timeout_s=1.0)
                controller = RemoteController(
                    base_url=srv.base_url, secret_path=secret_path,
                    offer_poll_s=0.1, lifecycle=lifecycle)
                connected: list = []
                controller.on_peer_connected = lambda peer: connected.append(peer)

                result = controller.open(60)
                check(fails, result.ok, "the Mac registers a session",
                      f"open() failed: {result.message}")

                phone = PhoneLoop()
                fp = SilentPhone(srv.base_url)
                phone.run(fp.connect(
                    token=result.pairing.token, passcode=result.pairing.passcode,
                    answer_poll_interval_s=0.1, answer_giveup_s=15.0))

                check(fails, wait_for(lambda: fp._dc_open.is_set()),
                      "the WebRTC layer connects — offer, answer, ICE, the data channel opens",
                      "the fake phone's data channel never opened")
                check(fails, not connected,
                      "…but nothing was ever sent on it, so on_connected never fires",
                      "the Mac reported a connected peer despite total silence")

                check(fails, wait_for(lambda: controller.status() == "remote is off", timeout=5.0),
                      "the unclaimed timeout still ends the session — unchanged, "
                      "just shorter here than production's 120s",
                      f"status() read {controller.status()!r} after the timeout")

                rows = rlog.read(log_path)
                stuck = [r for r in rows if r.get("event") == "handshake_incomplete"]
                check(fails, len(stuck) == 1,
                      "exactly one 'handshake_incomplete' row explains the stuck peer",
                      f"handshake_incomplete rows: {stuck}")
                if stuck:
                    row = stuck[0]
                    check(fails, row.get("transport_state") == "connected",
                          "…and it says the WebRTC transport itself DID connect",
                          f"transport_state = {row.get('transport_state')!r}")
                    check(fails, row.get("hello_received") is False,
                          "…while no hello ever arrived at the app layer",
                          f"hello_received = {row.get('hello_received')!r}")
                    check(fails, row.get("dialect") == "frame",
                          "…and it names the dialect the Mac was speaking",
                          f"dialect = {row.get('dialect')!r}")

                bare = [r for r in rows if r.get("event") == "lifecycle"
                        and r.get("reason") == "unclaimed_timeout"]
                ending = [r for r in bare if r.get("state") == "ending"]
                off = [r for r in bare if r.get("state") == "off"]
                check(fails, len(ending) == 1 and ending[0].get("peer") is True,
                      "the ordinary lifecycle row is still there too — this adds "
                      "evidence, it doesn't replace it",
                      f"ENDING rows with reason=unclaimed_timeout: {bare}")
                # 4: the session loop
                # breaks on ENDING and never re-reads the state, so until
                # `_finish_end` wrote this row itself the end of an unclaimed
                # session was visible only as the transition INTO ending —
                # OFF was never recorded at all.
                check(fails, len(off) == 1,
                      "…and the OFF transition is recorded now too, not just "
                      "the way in",
                      f"OFF rows with reason=unclaimed_timeout: {off}")

                controller.stop()
                phone.run(fp.close())
                phone.stop()
        finally:
            CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG = was_path, was_on
            os.environ.pop("VORI_REMOTE_LOG_PATH", None)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}a stuck peer names itself instead of falling off a bare timeout{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
