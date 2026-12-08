#!/usr/bin/env python3
"""A stdlib-only stand-in for the real remote-access server.

This is `remote/4` of `docs/remote-build-plan.md`: the fixture every other
Mac-side remote task develops and verifies against, so the whole client half
of remote access is buildable with zero server checkout, zero AWS, zero
phone. It implements wire-protocol.md §2 — the HTTPS signalling channel a
Mac and a phone use to find each other before any WebRTC exists — and
nothing past it; §3 onward (`hello`, `frame`, `gesture`, ...) is peer-to-peer
once the data channel is up and never touches a server at all.

It is a test fixture, not a product: no TLS, no TURN, no rate limits (the
real server's passcode-lockout, wire-protocol.md §9 item 5 / ADR 0007, is
deliberately not reproduced here — this fixture never needs to defend itself
against anything but a test file). The real implementation lives in
`~/code/vori-server`; read that repo if this one ever needs to be more than
it is.

Run standalone for manual poking:

    uv run scripts/fake_remote_server.py --secret hunter2

Run as a test fixture:

    from fake_remote_server import FakeServer
    with FakeServer(secret="...") as srv:
        ...  # srv.base_url

Verify:

    uv run scripts/test_fake_remote_server.py
"""
from __future__ import annotations

import argparse
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# The one refusal body every semantic failure collapses to (wire-protocol.md
# §2.4). Byte-identical on purpose: a machine-readable `code` here would leak
# exactly the distinction the wire doc says must never reach the wire.
REFUSED_BODY = {"type": "refused", "message": "This link is no longer valid."}
REFUSED_STATUS = 403


def _refused() -> tuple[int, dict]:
    return REFUSED_STATUS, REFUSED_BODY


@dataclass
class _Session:
    token: str
    passcode: str
    duration_seconds: int
    opened_at: float
    app_version: str | None = None
    credential: str | None = None
    claimed: bool = False
    offer_sdp: str | None = None
    offer_posted: bool = False
    answer_sdp: str | None = None
    answer_posted: bool = False

    def remaining_seconds(self, now: float) -> int:
        left = self.duration_seconds - (now - self.opened_at)
        return max(0, int(left))

    def alive(self, now: float) -> bool:
        return self.remaining_seconds(now) > 0


@dataclass
class _State:
    secret: str
    lock: threading.Lock = field(default_factory=threading.Lock)
    session: _Session | None = None
    # Set by `FakeServer.forget_session()` — the real server's own
    # amnesia, which the offer poll answers `409 no_session` to. Without
    # this the fake answers a session-less poll with a cheerful
    # `{"sdp": null}` forever, and the whole 409 branch of controller.py
    # (the one 819 rows of ~/.vori/remote-log.jsonl are about) is
    # unreachable from any test.
    forgotten: bool = False
    # relay design §5.5: unset by default, matching an older relay that
    # predates the fields — the client's guarded `.get()` reads must
    # tolerate that. A test that wants to prove the fields actually flow
    # through sets these on `FakeServer.state` before polling.
    relay_generation: str | None = None
    relay_health: dict | None = None
    # design §5.4: the tombstone. A token in here is refused by
    # `/api/session/open` with `token_burned`, exactly like the real
    # server's tombstone does — the fake server's stand-in for "five wrong
    # passcodes already ended this window on purpose."
    burned_token: str | None = None
    # The host row's `max_session_seconds` (vori-server host-limits.ts):
    # None means no ceiling, the fake's historical behaviour. When set, open
    # and extend refuse past it with the real server's own body — the error
    # AND the ceiling, which is what lets the Mac say the real number.
    max_session_seconds: int | None = None
    # False plays an older relay that predates `/api/session/extend`: the
    # route 404s, exactly as it did on the Prod relay.
    supports_extend: bool = True
    # The next N `/api/session/open` calls answer with this status before
    # touching any state — a relay that is restarting (503) or at capacity
    # (429), the refusals `_reregister_may_retry` treats as worth asking
    # again.
    fail_opens: int = 0
    fail_open_status: int = 503


def _now() -> float:
    return time.monotonic()


