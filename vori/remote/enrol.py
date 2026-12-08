"""The Mac's enrolment client (design.md §11, ID X-2) — trading the account
session already held on this machine for a per-install remote credential.

Two blocking HTTP calls, meant to run only on `/remote`'s own worker thread
(`vori/remote/controller.py`'s `_open`, never the prompt thread — "the rule
that overrides everything"): `POST /api/enrol/approve` turns the account
session into a short-lived, EdDSA-signed assertion; `POST /api/enrol/redeem`
at the relay turns that assertion into a per-install host credential,
minting a tenant on the account's first enrolment. The result is written
once, atomically, to `CFG.REMOTE_SECRET_PATH` — the same file a hand-copied
secret already lives at, so nothing downstream of `load_remote_secret()`
needs to change.

This is the enrolment client `scripts/test_account_session_isolation.py`'s
`ALLOWED_READERS` docstring already named as the second legitimate reader of
the account session, alongside the feedback sender (`vori/feedback.py`):
it spends the session on one bearer header for one call and never stores,
forwards or logs it anywhere else. Reads the session directly, the same
`vori.storage.secrets` shape `feedback.py` uses, rather than through
`account.py` — the point of the allow-list is that every *reader* is named,
not just the module that happens to mint the value.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable

from ..config import CFG
from ..state.disk import write_text_atomic
from ..storage import secrets as keychain
from ..storage.secrets import KeychainUnavailable

#: §2.7's keychain entry, spelled whole — `account.py`'s own constant, and
#: the literal `scripts/test_account_session_isolation.py`'s census requires
#: every reader to spell out in full, never assembled.
SESSION_KEY = "ginu/account/session"

APPROVE_PATH = "/api/enrol/approve"
REDEEM_PATH = "/api/enrol/redeem"

#: Well inside the registry's own command timeout, same order as
#: `account.py`'s `CALL_TIMEOUT_S` — a slow network is answered in words,
#: not by the caller's own deadline firing first.
TIMEOUT_S = 10.0

SIGN_IN_MESSAGE = (
    "Remote access needs you signed in to Ginu first — sign in, then try "
    "again."
)

#: `POST /api/enrol/approve` lives on the account API, not the relay — the
#: same host `account.py`'s own doors call, resolved once at import like
#: `account.START_URL` is.
APPROVE_URL = f"{CFG.API_BASE_URL}{APPROVE_PATH}"
# How the account service is named in an error; the host itself lives only in config.py.
ACCOUNT_SERVICE = "the Ginu account service"

Transport = Callable[[str, dict, dict, float], "tuple[int, dict]"]


class EnrolError(Exception):
    """A plain sentence — no file path, no traceback. `controller.py` hands
    this straight to `OpenResult.message`."""


class Unreachable(EnrolError):
    """Nothing answered: DNS, connect, TLS, read — never an HTTP status."""


def _json(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def http_transport(url: str, payload: dict, headers: dict,
                    timeout_s: float) -> "tuple[int, dict]":
    """One request. `(status, body)` for anything that answered — a 4xx or a
    5xx is an answer the caller reads; `Unreachable` when nothing did. The
    module-level name, not a bound default, so a test can monkeypatch it
    without threading a `transport=` argument through the controller."""
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 — the host is config, not input
        url, data=data, method="POST",
        headers={"content-type": "application/json", **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310
            return int(response.status), _json(response.read())
    except urllib.error.HTTPError as error:
        return int(error.code), _json(error.read())
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise Unreachable(str(error)) from None


def read_session() -> str | None:
    """The account session, or None — signed out, or no keychain at all."""
    try:
        return keychain.get(SESSION_KEY) or None
    except KeychainUnavailable:
        return None


def enrol(*, remote_base_url: str, secret_path: str,
          transport: Transport | None = None) -> str:
    """Trade the account session for a host credential and write it to
    `secret_path` (0600, atomic). Returns the credential on success.

    Raises `EnrolError` on any failure — no account session, either call
    unreachable, either call refused, or a malformed answer — and writes
    nothing to disk when it does. Never raises anything else: every branch
    below ends in either a return or an `EnrolError`.
    """
    send = transport or http_transport

    token = read_session()
    if token is None:
        raise EnrolError(SIGN_IN_MESSAGE)

    status, body = _call(send, APPROVE_URL, {},
                          {"Authorization": f"Bearer {token}"}, ACCOUNT_SERVICE)
    if status != 200:
        raise EnrolError(_refusal(ACCOUNT_SERVICE, status, body))
    assertion = body.get("assertion")
    if not assertion:
        raise EnrolError(
            f"{ACCOUNT_SERVICE} did not return an enrolment assertion. "
            "Nothing was written.")

    redeem_url = remote_base_url.rstrip("/") + REDEEM_PATH
    status, body = _call(send, redeem_url, {"assertion": assertion}, {},
                         "the relay")
    if status != 200:
        raise EnrolError(_refusal("the relay", status, body))
    credential = body.get("credential")
    if not isinstance(credential, str) or not credential.strip():
        raise EnrolError(
            "the relay did not return a remote credential. Nothing was "
            "written.")
    credential = credential.strip()

    write_text_atomic(secret_path, credential + "\n")
    return credential


def _call(send: Transport, url: str, payload: dict, headers: dict,
          who: str) -> "tuple[int, dict]":
    try:
        return send(url, payload, headers, TIMEOUT_S)
    except Unreachable as error:
        raise EnrolError(
            f"could not reach {who} to set up remote access: {error}. "
            "Nothing was written.") from None


def _refusal(who: str, status: int, body: dict) -> str:
    detail = str(body.get("error") or body.get("message") or f"HTTP {status}")
    return (f"{who} refused to set up remote access ({detail}). Nothing was "
            "written.")
