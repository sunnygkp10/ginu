"""The account: sign-in, sign-out, deletion, the direct email door, and the
row's one query.

`vori-web/src/account/account.ts` names the doors this module answers and says
what they are: `account.status` is a QUERY (memory spec §9.3 — a click's read
is a query, idempotent, freely retried) and the five that change something are
registry commands, which `StateServer.attach_registry` exposes as acts, so they
inherit the ack/replay door unchanged. Before this module none of them was
registered anywhere, and the row's own copy was the true reading: it disabled
its button and said "This server does not support signing in."

Five shapes are decisions rather than mechanics, and each has a paragraph
below: **the ack starts the flow and the resolution arrives as a patch**,
**sign-in supersedes rather than refuses**, **the query never touches the
network**, **sign-out deletes the local half first**, and **deletion does not
pretend**.

**The ack starts the flow; the patch resolves it.** §2.2's poll has a
ten-minute ceiling, and no dispatch path in this app tolerates that: these
doors are registry commands, so the handler runs on `Registry`'s four-worker
pool under `COMMAND_TIMEOUT_S`, and the connection's reader thread waits on
that future. A handler that waited for the browser would fail its own ack with
`account.sign_in timed out after 30s` while the sign-in was still in progress —
a lie, and one that costs a quarter of the pool for ten minutes. So the ack is
the *start* of a flow (everything that can fail before the browser opens is
still reported in the ack, because that is the only moment the person is
looking) and the resolution arrives as a patch on the `account` slice, which
`vori-web/src/connection/query.ts` maps back to `account.status`. That patch is
not decoration: `staleTime` is 30 s, so a sign-in that finishes in the browser
faster than that leaves the query fresh, and TanStack refetches a stale query
on focus but never a fresh one — without the push, the row would sit on "not
signed in" until the person navigated away and back.

**A second press supersedes, never refuses.** The row has one button and no
cancel, so "a sign-in is already waiting for your browser" would strand
somebody who closed the tab or picked the wrong provider for up to ten
minutes. The new flow starts first and the old poll is signalled afterwards, so
a superseding press cannot leave a window where no flow is running; the old
flow id is simply never redeemed, and because a flow's session token is only
ever returned by the poll that redeems it, the abandoned flow leaves no
credential behind on either side.

**The query never touches the network.** `account.status` runs on every
profile render and every patch invalidation, and its caller is the reader
thread every other act and patch queues behind, so it answers from the
keychain and a cached reachability reading, and *asks for* a probe instead of
performing one: `/api/auth/poll` answers 405 to a GET, before it parses a body
or charges a rate limit, so "did the host answer at all" is free. Only a
transport failure makes `reachable` false — an unanswered question is not the
sentence "could not reach", and the row shows doors until something actually
failed. The probe writes the slice only when the reading it produces differs
from the one already there, which is what keeps the probe → patch → refetch
→ probe→ loop converging instead of oscillating.

**Sign-out deletes the local half first, always** (§2.7). Both keychain
entries go before the backend is told anything, so a person is signed out on
their own machine whether or not the revoke ever lands; the revoke is then
best-effort on a daemon thread. It is deliberately not queued to disk: the only
thing a durable queue could carry is the token itself, and §2.7's "it is not a
file, it never appears in ~/.vori" is the stronger rule. A revoke that never
lands expires on its own in ninety days.

**Deletion does not pretend.** `POST /api/account/delete` is §9.1's row and a
separate task builds it; until then this refuses in the person's own words and
leaves the keychain exactly where it is, rather than clearing the Mac into a
signed-out state for an account that still exists on the server. When that
endpoint lands this code starts working with no change here.

**The agreement copy never blocks anything.** Acceptance is recorded on this
machine first and always (`vori/onboarding/record.py`); once signed in, the
record is copied to the account on sign-in, on every boot, and after a new
version is accepted. The host keys the copy on its own content, so sending
the same record every boot is a no-op there, and that repetition *is* the
retry: a copy that failed — offline, a host without the door, a refused
session — is logged and sent again at the next sign-in or boot. It runs on
its own daemon thread and nothing waits for it, least of all the sign-in.

Nothing in this module is reachable from the voice loop, and it spells the
session's keychain ref nowhere but in `SESSION_KEY` — the whole key, one
string literal, as `scripts/test_account_session_isolation.py` requires. It is
on that test's reader census, and it is the one entry there that *mints* the
session rather than spending it: §2.7's "read by exactly two places" counts
consumers, and the sign-in path is the producer that necessarily reads what it
wrote.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from typing import Any, Callable

from pydantic import BaseModel

from . import ui
from .config import CFG
from .state import runtime
from .state.registry import HandlerError, Registry
from .storage import secrets as keychain
from .storage.secrets import KeychainUnavailable

#: §2.7's keychain entry, whole and unwritten-any-other-way. The census in
#: `scripts/test_account_session_isolation.py` fails on a line that spells
#: the namespace without spelling this literal, so there is exactly one.
SESSION_KEY = "ginu/account/session"

#: The doors this Mac has signed in through — *not* a credential, and
#: deliberately not under the session's namespace: the rows §5 draws are a
#: local record of sign-ins that happened here, which is all the app can know
#: (§9.1 publishes no route that would let its credential read the link).
LINK_REF = "ginu/identity/link"

START_URL = f"{CFG.API_BASE_URL}/api/auth/start"
POLL_URL = f"{CFG.API_BASE_URL}/api/auth/poll"
SIGN_OUT_URL = f"{CFG.API_BASE_URL}/api/auth/signout"
DELETE_URL = f"{CFG.API_BASE_URL}/api/account/delete"

#: The account's copy of the first-run acceptance (vori-server ADR 0032). The
#: record in `~/.vori/first-run.json` stays the acceptance — vori runs signed
#: out — and this door only gives a signed-in account evidence of it.
AGREEMENT_URL = f"{CFG.API_BASE_URL}/api/account/agreement"

#: §2.9's direct email door. Two synchronous calls, no browser round trip and
#: no flow item: `start` mails a six-digit code, `verify` spends it. Both are
#: also the sign-in door §2.6 resolves; what makes this pairing §2.5's
#: "add a verified email" instead is the bearer on the second call only.
EMAIL_START_URL = f"{CFG.API_BASE_URL}/api/auth/email/start"
EMAIL_VERIFY_URL = f"{CFG.API_BASE_URL}/api/auth/email/verify"

#: §2.2's provider doors, in the order the design lists them, and the host's
#: own list is the same one (`identity/schema.ts:5`). `account.sign_in` can
#: start any of these; §2.9's email door is not here because it is not this
#: shape — it is two synchronous calls with an address typed in between, so
#: it is served by its own two commands below rather than by a flow.
STARTABLE_PROVIDERS = ("google", "apple", "github")

#: No default provider (ADR 0035's spirit: refuse rather than default wider).
#: The row now shows one explicit button per door — "Continue with Google",
#: "Continue with Apple", "Continue with GitHub" — and every press names its
#: own door, so a press that named none would be a bug in the caller, not a
#: person who wants "whichever one is first". `SignInParams.provider` has no
#: default for the same reason: an omitted provider is refused below rather
#: than silently answered as Google.

#: §5's four rows. The email door can appear in the link without being
#: startable above, so rendering and starting hold different lists on purpose.
DOORS = ("google", "apple", "github", "email")

#: §2.2: "every 2s, 10 min ceiling". 2 s is also inside the door's own limit
#: of 40 polls per minute per flow, with room for a retry after a 429.
POLL_INTERVAL_S = 2.0
POLL_CEILING_S = 600.0
RETRY_AFTER_LIMIT_S = 30.0

#: Wall-clock ceilings on the calls that block somebody: well inside the
#: registry's `COMMAND_TIMEOUT_S` (30 s), so a slow network is answered in
#: words rather than by the ack timing out under it.
START_TIMEOUT_S = 10.0
CALL_TIMEOUT_S = 10.0

#: The reachability probe runs off the query path, so it can afford to be
#: short twice over: 3 s to answer, and no more than one per minute while
#: somebody is looking at the profile.
PROBE_TIMEOUT_S = 3.0
PROBE_TTL_S = 60.0

#: How many times the background revoke is retried before the session's own
#: expiry is left to do it.
REVOKE_ATTEMPTS = 3
REVOKE_RETRY_S = 5.0

Transport = Callable[..., tuple[int, dict]]
Opener = Callable[[str], Any]


class Unreachable(RuntimeError):
    """Nothing answered: DNS, connect, TLS, read. Never an HTTP status.

    The distinction is the whole of `reachable`: a host that answers 500 has
    answered, and §5's sentence is about a host that did not.
    """


# ── the wire ─────────────────────────────────────────────────────────────

def host() -> str:
    """The account host, read from the one base URL (commit 6a8d1075)."""
    import urllib.parse

    return urllib.parse.urlsplit(CFG.API_BASE_URL).hostname or CFG.API_BASE_URL


def _json(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def http_transport(url: str, payload: dict | None, timeout_s: float,
                   headers: dict | None = None,
                   method: str = "POST") -> tuple[int, dict]:
    """One request. `(status, body)` for anything that answered — a 4xx or a
    5xx is an answer and the caller reads it; `Unreachable` when nothing did.

    stdlib on purpose: `vori/background_transport.py` is the other sender's
    shape (fire and forget, one slot, no answer to read) and this door has to
    read status codes.
    """
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 — the host is config, not input
        url, data=body, method=method,
        headers={"content-type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310
            return int(response.status), _json(response.read())
    except urllib.error.HTTPError as error:
        return int(error.code), _json(error.read())
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise Unreachable(str(error)) from None


def mint_verifier() -> str:
    """§2.2's PKCE-shaped own-leg verifier: 32 random bytes, base64url."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()