class _Handler(BaseHTTPRequestHandler):
    server: "_HTTPServer"  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
        pass  # a fixture's stderr chatter is not signal anyone reads

    # -- plumbing -----------------------------------------------------------

    def _read_json(self) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        return json.loads(raw)

    def _reply(self, status: int, body: dict) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _bearer_ok(self) -> bool:
        got = self.headers.get("Authorization", "")
        want = f"Bearer {self.server.state.secret}"
        return secrets.compare_digest(got, want)

    def _require_fields(self, body: Any, spec: dict[str, type]) -> str | None:
        """Returns an error string for the first missing/mistyped field, else None."""
        if not isinstance(body, dict):
            return "body must be a JSON object"
        for name, kind in spec.items():
            if name not in body:
                return f"missing field: {name}"
            if not isinstance(body[name], kind):
                return f"wrong type for field: {name}"
        return None

    def do_POST(self) -> None:  # noqa: N802 (http.server's naming)
        try:
            body = self._read_json()
        except json.JSONDecodeError:
            self._reply(400, {"error": "invalid JSON"})
            return

        if self.path == "/api/session/extend" and not self.server.state.supports_extend:
            self._reply(404, {"error": "no such endpoint"})
            return

        route = {
            "/api/session/open": self._session_open,
            "/api/session/end": self._session_end,
            "/api/session/extend": self._session_extend,
            "/api/pair": self._pair,
            "/api/session/disconnect": self._session_disconnect,
            "/api/signal/offer": self._signal_offer,
            "/api/signal/offer/poll": self._signal_offer_poll,
            "/api/signal/answer": self._signal_answer,
            "/api/signal/answer/poll": self._signal_answer_poll,
        }.get(self.path)

        if route is None:
            self._reply(404, {"error": "no such endpoint"})
            return

        status, out = route(body)
        self._reply(status, out)

    # -- §2.1 session registration (Mac side, bearer secret) -----------------

    def _session_open(self, body: Any) -> tuple[int, dict]:
        if not self._bearer_ok():
            return 401, {"error": "bad secret"}
        err = self._require_fields(
            body, {"token": str, "passcode": str, "duration_seconds": int}
        )
        if err:
            return 400, {"error": err}

        state = self.server.state
        with state.lock:
            if state.fail_opens > 0:
                state.fail_opens -= 1
                return state.fail_open_status, {"error": "unavailable"}
        cap = self._over_cap(body["duration_seconds"])
        if cap is not None:
            return cap
        with state.lock:
            now = _now()
            if state.burned_token is not None and body["token"] == state.burned_token:
                return 409, {"error": "token_burned"}
            if state.session is not None and state.session.alive(now):
                return 409, {"error": "session already open"}
            state.session = _Session(
                token=body["token"],
                passcode=body["passcode"],
                duration_seconds=body["duration_seconds"],
                opened_at=now,
                app_version=body.get("app_version"),
            )
            state.forgotten = False
        return 200, {"ok": True}

    def _over_cap(self, duration_seconds: int) -> tuple[int, dict] | None:
        cap = self.server.state.max_session_seconds
        if cap is not None and duration_seconds > cap:
            return 400, {"error": "max_session_seconds", "max_session_seconds": cap}
        return None

    def _session_extend(self, body: Any) -> tuple[int, dict]:
        """wire §2.1: the new time left, from now. Only the deadline moves —
        the credential and any exchange in flight are untouched."""
        if not self._bearer_ok():
            return 401, {"error": "bad secret"}
        err = self._require_fields(body, {"duration_seconds": int})
        if err:
            return 400, {"error": err}
        cap = self._over_cap(body["duration_seconds"])
        if cap is not None:
            return cap
        state = self.server.state
        with state.lock:
            now = _now()
            session = state.session
            if session is None or not session.alive(now):
                return 409, {"error": "no_session"}
            session.opened_at = now
            session.duration_seconds = body["duration_seconds"]
            return 200, {"ok": True,
                         "remaining_seconds": session.remaining_seconds(now)}

    def _session_end(self, body: Any) -> tuple[int, dict]:
        if not self._bearer_ok():
            return 401, {"error": "bad secret"}
        state = self.server.state
        with state.lock:
            state.session = None
        return 200, {"ok": True}  # idempotent: ending nothing is still success

    # -- §2.2 / §2.3 pairing (phone side, public) -----------------------------

    def _pair(self, body: Any) -> tuple[int, dict]:
        state = self.server.state
        with state.lock:
            now = _now()
            session = state.session
            if session is not None and not session.alive(now):
                session = None
                state.session = None

            if isinstance(body, dict) and "credential" in body:
                err = self._require_fields(body, {"credential": str})
                if err:
                    return 400, {"error": err}
                if (
                    session is None
                    or session.credential is None
                    or not secrets.compare_digest(session.credential, body["credential"])
                ):
                    return _refused()
                self._fresh_signal_exchange(session)
                return 200, {
                    "type": "paired",
                    "credential": session.credential,
                    "duration_seconds": session.remaining_seconds(now),
                    "turn": None,
                }

            err = self._require_fields(body, {"token": str, "passcode": str})
            if err:
                return 400, {"error": err}
            if session is None or session.claimed:
                return _refused()
            if not secrets.compare_digest(session.token, body["token"]):
                return _refused()
            if not secrets.compare_digest(session.passcode, body["passcode"]):
                return _refused()

            session.claimed = True
            session.credential = secrets.token_urlsafe(32)
            self._fresh_signal_exchange(session)
            return 200, {
                "type": "paired",
                "credential": session.credential,
                "duration_seconds": session.remaining_seconds(now),
                "turn": None,
            }

    @staticmethod
    def _fresh_signal_exchange(session: _Session) -> None:
        # wire-protocol.md §2.3: "each successful pair ... opens a fresh
        # offer/answer exchange; whatever SDP an earlier connection left
        # behind is gone."
        session.offer_sdp = None
        session.offer_posted = False
        session.answer_sdp = None
        session.answer_posted = False

    def _session_disconnect(self, body: Any) -> tuple[int, dict]:
        err = self._require_fields(body, {"credential": str})
        if err:
            return 400, {"error": err}
        state = self.server.state
        with state.lock:
            now = _now()
            session = state.session
            if (
                session is None
                or not session.alive(now)
                or session.credential is None
                or not secrets.compare_digest(session.credential, body["credential"])
            ):
                return _refused()
            state.session = None
        return 200, {"ok": True}

    # -- §2.5 offer / answer exchange -----------------------------------------

    def _signal_offer(self, body: Any) -> tuple[int, dict]:
        err = self._require_fields(body, {"credential": str, "sdp": str})
        if err:
            return 400, {"error": err}
        state = self.server.state
        with state.lock:
            now = _now()
            session = state.session
            if (
                session is None
                or not session.alive(now)
                or session.credential is None
                or not secrets.compare_digest(session.credential, body["credential"])
            ):
                return _refused()
            if session.offer_posted:
                # a replayed offer is either a bug or a captured request —
                # neither gets a hint (wire-protocol.md §2.5).
                return _refused()
            session.offer_sdp = body["sdp"]
            session.offer_posted = True
        return 200, {"ok": True}

    def _signal_offer_poll(self, body: Any) -> tuple[int, dict]:
        if not self._bearer_ok():
            return 401, {"error": "bad secret"}
        state = self.server.state
        with state.lock:
            session = state.session
            if session is None and state.forgotten:
                # What the real server says, verbatim, to a Mac polling for
                # a session it has no record of.
                return 409, {"error": "no_session"}
            extra: dict[str, Any] = {}
            if state.relay_generation is not None:
                extra["relay_generation"] = state.relay_generation
            if state.relay_health is not None:
                extra["relay_health"] = state.relay_health
            if session is None or session.offer_sdp is None:
                return 200, {"sdp": None, "turn": None, **extra}
            sdp = session.offer_sdp
            session.offer_sdp = None  # handed over exactly once
        return 200, {"sdp": sdp, "turn": None, **extra}

    def _signal_answer(self, body: Any) -> tuple[int, dict]:
        if not self._bearer_ok():
            return 401, {"error": "bad secret"}
        err = self._require_fields(body, {"sdp": str})
        if err:
            return 400, {"error": err}
        state = self.server.state
        with state.lock:
            session = state.session
            if session is None or not session.offer_posted or session.answer_posted:
                return 409, {"error": "nothing to answer"}
            session.answer_sdp = body["sdp"]
            session.answer_posted = True
        return 200, {"ok": True}

    def _signal_answer_poll(self, body: Any) -> tuple[int, dict]:
        err = self._require_fields(body, {"credential": str})
        if err:
            return 400, {"error": err}
        state = self.server.state
        with state.lock:
            now = _now()
            session = state.session
            if (
                session is None
                or not session.alive(now)
                or session.credential is None
                or not secrets.compare_digest(session.credential, body["credential"])
            ):
                return _refused()
            if session.answer_sdp is None:
                return 200, {"sdp": None}
            sdp = session.answer_sdp
            session.answer_sdp = None  # handed over exactly once
        return 200, {"sdp": sdp}


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], state: _State) -> None:
        super().__init__(addr, _Handler)
        self.state = state


