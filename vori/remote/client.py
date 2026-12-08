"""The Mac's HTTP client for wire-protocol.md §2 — the signalling channel.

remote-build-plan.md remote/5: four calls, one request each, against the
bearer-secret-authenticated half of the signalling channel (`/api/session/
open`, `/api/session/end`, `/api/signal/offer/poll`, `/api/signal/answer`).
The phone-side calls (`/api/pair`, `/api/signal/offer`, `/api/signal/answer/
poll`) belong to `scripts/fake_phone.py` (remote/12) and the real phone
client, not here.

Wire §2 draws the line this module holds to: "The Mac's endpoints
authenticate with the shared secret and get real error responses; the Mac is
trusted, and blandness is for the unauthenticated side." So failures here
carry the server's actual message (`{"error": "..."}`), never the phone
side's byte-identical refusal.

Every call returns its result or failure as a plain value — a
`RemoteClientError`, never an exception — because the caller (remote/9's
controller, eventually polling every `CFG.REMOTE_OFFER_POLL_S` seconds on the
remote thread) must never have a bad network day turn into an uncaught
exception on a thread the voice loop cannot afford to lose track of. The one
exception to that rule is construction: `load_remote_secret()` can raise
`RemoteSecretError`, and that is deliberate — a missing or unsafe secret file
is a setup mistake to fail loudly on once at controller start, not a
per-request condition to thread through every call.

This module makes one HTTP request per call and holds no cadence of its own;
the 2 s offer-poll loop is the caller's (remote/9/13), same as the 1 s/30 s
answer-poll belongs to the phone's own caller.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from vori import __version__

# Every call in this module is a single blocking HTTP round trip on the
# remote thread's own loop — never the voice loop — but it still must not
# hang indefinitely if the server or the network stalls.
DEFAULT_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class RemoteClientError:
    """A failed call, as a value. `status` is None for a failure that never
    got an HTTP response at all (timeout, DNS, connection refused) — the
    caller can tell "the server said no" from "the network isn't there"."""

    status: int | None
    message: str
    #: The server's whole error body, for the few refusals that carry more
    #: than a code — `max_session_seconds` names the host's ceiling, which
    #: is the number the Mac must say out loud rather than the code itself.
    #: Excluded from equality so a test can still compare on status/message.
    body: dict = field(default_factory=dict, compare=False)

    @property
    def max_session_seconds(self) -> int | None:
        """The host's duration ceiling, when this refusal is that one and the
        relay said what it is (an older relay sends the bare code)."""
        cap = self.body.get("max_session_seconds")
        return cap if isinstance(cap, int) and cap > 0 else None


def _post(
    base_url: str, path: str, secret: str, payload: dict, timeout_s: float
) -> tuple[dict, None] | tuple[None, RemoteClientError]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        base_url + path,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        message = body.get("error") or body.get("message") or f"http {e.code}"
        return None, RemoteClientError(status=e.code, message=message, body=body)
    except urllib.error.URLError as e:
        return None, RemoteClientError(status=None, message=str(e.reason))
    except TimeoutError as e:
        return None, RemoteClientError(status=None, message=str(e) or "timed out")

    try:
        body = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return None, RemoteClientError(status=None, message="malformed response from server")
    return body, None


class RemoteClient:
    """One remote session's worth of signalling calls. Stateless beyond the
    server URL and the bearer secret — the session-shaped state (what token
    is live, what offer is pending) lives in `vori/remote/lifecycle.py` and
    the controller, never here."""

    def __init__(
        self, base_url: str, secret: str, *, timeout_s: float = DEFAULT_TIMEOUT_S
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._secret = secret
        self._timeout_s = timeout_s

    def _post(self, path: str, payload: dict) -> tuple[dict, None] | tuple[None, RemoteClientError]:
        return _post(self._base_url, path, self._secret, payload, self._timeout_s)

    def open_session(
        self, token: str, passcode: str, duration_seconds: int
    ) -> RemoteClientError | None:
        """wire §2.1. `409` (a session is already live — error out, never
        replace, spec §4.3) and `401` (bad secret) are both typed failures,
        not exceptions."""
        _, err = self._post(
            "/api/session/open",
            {
                "token": token,
                "passcode": passcode,
                "duration_seconds": duration_seconds,
                # Optional on the wire: the relay picks the phone UI built for
                # this version. A relay that predates the field ignores it.
                "app_version": __version__,
            },
        )
        return err

    def extend_session(
        self, duration_seconds: int
    ) -> tuple[int, None] | tuple[None, RemoteClientError]:
        """wire §2.1 `/api/session/extend`: the new time left, from now.
        Returns the `remaining_seconds` the relay actually granted — the
        number the Mac's own countdown must use, because it is the one the
        relay will enforce. `404` is an older relay without the route;
        `400 max_session_seconds` names the host's ceiling (`.body`);
        `409 no_session` is a relay that no longer has this session."""
        body, err = self._post(
            "/api/session/extend", {"duration_seconds": duration_seconds})
        if err is not None:
            return None, err
        remaining = body.get("remaining_seconds")
        if not isinstance(remaining, int) or remaining <= 0:
            # A 200 that doesn't say what it granted can't be counted down
            # against honestly; treat it as the malformed answer it is.
            return None, RemoteClientError(
                status=None, message="malformed response from server")
        return remaining, None

    def end_session(self) -> RemoteClientError | None:
        """wire §2.1: idempotent — ending an already-dead session is still
        success."""
        _, err = self._post("/api/session/end", {})
        return err

    def poll_offer(
        self,
    ) -> tuple[str | None, dict | None, str | None, dict | None] | RemoteClientError:
        """wire §2.5. `(None, None, ...)` is the normal "nothing yet" case,
        not a failure — the caller polls again in `CFG.REMOTE_OFFER_POLL_S`
        seconds. The offer is consumed server-side by this call, so a second
        poll in a row correctly returns `(None, None, ...)` again.

        `relay_generation` and `relay_health` (relay design §5.5) ride every
        poll response, not just `/healthz` — this is the request already
        made every `CFG.REMOTE_OFFER_POLL_S` seconds, so no second round
        trip buys either field. Both are `.get()`, guarded: an older relay
        that predates them simply omits the keys, and this reads as `None`
        rather than a KeyError — the standing rule that the UI and Python
        version independently (`AGENTS.md`)."""
        body, err = self._post("/api/signal/offer/poll", {})
        if err is not None:
            return err
        return (
            body.get("sdp"),
            body.get("turn"),
            body.get("relay_generation"),
            body.get("relay_health"),
        )

    def post_answer(self, sdp: str) -> RemoteClientError | None:
        """wire §2.5. `409` ("nothing to answer") is a typed failure — the
        phone gave up and re-paired, or the session died underneath us."""
        _, err = self._post("/api/signal/answer", {"sdp": sdp})
        return err