def challenge_for(verifier: str) -> str:
    """`base64url(sha256(verifier))` — 43 characters, the shape the door's
    `/^[A-Za-z0-9_-]{43}$/` requires."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _bearer(token: str) -> dict:
    """§2.7's session, spent as a bearer. The viewer-request function copies
    `authorization` to the internal `x-vori-authorization`, so this is the
    ordinary header — the same one `vori/feedback.py:62` sends."""
    return {"Authorization": f"Bearer {token}"}


# ── what this Mac holds ──────────────────────────────────────────────────

#: One read per item per process. Every keychain read on macOS can raise an
#: ACL dialog that blocks the calling thread until a person answers, so a
#: second read of the same item is a second dialog. The answer — including a
#: refusal — is kept until something writes or clears the item.
_held: dict[str, str | None | KeychainUnavailable] = {}
_held_owner: object = None
_held_lock = threading.Lock()
_read_locks: dict[str, threading.Lock] = {}


def _forget(*refs: str) -> None:
    """Drop what was held for these refs (all of them when none is named):
    the write side calls this so the next read sees what was written."""
    with _held_lock:
        for ref in refs or list(_held):
            _held.pop(ref, None)


def _held_get(ref: str) -> str | None:
    """`keychain.get`, once per ref. Concurrent callers wait on the first
    rather than each opening a dialog. Raises `KeychainUnavailable` for an
    unreadable item, the same way every time until it is forgotten."""
    global _held_owner
    with _held_lock:
        if _held_owner is not keychain:  # the store was swapped (tests)
            _held.clear()
            _read_locks.clear()
            _held_owner = keychain
        gate = _read_locks.setdefault(ref, threading.Lock())
    with gate:
        with _held_lock:
            if ref in _held:
                got = _held[ref]
                if isinstance(got, KeychainUnavailable):
                    raise got
                return got
        try:
            value = keychain.get(ref)
        except KeychainUnavailable as e:
            outcome: str | None | KeychainUnavailable = e
        except Exception as e:  # noqa: BLE001 — a refused or failed read is "unavailable"
            outcome = KeychainUnavailable(f"keychain read failed: {e}")
        else:
            outcome = value
        with _held_lock:
            _held[ref] = outcome
        if isinstance(outcome, KeychainUnavailable):
            raise outcome
        return outcome


def read_token() -> str | None:
    """The session, or None. A keychain with no backend answers None here and
    is reported as itself by `keychain_usable`, so nothing is written into a
    store that cannot write."""
    try:
        return _held_get(SESSION_KEY) or None
    except KeychainUnavailable:
        return None


def keychain_usable() -> bool:
    """Can this Mac keep a secret at all?

    Asked *before* a flow starts: a machine with no keychain backend cannot
    store the session, and sending somebody to a browser consent page for a
    sign-in that will be dropped on arrival is worse than saying so.
    """
    try:
        _held_get(SESSION_KEY)
    except KeychainUnavailable:
        return False
    return True


def read_link() -> dict:
    """The doors row plus the account's own name and picture, when this Mac
    has ever seen them: `{doors: [{door, email}], name?, picture?}`. `{}`
    when nothing is stored or what is stored is not the shape this wrote."""
    try:
        raw = _held_get(LINK_REF)
    except KeychainUnavailable:
        return {}
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _write_link(doors: list[dict], *, name: str | None = None,
                picture: str | None = None) -> None:
    """`name`/`picture` are written only when present, so a sign-in whose
    provider is silent about them (Apple, always, for the picture; any
    provider on a sign-in after the first, for the name) never overwrites
    what an earlier one already gave. Every caller that is not itself
    refreshing one of these two fields passes through the value `read_link`
    already held, so adding a door never erases them either."""
    payload: dict = {"v": 1, "doors": doors}
    if name:
        payload["name"] = name
    if picture:
        payload["picture"] = picture
    _forget(LINK_REF)
    keychain.set(LINK_REF, json.dumps(payload))
    _forget(LINK_REF)


def _clean_str(value: object) -> str | None:
    return str(value) if isinstance(value, str) and value else None


def _remember_door(provider: str, email: str | None) -> list[dict]:
    """Fold this sign-in's door into the list already held.

    §5 lists multiple doors as multiple lines under one account, and the only
    party that can accumulate them is the app: the backend persists its own
    link (§2.4) and publishes no route to read it back. One row per door name,
    this sign-in's address winning, so signing in again through the same door
    with a new address corrects the row instead of duplicating it.
    """
    doors = [d for d in (read_link().get("doors") or [])
             if isinstance(d, dict) and d.get("door") != provider]
    doors.append({"door": provider, "email": email or None})
    order = {name: index for index, name in enumerate(DOORS)}
    doors.sort(key=lambda d: order.get(str(d.get("door")), len(order)))
    return doors


def clear_local() -> None:
    """Both entries. Sign-out and a completed deletion are the two callers."""
    for ref in (SESSION_KEY, LINK_REF):
        try:
            keychain.delete(ref)
        except KeychainUnavailable:
            pass
        finally:
            _forget(ref)


# ── the slice: the pushed copy of the query's answer ─────────────────────

_lock = threading.Lock()
_writer = None
_rt = None


def _pen():
    """The `account` slice's one pen, claimed lazily (the shape
    `vori/updates/pen.py:35-45` uses, including the do-nothing rule that lets
    a session with no state store run unchanged)."""
    rt = runtime.get()
    if rt is None:
        return None
    global _writer, _rt
    with _lock:
        if _writer is None or _rt is not rt:
            _writer = rt.claim("account", by="account")
            _rt = rt
        return _writer


def note(report: dict | None = None) -> None:
    """Push the report. `None` re-reads the keychain — the one writer, called
    after anything that changes what this Mac holds, and by `register` so the
    slice is the keychain's value from the first paint rather than `false`
    until somebody clicks.

    `reachable` is *not* re-read here: it is the probe's to write, and a
    re-read would let a stale reading overwrite a fresh one.
    """
    w = _pen()
    if w is None:
        return
    if report is None:
        link = read_link()
        report = {"signed_in": read_token() is not None,
                  "doors": list(link.get("doors") or [])}
        name = _clean_str(link.get("name"))
        if name:
            report["name"] = name
        picture = _clean_str(link.get("picture"))
        if picture:
            report["picture"] = picture
    w.update(lambda d: d.update(**report), kind="account_changed",
             payload={"signed_in": bool(report.get("signed_in"))})


#: How long boot's keychain read is waited on before the wait is logged.
#: Nothing blocks on it, and a late answer still updates the slice.
KEYCHAIN_WAIT_S = 10.0


def note_from_keychain_soon(wait_s: float | None = None) -> threading.Thread:
    """Fill the account slice from the keychain without ever holding the
    caller. Until the read returns the slice keeps its default (signed out);
    a daemon thread does the one read of each item (`_held_get`) and then
    `note()`s the real reading. A read still open after `wait_s` is logged —
    that is a macOS access dialog waiting for a person, not a boot problem."""
    wait = KEYCHAIN_WAIT_S if wait_s is None else wait_s
    done = threading.Event()

    def read() -> None:
        try:
            note()
        except Exception as e:  # noqa: BLE001 — boot must not depend on this
            ui.diagnostic(ui.KIND_NOTICE, f"account: keychain read failed: {e}")
        finally:
            done.set()

    def watch() -> None:
        if not done.wait(wait):
            ui.diagnostic(ui.KIND_NOTICE, "account: the keychain has not "
                          "answered — booting signed out until it does")

    reader = threading.Thread(target=read, name="account-keychain", daemon=True)
    reader.start()
    threading.Thread(target=watch, name="account-keychain-watch", daemon=True).start()
    return reader


def note_reachable(reachable: bool) -> None:
    """The probe's own write, and only when the reading changed: a probe that
    pushed the same value every minute would re-invalidate the row every
    minute for no news."""
    w = _pen()
    if w is None:
        return
    current, _version = runtime.get().snapshot("account")
    if bool(current.get("reachable", True)) == reachable:
        return
    w.update(lambda d: d.update(reachable=reachable), kind="account_changed",
             payload={"reachable": reachable})


def reset_for_tests() -> None:
    global _writer, _rt
    with _lock:
        _writer = None
        _rt = None
    _forget()


# ── the doors ────────────────────────────────────────────────────────────

class SignInParams(BaseModel):
    """`account.sign_in {provider}`. Every button on the row names its own
    door explicitly — `provider` has no default, so an omitted one is a
    validation error here rather than a silent choice of Google."""
    provider: str


class EmailStartParams(BaseModel):
    """`account.email_start {email}` — §2.9's first call, from §2.5's
    "add a verified email to this account". The address is trimmed here and
    normalised by the door, which is the only side that owns the comparison
    (a `by_email` guard keys on the lowercased address, §2.4)."""
    email: str


class EmailVerifyParams(BaseModel):
    """`account.email_verify {email, code}` — §2.9's second call. `code` is
    what the person typed back; the door treats a wrong shape as a wrong
    guess, so it is not validated here either."""
    email: str
    code: str


class _Flow:
    __slots__ = ("flow_id", "verifier", "provider", "deadline")

    def __init__(self, flow_id: str, verifier: str, provider: str,
                 deadline: float) -> None:
        self.flow_id = flow_id
        self.verifier = verifier
        self.provider = provider
        self.deadline = deadline


class AccountActs:
    """The four doors, plus the reading the row's third state rests on.

    Everything that reaches outside the process is injected, which is how
    `scripts/test_account.py` holds the whole flow — including the ten-minute
    ceiling — to a fake that never sleeps and never opens anything.
    """

    def __init__(self, *, transport: Transport = http_transport,
                 opener: Opener = webbrowser.open,
                 now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._transport = transport
        self._opener = opener
        self._now = now
        self._sleep = sleep
        self._lock = threading.Lock()
        self._flow: _Flow | None = None
        self._cancel: threading.Event | None = None
        self._reachable = True
        self._probed_at: float | None = None
        self._probing = False

    # ── account.status (§5) ──────────────────────────────────────────

    def status(self, _params: dict | None = None) -> dict:
        """`{signed_in, reachable, doors[]}`, plus `name`/`picture` when this
        Mac has ever been given them (the avatar brief, 's fallback
        chain reads `picture` first) — never raises for a state, and never
        blocks on the network.

        Nothing stored is not an error and not a probe: §5's third state is
        reached only while signed in, so a signed-out Mac asking about the
        host every time the profile renders would be a request nobody reads.
        """
        if read_token() is None:
            return {"signed_in": False, "reachable": True, "doors": []}
        self._maybe_probe()
        link = read_link()
        doors = [d for d in (link.get("doors") or []) if isinstance(d, dict)]
        report = {"signed_in": True, "reachable": self._reachable, "doors": doors}
        name = _clean_str(link.get("name"))
        if name:
            report["name"] = name
        picture = _clean_str(link.get("picture"))
        if picture:
            report["picture"] = picture
        return report

    def _maybe_probe(self) -> None:
        """Ask for a reading if the last one is old, and return immediately."""
        now = self._now()
        with self._lock:
            if self._probing:
                return
            if self._probed_at is not None and now - self._probed_at < PROBE_TTL_S:
                return
            self._probing = True
        threading.Thread(target=self._probe, name="account-probe",
                         daemon=True).start()

    def _probe(self) -> None:
        """A GET on a POST door. 405 is the answer being sought: the host
        answered. Only a transport failure means §5's third state, and the
        session is deliberately not spent to ask — §9.1 publishes no route
        that reads a session without changing something, and signing somebody
        out to find out whether they are signed in would be a worse bug than a
        stale door list. It writes nothing, on either side.
        """
        try:
            self._transport(POLL_URL, None, PROBE_TIMEOUT_S, None, "GET")
            reachable = True
        except Unreachable:
            reachable = False
        except Exception:  # noqa: BLE001 — an unexpected transport is not a reach
            reachable = False
        with self._lock:
            self._probing = False
            self._probed_at = self._now()
            changed = self._reachable != reachable
            self._reachable = reachable
        if changed:
            note_reachable(reachable)

    # ── account.sign_in (§2.2) ───────────────────────────────────────

    def sign_in(self, params: SignInParams | None = None) -> dict:
        """Start a flow, open the browser, and return before it resolves."""
        provider = (params.provider if params is not None else "").strip()
        if not provider:
            raise HandlerError("invalid", "No sign-in door was named. Nothing was opened.")
        if provider not in STARTABLE_PROVIDERS:
            raise HandlerError(
                "invalid",
                f"Ginu does not offer signing in with {provider!r} — "
                f"the doors are {', '.join(STARTABLE_PROVIDERS)}")
        if not keychain_usable():
            # Before the browser, not after: the session has nowhere to go.
            raise HandlerError(
                "unavailable",
                "this Mac's keychain is not available, so a session could not "
                "be kept. Nothing was opened.")

        flow, cancel = self._start_flow(provider)
        thread = threading.Thread(target=self._poll, args=(flow, cancel),
                                  name="account-poll", daemon=True)
        with self._lock:
            self._flow, self._cancel = flow, cancel
        thread.start()
        return {"opened": True, "provider": provider}

    def _start_flow(self, provider: str) -> tuple[_Flow, threading.Event]:
        """The one network call that happens while somebody is waiting, so its
        failure is the ack's to report. Superseding is ordered new-then-old
        (see the module docstring): starting first means a press cannot leave
        a window with no flow running.
        """
        with self._lock:
            previous = self._cancel
        verifier = mint_verifier()
        try:
            status, body = self._transport(
                START_URL,
                {"provider": provider, "challenge": challenge_for(verifier)},
                START_TIMEOUT_S, None, "POST")
        except Unreachable:
            raise HandlerError(
                "unavailable",
                f"could not reach {host()} to start sign-in. Nothing was "
                "opened.") from None
        if status != 200:
            raise HandlerError(_code_for(status),
                               _start_refusal(status, str(body.get("error") or "")))
        flow_id = str(body.get("flow_id") or "")
        authorize_url = str(body.get("authorize_url") or "")
        if not flow_id or not authorize_url:
            raise HandlerError(
                "internal", "the sign-in answer carried no address to open. "
                            "Nothing was opened.")

        try:
            opened = bool(self._opener(authorize_url))
        except Exception:  # noqa: BLE001 — a browser that will not open is words, not a crash
            opened = False
        if not opened:
            raise HandlerError("unavailable",
                               "could not open your browser. Nothing was opened.")

        if previous is not None:
            previous.set()
        return _Flow(flow_id, verifier, provider, self._now() + POLL_CEILING_S), \
            threading.Event()

    def _poll(self, flow: _Flow, cancel: threading.Event) -> None:
        """Runs on `account-poll`, never on a reader thread."""
        wait = POLL_INTERVAL_S
        while True:
            if cancel.is_set():
                return
            if self._now() >= flow.deadline:
                # §2.2's own sentence for the ceiling, verbatim.
                self._give_up(flow, "Sign-in did not come back. Try again.")
                return
            try:
                status, body = self._transport(
                    POLL_URL, {"flow_id": flow.flow_id, "verifier": flow.verifier},
                    CALL_TIMEOUT_S, None, "POST")
            except Unreachable as error:
                # The flow is still live at the host; a poll that could not
                # travel is not a poll that was refused, so keep asking until
                # the ceiling rather than dropping a sign-in the person may
                # be about to finish.
                ui.event(ui.KIND_NOTICE,
                         f"   sign-in poll could not reach {host()}: {error}",
                         ui.DEBUG)
                self._sleep(wait)
                continue
            if status == 200 and body.get("status") == "pending":
                wait = POLL_INTERVAL_S
                self._sleep(wait)
                continue
            if status == 200 and body.get("status") == "complete":
                self._resolve(flow, body)
                return
            if status == 429:
                # §2.2's 40 polls per minute per flow: somebody else is
                # polling this flow, or a previous attempt was generous.
                # Backing off is the honest answer; the flow is still good.
                wait = RETRY_AFTER_LIMIT_S
                self._sleep(wait)
                continue
            reason = str(body.get("reason") or body.get("error") or "")
            self._give_up(flow, _poll_refusal(status, reason))
            return

    def _resolve(self, flow: _Flow, body: dict) -> None:
        """The token, once. `read_link`/`SESSION_KEY` are the only writes.
        The Apple trap (avatar brief): Apple gives a name once,
        on the very first authorisation, and never again. `name` and
        `picture` are read here alongside `email` for exactly that reason —
        the first sign-in this poll ever resolves is the only chance this
        Mac gets at them, and `_write_link` below folds a missing one into
        whatever `read_link` already held rather than clearing it.
        """
        token = str(body.get("session_token") or "")
        if not token:
            self._give_up(flow, "The sign-in answer carried no session. "
                                "Nothing was stored.")
            return
        provider = str(body.get("provider") or flow.provider)
        email = _clean_str(body.get("email"))
        name = _clean_str(body.get("name"))
        picture = _clean_str(body.get("picture"))
        try:
            _forget(SESSION_KEY)
            keychain.set(SESSION_KEY, token)
            _forget(SESSION_KEY)
            current = read_link()
            _write_link(_remember_door(provider, email),
                        name=name or current.get("name"),
                        picture=picture or current.get("picture"))
        except KeychainUnavailable as error:
            self._give_up(flow, f"The session could not be kept: {error}. "
                                "Nothing was stored.")
            return
        with self._lock:
            self._flow = None
        self._reachable = True
        ui.event(ui.KIND_NOTICE, f"   signed in through {provider}")
        note()
        self.sync_agreement_soon()

    def _give_up(self, flow: _Flow, sentence: str) -> None:
        """A flow that ended without a session. Nothing was stored, so the
        row's own reading is already right — but the person is looking at a
        row that will simply say "not signed in" again, so the sentence §2.2
        asks the app to say goes to the session log, which is where a state
        the row has no room for can still be read. Complete sentences, not
        fragments: this is the only place they are said.
        """
        with self._lock:
            if self._flow is flow:
                self._flow = None
        ui.event(ui.KIND_NOTICE, f"   {sentence}")
        note()

    # ── account.sign_out (§2.7) ──────────────────────────────────────

    def sign_out(self, _params: dict | None = None) -> dict:
        """Local first, always, then the revoke in the background.

        Answering `signed_out` immediately is not optimism: it is the app's
        half of §2.7's two deletions, and it has happened by the time this
        returns. The revoke's outcome is not in the answer because it is not
        a state the row can be in — a Mac whose keychain is empty is signed
        out whether or not the host was told.
        """
        token = read_token()
        self.cancel_flow()
        clear_local()
        note()
        if token:
            threading.Thread(target=self._revoke, args=(token,),
                             name="account-revoke", daemon=True).start()
        return {"signed_out": True}

    def _revoke(self, token: str) -> None:
        """Best effort, bounded, and never durable: the only thing a queue
        could carry is the token, and §2.7 keeps it out of files."""
        for attempt in range(REVOKE_ATTEMPTS):
            try:
                status, _body = self._transport(SIGN_OUT_URL, None,
                                                CALL_TIMEOUT_S,
                                                _bearer(token), "POST")
            except Unreachable as error:
                status = 0
                reason = str(error)
            else:
                reason = f"HTTP {status}"
            if status == 200:
                return
            if status == 401:
                # The host does not recognise it, so there is nothing left to
                # revoke — the session it names is not live.
                return
            if attempt + 1 < REVOKE_ATTEMPTS:
                self._sleep(REVOKE_RETRY_S)
        ui.event(ui.KIND_NOTICE,
                 f"   sign-out could not reach {host()} to revoke the session "
                 f"({reason}) — it expires on its own", ui.DEBUG)

    # ── account.delete (§3.1) ────────────────────────────────────────

    def delete(self, _params: dict | None = None) -> dict:
        """`POST /api/account/delete` with the bearer — §9.1's row, and the
        endpoint a separate task builds. Until it exists the host answers 501
        (or has no route at all), and both are reported as what they are,
        with the keychain untouched.
        """
        token = read_token()
        if not token:
            raise HandlerError("invalid",
                               "not signed in — there is no account to delete")
        try:
            status, body = self._transport(DELETE_URL, None, CALL_TIMEOUT_S,
                                           _bearer(token), "POST")
        except Unreachable:
            raise HandlerError(
                "unavailable",
                f"could not reach {host()}. Nothing was deleted.") from None
        if status == 401:
            # The stored session is not usable, and leaving it in place would
            # have the row claim "signed in" forever. Say it in this refusal
            # rather than in a state change nobody can see.
            clear_local()
            note()
            raise HandlerError(
                "unavailable",
                "Ginu rejected the stored session, so this Mac is signed out. "
                "Nothing was deleted — sign in again.")
        if status != 200:
            raise HandlerError(_code_for(status),
                               _delete_refusal(status, str(body.get("error") or "")))
        if body.get("queued") is not True:
            # §3.1 step 3's answer is `{"queued": true}` and nothing else is
            # a promise that the account is going.
            raise HandlerError(
                "unavailable",
                "Ginu did not confirm the deletion was queued. Nothing was "
                "deleted.")
        self.cancel_flow()
        clear_local()
        note()
        ui.event(ui.KIND_NOTICE, "   account deletion queued")
        return dict(body)

    # ── account.email_start / account.email_verify (§2.9, §2.5) ───────

    def email_start(self, params: EmailStartParams | None = None) -> dict:
        """Mail a code to the address given, and return before it lands.

        No session either way: this call never carries a bearer (`headers`
        is always `None` below), whether it is the first half of "Continue
        with email" (signed out — §2.6's sign-in door) or the first half of
        "add a verified email to this account" (signed in — §2.5). Which one
        a given call is is decided by `email_verify`, not here, because that
        is the only call the bearer can ride on.

        `{"sent": true}` is the door's answer whether or not the address
        belongs to anything (§2.9.6), so nothing here may read it as more.
        """
        email = (params.email if params is not None else "").strip()
        if not email:
            raise HandlerError("invalid", "Type an email address.")
        try:
            status, body = self._transport(EMAIL_START_URL, {"email": email},
                                           CALL_TIMEOUT_S, None, "POST")
        except Unreachable:
            raise HandlerError(
                "unavailable",
                f"could not reach {host()}. No code was sent.") from None
        if status != 200:
            raise HandlerError(_code_for(status),
                               _email_start_refusal(status, str(body.get("error") or "")))
        return {"sent": True, "email": email}

    def email_verify(self, params: EmailVerifyParams | None = None) -> dict:
        """Spend the code. The bearer is what tells the two doors apart
        (`auth/email.ts`'s own comment): with a session, this is §2.5's "add
        a verified email to this account", and the answer carries no new
        session because there is none to mint. Without one, this call *is*
        the "Continue with email" button — §2.6's own sign-in door — and the
        answer is a session, stored here the way `_resolve` stores one for an
        OAuth door.

        The door may still refuse with `email_attached_to_another_account`
        when the address's guard belongs to somebody else — merging two
        accounts is not built (§2.6, D2) — and that refusal is reported in
        §2.5's own words rather than mapped to something this module invents.

        On success the local link gains an `email` row either way, so §5's
        doors list is the account's own record of what was just attached or
        signed in through; the link is not a credential and the address is
        not stored anywhere else on this Mac.
        """
        email = (params.email if params is not None else "").strip()
        code = (params.code if params is not None else "").strip()
        if not email or not code:
            raise HandlerError("invalid",
                               "Type the address and the six-digit code from "
                               "the email.")
        token = read_token()
        if token is None and not keychain_usable():
            # Before the call, not after: a code that mints a session has
            # nowhere to put it. The add path needs no check of its own kind
            # here — it is spending a session already stored — so this only
            # guards the sign-in branch.
            raise HandlerError(
                "unavailable",
                "this Mac's keychain is not available, so a session could "
                "not be kept. Nothing was stored.")
        try:
            status, body = self._transport(
                EMAIL_VERIFY_URL, {"email": email, "code": code}, CALL_TIMEOUT_S,
                _bearer(token) if token else None, "POST")
        except Unreachable:
            raise HandlerError(
                "unavailable",
                f"could not reach {host()}. " + (
                    "Nothing was stored." if token is None else
                    "The email was not added.")) from None
        error = str(body.get("error") or "")
        if status == 401 and error == "authentication required":
            # The door read the bearer and refused it, which is not the same
            # answer as a wrong code. Leaving the entry in place would have
            # the row claim "signed in" over a session the host has rejected,
            # so this clears it — the same call `delete` makes on the same
            # answer, for the same reason.
            clear_local()
            note()
            raise HandlerError(
                "unavailable",
                "Ginu rejected the stored session, so this Mac is signed out. "
                "The email was not added — sign in again.")
        if status != 200:
            raise HandlerError(_code_for(status),
                               _email_verify_refusal(status, error))
        added = str(body.get("email") or email)
        if token is not None:
            current = read_link()
            _write_link(_remember_door("email", added),
                        name=current.get("name"), picture=current.get("picture"))
            note()
            ui.event(ui.KIND_NOTICE, "   a verified email was added to the account")
            return {"added": True, "email": added}

        # §2.6's own door: this call minted a session instead of attaching to
        # one already held. The email door never gives a name or a picture —
        # unlike `_resolve`'s Apple trap, there is no first-and-only chance to
        # miss — so only the session and the address are read here.
        new_token = str(body.get("session_token") or "")
        if not new_token:
            raise HandlerError(
                "internal", "The sign-in answer carried no session. "
                            "Nothing was stored.")
        try:
            _forget(SESSION_KEY)
            keychain.set(SESSION_KEY, new_token)
            _forget(SESSION_KEY)
            current = read_link()
            _write_link(_remember_door("email", added),
                        name=current.get("name"), picture=current.get("picture"))
        except KeychainUnavailable as keychain_error:
            raise HandlerError(
                "unavailable",
                f"The session could not be kept: {keychain_error}. "
                "Nothing was stored.") from None
        ui.event(ui.KIND_NOTICE, "   signed in through email")
        note()
        self.sync_agreement_soon()
        return {"added": True, "email": added}

    # ── the agreement copy (vori-server ADR 0032) ───────────────────

    def sync_agreement_soon(self) -> threading.Thread:
        """`sync_agreement` on its own thread, returned so a test can join
        it. Every caller is somewhere a person is waiting — a sign-in that
        just landed, an Accept press, a boot — and none of them may wait on
        this."""
        thread = threading.Thread(target=self.sync_agreement,
                                  name="account-agreement", daemon=True)
        thread.start()
        return thread

    def sync_agreement(self) -> str:
        """Send this machine's acceptance record to the signed-in account.

        Returns what happened, in one word, and never raises: `signed-out`
        and `nothing` send no request; `recorded` and `kept` (the host had it
        already) are the two successes; `failed` is logged and left for the
        next sign-in or boot, which send the same record again.
        """
        try:
            token = read_token()
            if token is None:
                return "signed-out"
            from .onboarding import record
            payload = record.sync_payload(record.load())
            if payload is None:
                return "nothing"
            status, body = self._transport(AGREEMENT_URL, payload,
                                           CALL_TIMEOUT_S, _bearer(token),
                                           "POST")
        except Unreachable as error:
            reason = str(error)
        except Exception as error:  # noqa: BLE001 — a copy is never a crash
            reason = f"{type(error).__name__}: {error}"
        else:
            if status == 200:
                kept = body.get("recorded") is False
                ui.event(ui.KIND_NOTICE,
                         "   agreement " + ("already on" if kept else "copied to")
                         + " your Ginu account", ui.DEBUG)
                return "kept" if kept else "recorded"
            reason = f"HTTP {status} {body.get('error') or ''}".strip()
        ui.event(ui.KIND_NOTICE,
                 f"   the agreement could not be copied to your Ginu account "
                 f"({reason}) — it is kept on this Mac and sent again at the "
                 "next sign-in or start", ui.DEBUG)
        return "failed"

    def cancel_flow(self) -> None:
        """Stop an in-flight poll. Sign-out calls this: a flow started by the
        person who is signing out must not land a session afterwards."""
        with self._lock:
            cancel = self._cancel
            self._cancel = None
            self._flow = None
        if cancel is not None:
            cancel.set()


# ── refusals, in the person's words ──────────────────────────────────────

def _code_for(status: int) -> str:
    """The registry's small enum (registry.py:23). A 4xx is a bad request from
    us; a 5xx is the host's; a 429 is worth retrying, not worth debugging."""
    if status == 429:
        return "unavailable"
    if 400 <= status < 500:
        return "invalid"
    return "unavailable"


def _start_refusal(status: int, error: str) -> str:
    if status == 429:
        return ("Ginu is limiting sign-in attempts from this Mac. Try again in "
                "a minute.")
    if status == 501:
        # Every door is in this state before its deploy: the published host
        # answers `api not yet available` for routes that exist in the table.
        return "Ginu's backend does not offer signing in yet. Nothing was opened."
    if status == 404:
        return "Ginu's backend has no sign-in door to start from. Nothing was opened."
    if error == "invalid-provider":
        return "Ginu does not offer that sign-in door. Nothing was opened."
    if status >= 500:
        return (f"Ginu's backend could not start sign-in (HTTP {status}). "
                "Nothing was opened.")
    detail = f" ({error})" if error else ""
    return f"Ginu refused to start sign-in{detail}. Nothing was opened."


def _poll_refusal(status: int, reason: str) -> str:
    """One sentence per terminal reason the door publishes (flow.ts:90), and
    §2.2's own words for the one a person actually meets."""
    if status == 410 or reason == "expired":
        return "Sign-in did not come back. Try again."
    if reason == "flow-unknown":
        return ("That sign-in is no longer waiting — it expired or was already "
                "used. Try again.")
    if reason == "bad-verifier":
        return ("Ginu rejected this sign-in's verifier, so nothing was stored. "
                "Start again.")
    if reason == "burned":
        return ("Ginu set that sign-in aside after three rejected polls. "
                "Nothing was stored — start again.")
    if reason:
        return f"Ginu refused the sign-in ({reason}). Nothing was stored."
    return f"Ginu answered the sign-in in a way this build does not know (HTTP {status})."


def _email_start_refusal(status: int, error: str) -> str:
    """§2.9.5's two throttles are the ones a person actually meets here: the
    per-address one is at most one code a minute, and asking twice inside it
    is the ordinary way to hit it."""
    if status == 429:
        return ("Ginu is not sending another code to that address yet. Wait a "
                "minute and ask again.")
    if status in (501, 404):
        return "Ginu's backend does not offer email sign-in yet. No code was sent."
    if status == 400:
        return "Ginu did not accept that email address. No code was sent."
    if status >= 500:
        return (f"Ginu could not send the code (HTTP {status}). Try again in a "
                "minute.")
    detail = f" ({error})" if error else ""
    return f"Ginu refused to send a code{detail}. Nothing was sent."


def _email_verify_refusal(status: int, error: str) -> str:
    """One sentence per terminal answer the door publishes (`auth/email.ts`).

    A wrong code, an expired code and an address with no pending code are one
    answer on the wire (§2.9.6) and therefore one sentence here — there is
    nothing for this side to tell apart, and telling them apart would leak
    exactly what that design decision declines to leak.
    """
    if error == "email_attached_to_another_account" or status == 409:
        # §2.5's own sentence, verbatim: the one refusal the design names.
        return "That email is already attached to another Ginu account."
    if error == "invalid_or_expired" or status == 401:
        return "That code is wrong or has expired. Ask for a new one."
    if status == 429:
        return "Ginu is limiting this right now. Try again in a minute."
    if status in (501, 404):
        return "Ginu's backend does not offer email sign-in yet. Nothing was added."
    if status >= 500:
        return (f"Ginu could not check the code (HTTP {status}). Nothing was "
                "added.")
    detail = f" ({error})" if error else ""
    return f"Ginu refused the code{detail}. Nothing was added."


def _delete_refusal(status: int, error: str) -> str:
    if status == 501 or status == 404:
        return ("Ginu's backend does not offer account deletion yet. Nothing "
                "was deleted.")
    if status == 429:
        return "Ginu is limiting this right now. Nothing was deleted — try again shortly."
    if status >= 500:
        return (f"Ginu's backend could not queue the deletion (HTTP {status}). "
                "Nothing was deleted.")
    detail = f" ({error})" if error else ""
    return f"Ginu refused to delete the account{detail}. Nothing was deleted."


# ── registration ─────────────────────────────────────────────────────────

def register(registry: Registry, acts: AccountActs | None = None) -> AccountActs:
    """`account.status` and the doors that change it, on the session's one
    registry.

    A query and five commands rather than seven acts: `attach_registry`
    exposes every command as an act, which is what gives the row the ack and
    the replay door (memory spec §9.3) — and what `useWired` reads out of the
    hello frame. §2.9's email door is two commands rather than one because it
    is two calls with a person reading their inbox in between; nothing holds
    a flow open across that.
    """
    acts = acts if acts is not None else AccountActs()
    registry.query("account.status")(acts.status)
    registry.command("account.sign_in", params=SignInParams)(acts.sign_in)
    registry.command("account.sign_out")(acts.sign_out)
    registry.command("account.delete")(acts.delete)
    registry.command("account.email_start", params=EmailStartParams)(acts.email_start)
    registry.command("account.email_verify", params=EmailVerifyParams)(acts.email_verify)

    # The slice is the keychain's value as soon as it is known, never on the
    # caller's thread: the first read of an item can raise a macOS access
    # dialog that blocks until a person answers, and `register` runs inside
    # `Session.start()`, ahead of `models_ready`. Reads no network.
    note_from_keychain_soon()
    # The boot half of the agreement copy's retry. On its own thread for the
    # same reason as the line above, and a no-op signed out.
    acts.sync_agreement_soon()
    return acts