class FakeServer:
    """Owns the http.server lifecycle; `_HTTPServer`/`_Handler` hold the wire logic."""

    def __init__(self, secret: str, host: str = "127.0.0.1", port: int = 0) -> None:
        self._state = _State(secret=secret)
        self._httpd = _HTTPServer((host, port), self._state)
        self._thread: threading.Thread | None = None

    def session_app_version(self) -> str | None:
        """The `app_version` the live session was opened with, or None."""
        with self._state.lock:
            s = self._state.session
            return s.app_version if s is not None else None

    def forget_session(self) -> None:
        """Lose the session without being told to — a restart, or an
        `/api/session/end` posted by somebody else holding the same Mac
        secret. Everything the Mac holds stays exactly as it was; the two
        ends simply stop agreeing."""
        with self._state.lock:
            self._state.session = None
            self._state.forgotten = True

    def burn_token(self, token: str) -> None:
        """design §5.4: end the session AND leave a tombstone behind — the
        server's own distinction between "I forgot" (`forget_session`,
        plain 409) and "I ended this on purpose" (409 `token_burned`),
        which is exactly what docs/bugs.md #3 needed the two 409s to say
        apart. `token` is the burned window's own token, refused by
        `/api/session/open` from here on regardless of what session (if
        any) is currently live."""
        with self._state.lock:
            self._state.session = None
            self._state.forgotten = True
            self._state.burned_token = token

    def fail_next_opens(self, count: int, status: int = 503) -> None:
        """Answer the next `count` session opens with `status`, holding no
        session — the relay that is not yet able to take a window back."""
        with self._state.lock:
            self._state.fail_opens = count
            self._state.fail_open_status = status

    def session_passcode(self) -> str | None:
        """The passcode the server currently holds, for the same kind of
        test as `session_token`. Never printed (ruling 3)."""
        with self._state.lock:
            return None if self._state.session is None else self._state.session.passcode

    def session_token(self) -> str | None:
        """The token the server currently holds, for a test that wants to
        know whether a re-registration kept the QR on the Mac's screen
        valid. Never printed by the server itself (ruling 3)."""
        with self._state.lock:
            return None if self._state.session is None else self._state.session.token

    def set_host_limits(self, *, max_session_seconds: int | None = None,
                        supports_extend: bool = True) -> None:
        """The host row's duration ceiling, and whether this relay has the
        extend route at all (an older relay doesn't)."""
        with self._state.lock:
            self._state.max_session_seconds = max_session_seconds
            self._state.supports_extend = supports_extend

    def session_remaining(self) -> int | None:
        """What the relay itself thinks is left — the number a test
        compares the Mac's own countdown against."""
        with self._state.lock:
            s = self._state.session
            return None if s is None else s.remaining_seconds(_now())

    def session_duration(self) -> int | None:
        with self._state.lock:
            return None if self._state.session is None else self._state.session.duration_seconds

    def set_relay_info(self, *, generation: str | None = None, health: dict | None = None) -> None:
        """relay design §5.5: what the next offer poll's response carries.
        Unset by default (an older relay's own shape) — a test that wants
        to prove `relay_generation`/`relay_health` actually flow through
        `client.py` calls this before polling."""
        with self._state.lock:
            self._state.relay_generation = generation
            self._state.relay_health = health

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "FakeServer":
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="fake-remote-server", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def __enter__(self) -> "FakeServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--secret", required=True, help="bearer secret the Mac side sends")
    args = ap.parse_args()

    srv = FakeServer(secret=args.secret, host=args.host, port=args.port).start()
    print(f"fake remote server on {srv.base_url} (secret: {args.secret!r})")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        srv.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
