#!/usr/bin/env python3
"""pairpad brief: the browser scratchpad now shows a pairing card built
straight from `RemoteController.pairing_display()` — the same call
`vori/session.py`'s status loop already re-sends, unconditionally, every
tick, as the browser-only `pairing` STREAM (never a slice, never replayed
to a late `hello` — decision 0026, ruling 3). Settings -> Connections has
read that stream this way for a while; the scratchpad occupant
(vori-web/src/scratchpad/occupant.ts's `pairingOccupant`) is a second,
purely client-side reader of the exact same value, so what needs proving
here is the *source*, not new session wiring:

  1. `pairing_display()` carries url+passcode while WAITING — the card
     appears the instant `open()` succeeds.
  2. It goes back to None the moment the lifecycle moves to CONNECTED —
     the card clears on connect, matching Connections.tsx's existing
     vanish exactly (no separate close path to keep in sync).
  3. It goes back to None once the unclaimed window times out, with no
     phone ever attaching — the card clears on timeout too.
  4. `OpenResult.message` — the only field `session._remote_verb` ever
     reads, i.e. what a spoken "open remote" hands back into the model's
     own turn — never contains the passcode or the token that `.pairing`
     carries alongside it. This is the hard constraint the scratchpad
     push must never cross; it doesn't touch this module at all, so what
     matters is that the boundary already tested in
     test_remote_controller.py still holds.

Connect and timeout are driven directly against the lifecycle instance
`RemoteController` was constructed with (the injectable `lifecycle=` seam
its own docstring names for exactly this — "a test that wants a specific
... should not have to monkeypatch"), rather than a real WebRTC peer:
`lifecycle.connect(now)` is the identical call `_wire_peer`'s `connected()`
closure makes off a live peer, so driving it here proves the same
transition without standing up aiortc.

Run:  uv run scripts/test_remote_pairing_display.py
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_remote_server import FakeServer  # noqa: E402

from vori.remote.controller import RemoteController  # noqa: E402
from vori.remote.lifecycle import RemoteLifecycle  # noqa: E402

GREEN, RED, DIM, BOLD, OFF = (
    "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m")


def ok(msg: str) -> None:
    print(f"  {GREEN}✓{OFF} {msg}")


def bad(fails: list, msg: str) -> None:
    fails.append(msg)
    print(f"  {RED}✗{OFF} {msg}")


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        ok(good)
    else:
        bad(fails, wrong)
    return cond


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def test_card_appears_on_open_and_clears_on_connect(fails: list) -> None:
    print(f"\n{BOLD}pairing_display(): appears WAITING, clears CONNECTED{OFF}\n")
    SECRET = "pairing-display-test-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        now = [0.0]
        lifecycle = RemoteLifecycle()
        controller = RemoteController(
            base_url=srv.base_url, secret_path=secret_path,
            now=lambda: now[0], lifecycle=lifecycle)

        check(fails, controller.pairing_display() is None,
              "nothing to show before anything opens",
              f"pairing_display() was {controller.pairing_display()!r} before open()")

        result = controller.open(1800)
        check(fails, result.ok and result.pairing is not None,
              "open() succeeds", f"open() returned {result!r}")

        display = controller.pairing_display()
        check(fails, display is not None
              and display["passcode"] == result.pairing.passcode
              and result.pairing.token in display["url"],
              "the card appears immediately with the same url/passcode "
              "open() itself just minted",
              f"pairing_display() after open() was {display!r}, expected "
              f"a match for passcode {result.pairing.passcode!r} and "
              f"token {result.pairing.token!r}")

        # The same transition `_wire_peer`'s `connected()` closure drives
        # off a real WebRTC peer (`self._lifecycle.connect(self._now())`).
        assert lifecycle.connect(now[0]) is True
        check(fails, controller.pairing_display() is None,
              "the card clears the instant the phone connects — no "
              "separate close call needed, it's the same pull-based read "
              "Connections.tsx already relies on",
              f"pairing_display() after connect() was still "
              f"{controller.pairing_display()!r}")

        controller.off()


def test_card_clears_on_the_unclaimed_timeout(fails: list) -> None:
    print(f"\n{BOLD}pairing_display(): clears on the unclaimed timeout, nobody ever connects{OFF}\n")
    SECRET = "pairing-timeout-test-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        now = [0.0]
        lifecycle = RemoteLifecycle(unclaimed_timeout_s=5.0)
        controller = RemoteController(
            base_url=srv.base_url, secret_path=secret_path,
            now=lambda: now[0], lifecycle=lifecycle)

        result = controller.open(1800)  # well inside the 5s unclaimed window
        check(fails, result.ok, "open() succeeds", f"open() returned {result!r}")
        check(fails, controller.pairing_display() is not None,
              "the card is up right after open()",
              "pairing_display() was already None right after open()")

        now[0] = 5.5   # past the unclaimed deadline, nobody ever scanned it
        check(fails, controller.pairing_display() is None,
              "the card clears once the unclaimed window is up, even "
              "though nothing has ticked the lifecycle yet — "
              "pairing_visible() checks the deadline itself on every pull",
              f"pairing_display() past the unclaimed deadline was still "
              f"{controller.pairing_display()!r}")

        controller.off()


def test_passcode_never_reaches_the_model_visible_message(fails: list) -> None:
    print(f"\n{BOLD}open()'s model-visible message carries neither passcode nor token{OFF}\n")
    SECRET = "pairing-model-boundary-test-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        controller = RemoteController(base_url=srv.base_url, secret_path=secret_path)

        result = controller.open(1800)
        check(fails, result.ok and result.pairing is not None,
              "open() succeeds", f"open() returned {result!r}")
        # `session._remote_verb` (the "remote open <duration>" shell verb a
        # spoken request reaches, docs/decisions/0026) reads ONLY this
        # field before it becomes text in the model's own turn.
        check(fails,
              result.pairing.passcode not in result.message
              and result.pairing.token not in result.message,
              "the message a spoken \"open remote\" hands back to the "
              "model carries neither the passcode nor the token",
              f"the model-visible message leaked the credential: "
              f"{result.message!r} (passcode {result.pairing.passcode!r}, "
              f"token {result.pairing.token!r})")

        off_result = controller.off()
        check(fails, result.pairing.passcode not in off_result.message
              and result.pairing.token not in off_result.message,
              "off()'s message is credential-free too",
              f"off()'s message leaked the credential: {off_result.message!r}")


def main() -> int:
    fails: list = []
    test_card_appears_on_open_and_clears_on_connect(fails)
    test_card_clears_on_the_unclaimed_timeout(fails)
    test_passcode_never_reaches_the_model_visible_message(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the scratchpad card's source appears, clears, and never "
          f"crosses into the model{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
