#!/usr/bin/env python3
"""Does the Mac's signalling client actually speak wire-protocol.md §2, and
does it ever let a failure escape as a bare exception instead of a value?

remote-build-plan.md remote/5: `vori/remote/client.py` is the thing
remote/9's controller polls every `CFG.REMOTE_OFFER_POLL_S` seconds on the
remote thread — a thread the voice loop cannot afford to lose track of — so
this test drives the whole happy path against an in-process
`FakeServer` (remote/4) and then checks that the two authenticated failure
modes (401, 409) come back as `RemoteClientError` values with the server's
real message, never a raised exception. It also unit-checks
`load_remote_secret` (`vori/config.py`), since remote/5 is the first task
that actually calls it.

    uv run scripts/test_remote_client.py
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_remote_server import FakeServer  # noqa: E402

from vori.config import RemoteSecretError, load_remote_secret  # noqa: E402
from vori.remote.client import RemoteClient, RemoteClientError  # noqa: E402

FAILS: list[str] = []
TOTAL = 0


def check(ok: bool, label: str) -> None:
    global TOTAL
    TOTAL += 1
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


def phone_post(base_url: str, path: str, body: Any) -> tuple[int, dict]:
    """Raw HTTP, playing the phone's role — the calls `RemoteClient` never
    makes, needed here only to get a credential and an offer onto the fake
    server so the Mac-side client has something to poll and answer."""
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        base_url + path, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_happy_path() -> None:
    print("\n\033[1mhappy path: open -> poll(empty) -> offer -> poll(sdp) -> answer -> end\033[0m\n")
    SECRET = "test-secret-abc"
    with FakeServer(secret=SECRET).start() as srv:
        client = RemoteClient(srv.base_url, SECRET)

        err = client.open_session("tok-1", "048213", 1800)
        check(err is None, f"open_session succeeds (got {err!r})")

        result = client.poll_offer()
        # FakeServer doesn't send relay_generation/relay_health (relay
        # design §5.5) — the fields a poll_offer against an older relay
        # would also omit, which is exactly what the guarded `.get()` reads
        # in client.py must tolerate as None rather than raising.
        check(
            result == (None, None, None, None),
            f"poll_offer before any offer is (None, None, None, None) (got {result!r})",
        )

        status, body = phone_post(srv.base_url, "/api/pair", {"token": "tok-1", "passcode": "048213"})
        check(status == 200, "test harness pairs as the phone to get a credential")
        credential = body["credential"]

        offer_sdp = "v=0\r\no=- offer-from-phone"
        status, _ = phone_post(
            srv.base_url, "/api/signal/offer", {"credential": credential, "sdp": offer_sdp}
        )
        check(status == 200, "test harness posts the offer as the phone")

        result = client.poll_offer()
        check(
            result == (offer_sdp, None, None, None),
            f"poll_offer returns the posted sdp and no TURN (got {result!r})",
        )

        result = client.poll_offer()
        check(
            result == (None, None, None, None),
            f"a second poll_offer finds nothing — consumed exactly once (got {result!r})",
        )

        answer_sdp = "v=0\r\no=- answer-from-mac"
        err = client.post_answer(answer_sdp)
        check(err is None, f"post_answer succeeds (got {err!r})")

        status, body = phone_post(srv.base_url, "/api/signal/answer/poll", {"credential": credential})
        check(
            status == 200 and body == {"sdp": answer_sdp},
            "the phone receives exactly the answer the client posted",
        )

        err = client.end_session()
        check(err is None, f"end_session succeeds (got {err!r})")

        err = client.end_session()
        check(err is None, "end_session is idempotent — ending nothing is still success")


def test_relay_generation_and_health_ride_the_offer_poll() -> None:
    print("\n\033[1mrelay design §5.5: relay_generation/relay_health flow through poll_offer\033[0m\n")
    SECRET = "test-secret-relay"
    with FakeServer(secret=SECRET).start() as srv:
        client = RemoteClient(srv.base_url, SECRET)
        err = client.open_session("tok-relay", "048213", 1800)
        check(err is None, f"open_session succeeds (got {err!r})")

        srv.set_relay_info(generation="gen-abc", health={"state": "degraded", "reason": "disk low"})
        _, _, generation, health = client.poll_offer()
        check(generation == "gen-abc", f"relay_generation rides the poll (got {generation!r})")
        check(
            health == {"state": "degraded", "reason": "disk low"},
            f"relay_health rides the poll (got {health!r})",
        )

        srv.set_relay_info()  # back to an older-relay shape: neither field sent
        _, _, generation, health = client.poll_offer()
        check(generation is None, f"an older relay's poll omits relay_generation (got {generation!r})")
        check(health is None, f"an older relay's poll omits relay_health (got {health!r})")


def test_open_session_body_carries_app_version() -> None:
    print("\n\033[1mopen body: app_version rides along, from vori.__version__\033[0m\n")
    from vori import __version__

    seen: list[dict] = []
    orig = RemoteClient._post

    def spy(self, path, payload):  # type: ignore[no-untyped-def]
        if path == "/api/session/open":
            seen.append(dict(payload))
        return orig(self, path, payload)

    RemoteClient._post = spy  # type: ignore[method-assign]
    try:
        with FakeServer(secret="s").start() as srv:
            err = RemoteClient(srv.base_url, "s").open_session("tok", "048213", 60)
            check(err is None, "open still succeeds with the extra field")
            check(
                bool(seen) and seen[0] == {
                    "token": "tok", "passcode": "048213", "duration_seconds": 60,
                    "app_version": __version__,
                },
                f"open body is the old three fields plus app_version (got {seen!r})",
            )
            check(
                srv.session_app_version() == __version__,
                "the relay side recorded the version",
            )
    finally:
        RemoteClient._post = orig  # type: ignore[method-assign]


def test_session_open_has_one_door() -> None:
    """Every way the Mac opens a relay session — first `/remote`, the end-
    and-retry after a 409, the re-register after the relay forgot it
    (controller.py) — must go through `RemoteClient.open_session`, the one
    place `app_version` is put on the wire. A second door that builds its own
    body would open a session the relay serves the legacy phone bundle for.
    The relay half of this guard is vori-server's
    routes/ui-bundle-paths.test.ts."""
    print("\n\033[1mopen: one door, so app_version is on every open\033[0m\n")
    root = Path(__file__).resolve().parent.parent / "vori"
    doors = []
    for py in sorted(root.rglob("*.py")):
        for n, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if '"/api/session/open"' in code or "'/api/session/open'" in code:
                doors.append(f"{py.relative_to(root.parent)}:{n}")
    check(len(doors) == 1 and doors[0].startswith("vori/remote/client.py:"),
          f"only client.py posts /api/session/open (found {doors!r})")


def test_typed_failures() -> None:
    print("\n\033[1mtyped failures: 401 and 409 come back as values, not exceptions\033[0m\n")
    SECRET = "right-secret"
    with FakeServer(secret=SECRET).start() as srv:
        bad_client = RemoteClient(srv.base_url, "wrong-secret")
        err = bad_client.open_session("tok-2", "111111", 1800)
        check(
            isinstance(err, RemoteClientError) and err.status == 401,
            f"a bad secret comes back as RemoteClientError(status=401) (got {err!r})",
        )
        check(bool(err.message), "the 401 carries the server's real message, not a blank one")

        client = RemoteClient(srv.base_url, SECRET)
        err = client.open_session("tok-2", "111111", 1800)
        check(err is None, "first open with the right secret succeeds")

        err = client.open_session("tok-3", "222222", 1800)
        check(
            isinstance(err, RemoteClientError) and err.status == 409,
            f"a second open while live comes back as RemoteClientError(status=409) (got {err!r})",
        )
        check(bool(err.message), "the 409 carries the server's real message")

        client.end_session()

        err = client.post_answer("v=0\r\no=- no-offer-posted")
        check(
            isinstance(err, RemoteClientError) and err.status == 409,
            f"answering with no posted offer is a typed 409 too (got {err!r})",
        )


def test_connection_refused() -> None:
    print("\n\033[1mnetwork-level failure: no server there at all\033[0m\n")
    # Port 1 is a privileged port nothing is listening on; connecting to it
    # fails immediately rather than hanging for the timeout.
    client = RemoteClient("http://127.0.0.1:1", "any-secret")
    err = client.open_session("tok", "000000", 1800)
    check(
        isinstance(err, RemoteClientError) and err.status is None,
        f"a connection failure is RemoteClientError(status=None), not a raised exception (got {err!r})",
    )


def test_secret_loader() -> None:
    print("\n\033[1mload_remote_secret: the two failure modes and the happy path\033[0m\n")

    try:
        load_remote_secret("/tmp/definitely-not-a-real-remote-secret-file-xyz")
        check(False, "missing secret file raises RemoteSecretError")
    except RemoteSecretError as e:
        check("no remote secret at" in str(e), f"missing file gets a clear message (got {e!r})")
    except Exception as e:  # pragma: no cover - only reached on a real bug
        check(False, f"missing file raised {type(e).__name__} instead of RemoteSecretError: {e!r}")

    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "remote-secret")
        with open(path, "w") as fh:
            fh.write("a-real-secret-value\n")
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 0600

        secret = load_remote_secret(path)
        check(secret == "a-real-secret-value", f"a well-permissioned file loads and strips (got {secret!r})")

        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IROTH)  # world-readable
        try:
            load_remote_secret(path)
            check(False, "a world-readable secret file raises RemoteSecretError")
        except RemoteSecretError as e:
            check("readable outside its owner" in str(e), f"bad perms get a clear message (got {e!r})")


def test_secret_loader_windows() -> None:
    print("\n\033[1mload_remote_secret: Windows reports 0o666 and must still load\033[0m\n")
    import sys
    from unittest import mock

    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "remote-secret")
        with open(path, "w") as fh:
            fh.write("win-secret\n")
        real_stat = os.stat

        def fake_stat(p, *a, **k):
            r = real_stat(p, *a, **k)
            if os.fspath(p) == path:
                fields = list(r)
                fields[0] = stat.S_IFREG | 0o666
                return os.stat_result(fields)
            return r

        with mock.patch("os.stat", fake_stat):
            with mock.patch.object(sys, "platform", "win32"):
                check(load_remote_secret(path) == "win-secret",
                      "a 0o666-reporting file loads on Windows")
            with mock.patch.object(sys, "platform", "darwin"):
                try:
                    load_remote_secret(path)
                    check(False, "the same 0o666 file is refused on POSIX")
                except RemoteSecretError as e:
                    check("chmod 600" in str(e), "POSIX refusal still fires")
            with mock.patch.object(sys, "platform", "linux"):
                try:
                    load_remote_secret(path)
                    check(False, "the same 0o666 file is refused on Linux")
                except RemoteSecretError:
                    check(True, "Linux refusal still fires")


def main() -> int:
    test_happy_path()
    test_relay_generation_and_health_ride_the_offer_poll()
    test_open_session_body_carries_app_version()
    test_session_open_has_one_door()
    test_typed_failures()
    test_connection_refused()
    test_secret_loader()
    test_secret_loader_windows()

    print(f"\n  {TOTAL - len(FAILS)}/{TOTAL} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
