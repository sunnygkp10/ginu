#!/usr/bin/env python3
"""Does the fake server hold to wire-protocol.md §2, not just the happy path?

Every later remote/* task (the signalling client, the lifecycle machine, the
controller) develops and verifies against `fake_remote_server.py` instead of
a real server checkout. That only works if this fixture is faithful: the
one-session rule, the single-use token, offer/answer slots consumed exactly
once, and — the part most worth guarding, since it is a security property
disguised as a UI string — every semantic failure collapsing to the exact
same bland body so nothing on the wire distinguishes "wrong passcode" from
"no session at all."

    uv run scripts/test_fake_remote_server.py
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from typing import Any

from fake_remote_server import REFUSED_BODY, FakeServer

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


def post(
    base_url: str, path: str, body: Any = None, secret: str | None = None
) -> tuple[int, dict]:
    data = json.dumps(body if body is not None else {}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        headers["Authorization"] = f"Bearer {secret}"
    req = urllib.request.Request(base_url + path, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def main() -> int:
    SECRET = "test-secret-xyz"
    OPEN_BODY = {"token": "tok-1", "passcode": "048213", "duration_seconds": 7200}

    with FakeServer(secret=SECRET).start() as srv:
        base = srv.base_url

        print("\n\033[1mMac auth: bearer secret gates the Mac endpoints\033[0m\n")
        status, _ = post(base, "/api/session/open", OPEN_BODY, secret="wrong")
        check(status == 401, f"wrong secret on open is 401 (got {status})")
        status, _ = post(base, "/api/session/open", OPEN_BODY)
        check(status == 401, f"missing secret on open is 401 (got {status})")

        print("\n\033[1mschema validation is a plain 400, not a refusal\033[0m\n")
        status, _ = post(base, "/api/session/open", {"token": "x"}, secret=SECRET)
        check(status == 400, f"missing fields on open is 400 (got {status})")
        status, _ = post(
            base,
            "/api/session/open",
            {"token": "x", "passcode": 123, "duration_seconds": 60},
            secret=SECRET,
        )
        check(status == 400, f"passcode as int (not string) is 400 (got {status})")

        print("\n\033[1mpairing against no session at all is the bland refusal\033[0m\n")
        status, body = post(base, "/api/pair", {"token": "tok-1", "passcode": "048213"})
        check(status == 403 and body == REFUSED_BODY, "no session -> byte-identical refusal")

        print("\n\033[1mhappy path: open, pair, signal, disconnect\033[0m\n")
        status, body = post(base, "/api/session/open", OPEN_BODY, secret=SECRET)
        check(status == 200 and body == {"ok": True}, "open succeeds")

        status, body = post(base, "/api/session/open", OPEN_BODY, secret=SECRET)
        check(status == 409, f"second open while live is 409 (got {status})")

        status, body = post(base, "/api/pair", {"token": "tok-1", "passcode": "999999"})
        check(status == 403 and body == REFUSED_BODY, "wrong passcode -> byte-identical refusal")

        status, body = post(base, "/api/pair", {"token": "tok-1", "passcode": "048213"})
        check(status == 200 and body["type"] == "paired", "correct token+passcode pairs")
        check(
            isinstance(body.get("credential"), str) and len(body["credential"]) > 10,
            "a real opaque credential comes back",
        )
        check(body["turn"] is None, "no TURN configured locally (ADR 0008)")
        credential = body["credential"]

        status, body = post(base, "/api/pair", {"token": "tok-1", "passcode": "048213"})
        check(status == 403 and body == REFUSED_BODY, "reused token -> byte-identical refusal")

        status, body = post(base, "/api/pair", {"credential": credential})
        check(status == 200 and body["credential"] == credential, "resume-pair with credential")

        status, body = post(base, "/api/pair", {"credential": "not-the-right-one"})
        check(status == 403 and body == REFUSED_BODY, "wrong credential -> byte-identical refusal")

        print("\n\033[1moffer/answer: consumed exactly once, replay refused\033[0m\n")
        status, body = post(base, "/api/signal/offer/poll", secret=SECRET)
        check(status == 200 and body == {"sdp": None, "turn": None}, "poll before any offer")

        status, body = post(
            base, "/api/signal/offer", {"credential": credential, "sdp": "v=0\r\no=offer-1"}
        )
        check(status == 200 and body == {"ok": True}, "phone posts the offer")

        status, body = post(
            base, "/api/signal/offer", {"credential": credential, "sdp": "v=0\r\no=offer-2"}
        )
        check(status == 403 and body == REFUSED_BODY, "a replayed offer is refused")

        status, body = post(base, "/api/signal/answer", {"sdp": "v=0\r\no=answer-1"}, secret=SECRET)
        check(status == 200 and body == {"ok": True}, f"answering a posted-but-unpolled offer works (got {status})")
        # ^ the offer only needs to have been *posted*, not yet polled, to be
        # answerable — polling and answering are independent legs (§2.5).

        status, body = post(base, "/api/signal/answer", {"sdp": "v=0\r\no=answer-2"}, secret=SECRET)
        check(status == 409, f"answering the already-answered offer is 409 (got {status})")

        status, body = post(base, "/api/signal/offer/poll", secret=SECRET)
        check(
            status == 200 and body == {"sdp": "v=0\r\no=offer-1", "turn": None},
            "the Mac polls the offer",
        )
        status, body = post(base, "/api/signal/offer/poll", secret=SECRET)
        check(body == {"sdp": None, "turn": None}, "a second poll finds nothing — consumed once")

        status, body = post(base, "/api/signal/answer/poll", {"credential": credential})
        check(
            status == 200 and body == {"sdp": "v=0\r\no=answer-1"},
            "the phone polls the answer",
        )
        status, body = post(base, "/api/signal/answer/poll", {"credential": credential})
        check(body == {"sdp": None}, "a second poll finds nothing — consumed once")

        print("\n\033[1mdisconnect and a fresh signal exchange on re-pair\033[0m\n")
        status, body = post(
            base, "/api/signal/offer", {"credential": credential, "sdp": "v=0\r\no=stale"}
        )
        check(
            status == 403 and body == REFUSED_BODY,
            "a second offer within the same pairing is still a replay, even after a full round trip",
        )

        status, body = post(base, "/api/pair", {"credential": credential})
        check(status == 200, "resuming again opens a fresh exchange")
        status, body = post(base, "/api/signal/offer/poll", secret=SECRET)
        check(
            body == {"sdp": None, "turn": None},
            "the stale offer from before the resume is gone, not handed over",
        )

        status, body = post(base, "/api/session/disconnect", {"credential": credential})
        check(status == 200 and body == {"ok": True}, "the phone disconnects deliberately")

        status, body = post(base, "/api/session/disconnect", {"credential": credential})
        check(status == 403 and body == REFUSED_BODY, "disconnecting again -> byte-identical refusal")

        print("\n\033[1msession/end is idempotent\033[0m\n")
        status, body = post(base, "/api/session/end", secret=SECRET)
        check(status == 200 and body == {"ok": True}, "ending an already-dead session still succeeds")

        status, body = post(base, "/api/session/open", OPEN_BODY, secret=SECRET)
        check(status == 200, "a fresh open works again after end")
        status, body = post(base, "/api/session/end", secret=SECRET)
        check(status == 200 and body == {"ok": True}, "ending a live session succeeds")
        status, body = post(base, "/api/session/open", OPEN_BODY, secret=SECRET)
        check(status == 200, "open after end is not blocked by the old session")
        post(base, "/api/session/end", secret=SECRET)

        print("\n\033[1msession/open records app_version when sent\033[0m\n")
        status, _ = post(base, "/api/session/open",
                         {**OPEN_BODY, "app_version": "0.4.0"}, secret=SECRET)
        check(status == 200 and srv.session_app_version() == "0.4.0",
              "the fake records app_version from the open body")
        post(base, "/api/session/end", secret=SECRET)
        status, _ = post(base, "/api/session/open", OPEN_BODY, secret=SECRET)
        check(status == 200 and srv.session_app_version() is None,
              "an open without it still works and records None")
        post(base, "/api/session/end", secret=SECRET)

    n = 34
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
