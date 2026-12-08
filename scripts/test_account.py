#!/usr/bin/env python3
"""The four account doors, against a fake host and a fake keychain.

Everything here is offline: `scripts/run_offline_tests.py` runs it, no
network is touched, and the host is a scripted callable. The fake is the
point, not a compromise — what is being held to account is *this* module's
behaviour: what it stores, what it refuses, what it says, and above all that
nothing is ever stored for a sign-in that did not complete.

What it cannot prove is that the real host behaves as its source says. The
doors are `/api/auth/start`, `/api/auth/poll`, `/api/auth/signout` and
`/api/account/delete` on `CFG.API_BASE_URL`; their shapes are read from
`vori-server`'s `identity/oauth/handler.ts`, `auth/email.ts` and design §2.2,
and no request has ever been made to a deployed one. `/api/account/delete`
does not exist yet at all (its own task builds it), so `delete` is exercised
only against the refusals a host without the route will give.

Two halves:

  * `AccountDoors` — the acts, driven directly, with a fake keychain, a fake
    transport, a fake browser and a fake clock.
  * `DoorsOnTheWire` — the four names over a real WebSocket, because a
    handler that works proves nothing about the door the row gates on
    (`test_extensions_boot_e2e`'s lesson, learned the hard way).

Every test here was red-proved: thirteen mutations of `vori/account.py`
(wrong keychain ref, inline probe, bearer on the probe, local clear on a
refused delete, sign-out reading the token after clearing it, no door dedup,
no probe throttle, unconditional slice write, a one-minute ceiling, the
verifier sent as the challenge, a synchronous ack, an unconfirmed 200 taken
as queued, no keychain pre-check) each turned its named test red, with the
module restored byte-identical in between. The two that needed more than one
line to break are the places the module has two guards for one property: a
test that only saw the outer one would be pinning an implementation detail
rather than the behaviour.

Run:  python scripts/test_account.py
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import account, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.state import runtime, ws  # noqa: E402
from vori.state.registry import HandlerError, Registry  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402
from vori.storage.secrets import KeychainUnavailable  # noqa: E402

CFG.STATE_STORE = True

# The first-run record is read by the agreement copy on every sign-in and
# boot. Pointed at a scratch home for the whole file, so no test here reads
# (or sends) the acceptance of whoever is running it.
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-account-test-")

FLOW = "F" * 22                       # §2.2's /^[A-Za-z0-9_-]{22}$/
TOKEN = "sess-token-abcdefghijklmnop"
OTHER_TOKEN = "sess-token-zyxwvutsrqponmlk"

DOOR = {"door": "google", "email": "alex@example.com"}
NO_EMAIL_DOOR = {"door": "github", "email": None}
ADDED_EMAIL = "robin@vori.dev"


def wait_for(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for the account thread")
        time.sleep(0.002)


class FakeKeychain:
    """`vori.storage.secrets`, with a dict where macOS keeps a keychain and
    a switch for a Mac that has none."""

    def __init__(self, values: dict | None = None, *, usable: bool = True):
        self.values = dict(values or {})
        self.usable = usable

    def _maybe_fail(self) -> None:
        if not self.usable:
            raise KeychainUnavailable("no keychain backend")

    def get(self, ref: str):
        self._maybe_fail()
        return self.values.get(ref)

    def set(self, ref: str, value: str) -> None:
        self._maybe_fail()
        self.values[ref] = value

    def delete(self, ref: str) -> None:
        self._maybe_fail()
        self.values.pop(ref, None)


class FakeHost:
    """The API, as a callable with a script.

    The poll answers from a list, the last entry repeating, so a sign-in can
    be held at `pending` for as long as a test wants one to be. `unreachable`
    names the URLs that raise `Unreachable` — the transport failure that is
    not an HTTP status. Every call is recorded as a tuple, which is how the
    refusal side is checked: "it refused" and "it did not talk to the host"
    are different claims.
    """

    def __init__(self, *, start=(200, {"flow_id": FLOW,
                                       "authorize_url": "https://accounts.example/x"}),
                 polls=((200, {"status": "complete", "session_token": TOKEN,
                               "provider": "google", "email": DOOR["email"]}),),
                 signout=(200, {"signed_out": True}),
                 delete=(200, {"queued": True}),
                 email_start=(200, {"sent": True}),
                 email_verify=(200, {"account_id": "acct-1", "provider": "email",
                                     "email": ADDED_EMAIL, "linked": True}),
                 agreement=(200, {"recorded": True})):
        self.start = start
        self.polls = list(polls)
        self.signout = signout
        self.delete_result = delete
        self.email_start_result = email_start
        self.email_verify_result = email_verify
        self.agreement_result = agreement
        self.agreement_gate = threading.Event()
        self.agreement_gate.set()  # clear() to hold the agreement copy open
        self.unreachable: set[str] = set()
        self.fail_polls = 0        # the next N polls raise Unreachable
        self.calls: list[tuple] = []
        self.block = threading.Event()
        self.block.set()          # clear() to hold every call open
        self.poll_gate = threading.Event()
        self.poll_gate.set()      # clear() to hold the poll open

    def __call__(self, url, payload=None, timeout_s=0.0, headers=None,
                 method="POST"):
        self.calls.append((url, payload, timeout_s, headers, method))
        self.block.wait(2.0)
        if url in self.unreachable:
            raise account.Unreachable("no route to host")
        if url == account.START_URL:
            return self.start
        if url == account.POLL_URL and method == "POST":
            if self.fail_polls > 0:
                self.fail_polls -= 1
                raise account.Unreachable("no route to host")
            self.poll_gate.wait(2.0)
            return self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]
        if url == account.POLL_URL:
            return 405, {"error": "method not allowed"}
        if url == account.SIGN_OUT_URL:
            return self.signout
        if url == account.DELETE_URL:
            return self.delete_result
        if url == account.EMAIL_START_URL:
            return self.email_start_result
        if url == account.EMAIL_VERIFY_URL:
            return self.email_verify_result
        if url == account.AGREEMENT_URL:
            self.agreement_gate.wait(5.0)
            return self.agreement_result
        raise AssertionError(f"the transport was asked for {url}")

    # ── what a test reads back ───────────────────────────────────────

    def urls(self) -> list[str]:
        return [call[0] for call in self.calls]

    def polls_of(self, flow_id: str) -> int:
        return sum(1 for url, payload, *_ in self.calls
                   if url == account.POLL_URL and isinstance(payload, dict)
                   and payload.get("flow_id") == flow_id)


class Clock:
    """A monotonic clock that moves only when the code sleeps — so a poll
    interval, a backoff and the ten-minute ceiling are all real behaviour
    nothing has to wait for. `tick` is the real time one sleep costs: zero
    would make a pending poll a busy loop whose fake clock races to the
    ceiling, so it is small but never nothing."""

    def __init__(self, tick: float = 0.002):
        self.now = 0.0
        self.tick = tick
        self.slept = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept += seconds
        self.now += seconds
        if self.tick:
            time.sleep(self.tick)


class AccountDoors(unittest.TestCase):
    def setUp(self) -> None:
        self.keychain = FakeKeychain()
        self.host = FakeHost()
        self.clock = Clock()
        self.opened: list[str] = []
        self.events: list[str] = []
        self.patches = [
            mock.patch.object(account, "keychain", self.keychain),
            mock.patch.object(ui, "event",
                              lambda kind, text, level=1: self.events.append(text)),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def opener(self, url: str) -> bool:
        """`webbrowser.open`'s contract: True when a browser took it. The
        module refuses on a falsy answer, which is what makes "could not open
        your browser" mean something, so the fake has to return one."""
        self.opened.append(url)
        return True

    def acts(self, *, opener=None, host=None, clock=None) -> account.AccountActs:
        return account.AccountActs(
            transport=host or self.host,
            opener=opener if opener is not None else self.opener,
            now=(clock or self.clock).monotonic,
            sleep=(clock or self.clock).sleep)

    def sign_in(self, acts, provider: str = "google") -> dict:
        return acts.sign_in(account.SignInParams(provider=provider))

    def signed_in(self, token: str = TOKEN, doors=(DOOR,)) -> None:
        self.keychain.values[account.SESSION_KEY] = token
        self.keychain.values[account.LINK_REF] = json.dumps(
            {"v": 1, "doors": list(doors)})

    def notices(self) -> str:
        return " | ".join(self.events)

    # ── account.status (§5) ──────────────────────────────────────────

    def test_signed_out_asks_the_host_nothing(self):
        """A Mac with nothing stored is not a Mac with a question: §5's third
        state is reached only while signed in, so the row's reading costs no
        request at all."""
        report = self.acts().status()
        self.assertEqual(report, {"signed_in": False, "reachable": True,
                                  "doors": []})
        self.assertEqual(self.host.calls, [])

    def test_signed_in_lists_the_doors_this_mac_signed_in_through(self):
        self.signed_in()
        report = self.acts().status()
        self.assertTrue(report["signed_in"])
        self.assertEqual(report["doors"], [DOOR])

    def test_status_answers_before_the_network_does(self):
        """The reader thread every other act and patch queues behind is the
        caller, so the query asks for a probe and returns — it never performs
        one. Held open, the host must not hold up the row."""
        self.signed_in()
        self.host.block.clear()
        try:
            started = time.monotonic()
            report = self.acts().status()
            elapsed = time.monotonic() - started
        finally:
            self.host.block.set()
        self.assertLess(elapsed, 0.5, "status waited for the network")
        self.assertTrue(report["reachable"], "unknown was read as unreachable")

    def test_a_failed_probe_is_what_makes_the_row_unreachable(self):
        """§5 draws `signed in · could not reach vori.dev`, and only a request
        that actually failed may produce it — an unasked question is not
        evidence."""
        self.signed_in()
        self.host.unreachable.add(account.POLL_URL)
        acts = self.acts()
        self.host.block.clear()          # hold the probe open
        try:
            self.assertTrue(acts.status()["reachable"],
                            "unknown was read as unreachable")
        finally:
            self.host.block.set()
        wait_for(lambda: acts.status()["reachable"] is False)
        self.assertEqual(acts.status()["doors"], [DOOR],
                         "the doors went missing with the host")

    def test_a_probe_that_answers_405_is_reachable(self):
        """The probe is a GET on a POST door: 405 is the host answering,
        which is the whole question. It writes nothing, sends nothing and
        spends no rate limit — the door refuses on the method before it reads
        a body."""
        self.signed_in()
        acts = self.acts()
        stored = dict(self.keychain.values)
        acts.status()
        wait_for(lambda: len(self.host.calls) == 1)
        url, payload, _timeout, headers, method = self.host.calls[0]
        self.assertEqual((url, method), (account.POLL_URL, "GET"))
        self.assertIsNone(payload, "the probe sent a body")
        self.assertIsNone(headers, "the probe spent the session")
        self.assertEqual(self.keychain.values, stored, "the probe wrote something")
        self.assertTrue(acts.status()["reachable"])

    # ── account.sign_in (§2.2) ───────────────────────────────────────

    def test_sign_in_opens_the_browser_and_stores_the_session(self):
        """The ack is the start of the flow and nothing is stored by the time
        it comes back: the browser round trip is the poll thread's, which is
        the whole reason a ten-minute ceiling can exist at all."""
        acts = self.acts()
        self.host.poll_gate.clear()          # the browser has not answered
        try:
            answer = self.sign_in(acts)
            self.assertEqual(answer, {"opened": True, "provider": "google"})
            self.assertEqual(self.opened, ["https://accounts.example/x"])
            self.assertEqual(self.keychain.values, {},
                             "the ack waited for the browser")
        finally:
            self.host.poll_gate.set()
        wait_for(lambda: self.keychain.values.get(account.SESSION_KEY))
        self.assertEqual(self.keychain.values[account.SESSION_KEY], TOKEN)
        report = acts.status()
        self.assertTrue(report["signed_in"])
        self.assertEqual(report["doors"], [DOOR])

    def test_the_verifier_never_leaves_in_a_url(self):
        """§2.2: anything that observes the browser learns the flow id and
        cannot redeem it. The poll carries the verifier; nothing the browser
        ever sees does."""
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: [c for c in self.host.calls
                          if c[0] == account.POLL_URL and c[1]])
        poll = [c for c in self.host.calls if c[0] == account.POLL_URL and c[1]][0]
        verifier = poll[1]["verifier"]
        start = self.host.calls[0]
        self.assertEqual(start[0], account.START_URL)
        self.assertEqual(start[1]["challenge"], account.challenge_for(verifier))
        self.assertNotIn(verifier, start[1]["challenge"])
        self.assertNotIn(verifier, self.opened[0], "the verifier reached the browser")
        self.assertNotIn(verifier, json.dumps(self.keychain.values.get(
            account.LINK_REF) or ""))

    def test_a_sign_in_stores_the_session_and_the_link_and_nothing_else(self):
        """The brief's own rule, and the reason `lint_content` exists on the
        vault side: no credential beyond the session, no second copy."""
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.keychain.values.get(account.SESSION_KEY))
        self.assertEqual(set(self.keychain.values),
                         {account.SESSION_KEY, account.LINK_REF})
        self.assertEqual(json.loads(self.keychain.values[account.LINK_REF]),
                         {"v": 1, "doors": [DOOR]})
        self.assertNotIn(TOKEN, self.keychain.values[account.LINK_REF])

    def test_a_second_door_adds_a_row_and_does_not_replace_the_first(self):
        """§5: multiple doors list as multiple lines under one account, and
        the app is the only party that can accumulate them."""
        self.signed_in(doors=({"door": "github", "email": None},))
        self.host.polls = [(200, {"status": "complete", "session_token": TOKEN,
                                  "provider": "google", "email": DOOR["email"]})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: len(json.loads(self.keychain.values[account.LINK_REF])
                             ["doors"]) == 2)
        self.assertEqual(acts.status()["doors"],
                         [DOOR, {"door": "github", "email": None}])

    def test_signing_in_again_through_the_same_door_corrects_its_address(self):
        self.signed_in(doors=({"door": "google", "email": "old@example.com"},))
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: acts.status()["doors"] == [DOOR])
        self.assertEqual(len(acts.status()["doors"]), 1)

    def test_a_second_press_supersedes_the_first(self):
        """The row has no cancel, so a refusal would strand somebody who
        closed the tab. The new flow starts, the old poll stops, and the
        token that lands is the new flow's."""
        self.host.polls = [(200, {"status": "pending"})]
        acts = self.acts()
        self.sign_in(acts)
        first = [c[1]["flow_id"] for c in self.host.calls
                 if c[0] == account.POLL_URL and c[1]][0]
        self.host.polls = [(200, {"status": "complete", "session_token": OTHER_TOKEN,
                                  "provider": "google", "email": DOOR["email"]})]
        self.sign_in(acts)
        wait_for(lambda: self.keychain.values.get(account.SESSION_KEY))
        time.sleep(0.05)
        self.assertEqual(self.keychain.values[account.SESSION_KEY], OTHER_TOKEN)
        polls_of_first = self.host.polls_of(first)
        time.sleep(0.05)
        self.assertEqual(self.host.polls_of(first), polls_of_first,
                         "the superseded flow is still being polled")

    def test_a_poll_may_fail_to_travel_without_losing_the_sign_in(self):
        """A network blip is not a refusal: the flow is still live at the
        host, so the loop keeps asking until the ceiling."""
        self.host.fail_polls = 1
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.keychain.values.get(account.SESSION_KEY))
        self.assertEqual(self.keychain.values[account.SESSION_KEY], TOKEN)
        self.assertGreater(self.host.polls_of(FLOW), 1,
                           "the failed poll was not retried")

    def test_a_rate_limited_poll_backs_off_and_keeps_asking(self):
        """`/api/auth/poll` answers 429 before it looks at the flow, so a 429
        says nothing about the flow — giving up on it would drop a sign-in
        the person is about to finish."""
        self.clock.tick = 0.002
        self.host.polls = [(429, {"status": "rejected", "reason": "rate-limited"}),
                           (200, {"status": "complete", "session_token": TOKEN,
                                  "provider": "google", "email": DOOR["email"]})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.keychain.values.get(account.SESSION_KEY))
        self.assertGreaterEqual(self.clock.slept, account.RETRY_AFTER_LIMIT_S)

    # ── name and picture, the Apple trap (avatar brief) ────

    def test_a_first_sign_in_persists_the_name_and_picture_it_is_given(self):
        """Apple gives a name once, on the very first authorisation, and
        never again — a poll response that carries one and is not stored
        here is gone for good. `picture` is the same shape for Google and
        GitHub's avatar URL."""
        self.host.polls = [(200, {"status": "complete", "session_token": TOKEN,
                                  "provider": "google", "email": DOOR["email"],
                                  "name": "Example Developer",
                                  "picture": "https://example.com/p.jpg"})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.keychain.values.get(account.SESSION_KEY))
        report = acts.status()
        self.assertEqual(report["name"], "Example Developer")
        self.assertEqual(report["picture"], "https://example.com/p.jpg")
        self.assertEqual(json.loads(self.keychain.values[account.LINK_REF]),
                         {"v": 1, "doors": [DOOR], "name": "Example Developer",
                          "picture": "https://example.com/p.jpg"})

    def test_status_says_nothing_about_name_or_picture_when_neither_was_ever_given(self):
        """The sparse shape: an older sign-in (or a provider that never
        sends either) must not read as a person with a blank name — the key
        is simply absent, the same way `reachable`'s absence in an older
        host is not read as unreachable (account.ts's own tolerance)."""
        self.signed_in()
        report = self.acts().status()
        self.assertNotIn("name", report)
        self.assertNotIn("picture", report)

    def test_a_later_sign_in_with_neither_keeps_what_is_already_stored(self):
        """Apple never sends a picture, ever, and may not resend the name
        after the first time either — a second sign-in through a different
        door must not wipe out what the first one gave."""
        self.signed_in(doors=({"door": "google", "email": DOOR["email"]},))
        self.keychain.values[account.LINK_REF] = json.dumps(
            {"v": 1, "doors": [DOOR], "name": "Example Developer",
             "picture": "https://example.com/p.jpg"})
        self.host.polls = [(200, {"status": "complete", "session_token": TOKEN,
                                  "provider": "apple", "email": None})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: any(d["door"] == "apple"
                             for d in acts.status()["doors"]))
        report = acts.status()
        self.assertEqual(report["name"], "Example Developer")
        self.assertEqual(report["picture"], "https://example.com/p.jpg")

    def test_adding_an_email_door_does_not_erase_the_stored_name_or_picture(self):
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        self.keychain.values[account.LINK_REF] = json.dumps(
            {"v": 1, "doors": [NO_EMAIL_DOOR], "name": "Example Developer",
             "picture": "https://example.com/p.jpg"})
        acts = self.acts()
        acts.email_verify(account.EmailVerifyParams(email=ADDED_EMAIL, code="1"))
        report = acts.status()
        self.assertEqual(report["name"], "Example Developer")
        self.assertEqual(report["picture"], "https://example.com/p.jpg")

    # ── the ceiling (the one long wait) ──────────────────────────────

    def test_ten_minutes_then_the_app_stops_and_says_so(self):
        """§2.2: "Ten-minute ceiling, then the app stops and says so." The
        row has no state for it (its three are §5's), so the sentence goes to
        the session log — and nothing whatsoever is stored."""
        self.clock.tick = 0.001
        self.host.polls = [(200, {"status": "pending"})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: "Sign-in did not come back. Try again."
                 in self.notices(), timeout=5.0)
        self.assertGreaterEqual(self.clock.now, account.POLL_CEILING_S)
        self.assertLess(self.clock.now, account.POLL_CEILING_S * 2)
        self.assertEqual(self.keychain.values, {})
        self.assertEqual(acts.status()["signed_in"], False)

    def test_a_flow_the_host_dropped_stops_the_poll_at_once(self):
        """A replayed or unknown flow is terminal: the door says the flow is
        gone, and polling it for ten more minutes would be pretending."""
        self.clock.tick = 0.001
        self.host.polls = [(404, {"status": "rejected", "reason": "flow-unknown"})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.notices())
        self.assertIn("no longer waiting", self.notices())
        self.assertLess(self.clock.now, account.POLL_CEILING_S)
        self.assertEqual(self.keychain.values, {})

    def test_a_burned_flow_says_nothing_was_stored(self):
        self.host.polls = [(401, {"status": "rejected", "reason": "burned"})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.notices())
        self.assertIn("three rejected polls", self.notices())
        self.assertEqual(self.keychain.values, {})

    # ── the refusal side of sign-in ──────────────────────────────────

    def test_a_host_without_sign_in_yet_is_said_so(self):
        """Today's deployed state: the route answers `api not yet available`.
        The person is told the door is not there, and nothing is opened or
        kept."""
        self.host.start = (501, {"error": "api not yet available"})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            self.sign_in(acts)
        self.assertIn("does not offer signing in yet", raised.exception.message)
        self.assertEqual(raised.exception.code, "unavailable")
        self.assertEqual(self.opened, [])
        self.assertEqual(self.keychain.values, {})
        self.assertFalse(acts.status()["signed_in"])

    def test_an_unreachable_host_is_named_and_nothing_is_opened(self):
        self.host.unreachable.add(account.START_URL)
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            self.sign_in(acts)
        self.assertIn(account.host(), raised.exception.message)
        self.assertIn("Nothing was opened", raised.exception.message)
        self.assertEqual(self.opened, [])

    def test_a_rate_limited_start_is_said_so(self):
        self.host.start = (429, {"error": "rate-limited"})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            self.sign_in(acts)
        self.assertIn("limiting sign-in attempts", raised.exception.message)
        self.assertEqual(self.opened, [])

    def test_a_provider_vori_does_not_offer_is_refused_without_a_request(self):
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            self.sign_in(acts, provider="myspace")
        self.assertIn("myspace", raised.exception.message)
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.opened, [])

    def test_an_unnamed_provider_is_refused_without_a_request(self):
        """ADR 0035: refuse rather than default wider. `SignInParams` has no
        default, so the wire-level version of this (an empty `{}`) is a
        pydantic error before `sign_in` even runs — this is the direct-call
        defence for the same rule."""
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.sign_in(account.SignInParams(provider=""))
        self.assertIn("No sign-in door was named", raised.exception.message)
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.opened, [])

    def test_a_mac_with_no_keychain_is_refused_before_the_browser(self):
        """Sending somebody to a consent page for a session that has nowhere
        to be kept is worse than saying so (storage spec §7: needs-credentials,
        never a plaintext fallback)."""
        self.keychain.usable = False
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            self.sign_in(acts)
        self.assertIn("keychain", raised.exception.message)
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.opened, [])

    def test_a_browser_that_will_not_open_is_said_so_and_stores_nothing(self):
        def refuse(url: str) -> bool:
            return False

        acts = self.acts(opener=refuse)
        with self.assertRaises(HandlerError) as raised:
            self.sign_in(acts)
        self.assertIn("could not open your browser",
                      raised.exception.message.lower())
        time.sleep(0.05)
        self.assertEqual(self.host.polls_of(FLOW), 0, "polling a browser-less flow")
        self.assertEqual(self.keychain.values, {})

    def test_an_answer_with_no_address_to_open_is_a_refusal(self):
        self.host.start = (200, {"flow_id": FLOW, "authorize_url": ""})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            self.sign_in(acts)
        self.assertIn("no address to open", raised.exception.message)
        self.assertEqual(self.opened, [])

    def test_a_complete_answer_with_no_token_stores_nothing(self):
        self.host.polls = [(200, {"status": "complete", "provider": "google"})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.notices())
        self.assertIn("no session", self.notices())
        self.assertEqual(self.keychain.values, {})

    # ── account.sign_out (§2.7) ──────────────────────────────────────

    def test_sign_out_deletes_this_macs_half_and_tells_the_host(self):
        self.signed_in()
        acts = self.acts()
        self.assertEqual(acts.sign_out(), {"signed_out": True})
        self.assertEqual(self.keychain.values, {})
        self.assertFalse(acts.status()["signed_in"])
        wait_for(lambda: account.SIGN_OUT_URL in self.host.urls())
        _url, payload, _timeout, headers, method = [
            c for c in self.host.calls if c[0] == account.SIGN_OUT_URL][0]
        self.assertEqual(method, "POST")
        self.assertIsNone(payload)
        self.assertEqual(headers, {"Authorization": f"Bearer {TOKEN}"})

    def test_offline_sign_out_still_signs_this_mac_out(self):
        """§2.7: delete the entry and queue the revoke. The revoke is the
        host's business and the person is signed out either way, so a failure
        is a log line and never a still-signed-in row."""
        self.signed_in()
        self.host.unreachable.add(account.SIGN_OUT_URL)
        acts = self.acts()
        acts.sign_out()
        self.assertEqual(self.keychain.values, {})
        self.assertFalse(acts.status()["signed_in"])
        wait_for(lambda: any("revoke" in event for event in self.events))

    def test_sign_out_stops_a_sign_in_that_is_still_polling(self):
        """A flow started by the person who is signing out must not land a
        session afterwards."""
        self.host.polls = [(200, {"status": "pending"})]
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.host.polls_of(FLOW) > 0)
        acts.sign_out()
        self.host.polls = [(200, {"status": "complete", "session_token": TOKEN,
                                  "provider": "google", "email": DOOR["email"]})]
        time.sleep(0.05)
        self.assertEqual(self.keychain.values, {})
        self.assertFalse(acts.status()["signed_in"])

    def test_signing_out_when_not_signed_in_is_not_an_error(self):
        acts = self.acts()
        self.assertEqual(acts.sign_out(), {"signed_out": True})
        self.assertEqual(self.host.calls, [])

    # ── account.delete (§3.1) ────────────────────────────────────────

    def test_delete_is_refused_when_this_mac_is_not_signed_in(self):
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.delete()
        self.assertIn("not signed in", raised.exception.message)
        self.assertEqual(self.host.calls, [])

    def test_delete_against_a_host_without_the_endpoint_deletes_nothing(self):
        """§9.1 publishes the route and a separate task builds it. Until then
        the honest answer is the host's refusal, and this Mac stays signed in:
        clearing the keychain would drop somebody to signed-out for an account
        that still exists."""
        self.signed_in()
        self.host.delete_result = (501, {"error": "api not yet available"})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.delete()
        self.assertIn("does not offer account deletion yet",
                      raised.exception.message)
        self.assertIn("Nothing was deleted", raised.exception.message)
        self.assertEqual(self.keychain.values[account.SESSION_KEY], TOKEN)
        self.assertTrue(acts.status()["signed_in"])

    def test_delete_queued_clears_this_mac_and_returns_the_hosts_own_answer(self):
        """§3.1 step 3 answers `{"queued": true}`; the sentence the person
        reads is the row's to build from the doors, so nothing is invented
        here — `emailed` is exactly the field the host did not send."""
        self.signed_in()
        acts = self.acts()
        data = acts.delete()
        self.assertEqual(data, {"queued": True})
        self.assertEqual(self.keychain.values, {})
        self.assertFalse(acts.status()["signed_in"])
        _url, payload, _timeout, headers, method = [
            c for c in self.host.calls if c[0] == account.DELETE_URL][0]
        self.assertEqual((method, payload), ("POST", None))
        self.assertEqual(headers, {"Authorization": f"Bearer {TOKEN}"})

    def test_delete_the_host_does_not_confirm_deletes_nothing(self):
        self.signed_in()
        self.host.delete_result = (200, {"queued": False})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.delete()
        self.assertIn("did not confirm", raised.exception.message)
        self.assertEqual(self.keychain.values[account.SESSION_KEY], TOKEN)

    def test_delete_with_a_rejected_session_signs_this_mac_out(self):
        """A bearer the host will not accept is not a session this Mac can
        keep: leaving it in place would have the row claim "signed in"
        forever."""
        self.signed_in()
        self.host.delete_result = (401, {"error": "authentication required"})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.delete()
        self.assertIn("sign in again", raised.exception.message.lower())
        self.assertEqual(self.keychain.values, {})
        self.assertFalse(acts.status()["signed_in"])

    def test_delete_that_cannot_reach_the_host_deletes_nothing(self):
        self.signed_in()
        self.host.unreachable.add(account.DELETE_URL)
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.delete()
        self.assertIn("Nothing was deleted", raised.exception.message)
        self.assertEqual(self.keychain.values[account.SESSION_KEY], TOKEN)

    # ── account.email_start / account.email_verify (§2.9, §2.5) ──────

    def test_a_code_is_mailed_to_the_address_typed_and_nothing_is_stored(self):
        """§2.9's first call is §2.9's wire shape: the address and no bearer.
        The session is required to *reach* here (next test), but it is not
        spent on the call that mails a code — §2.5 makes the verify the call
        that carries it."""
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        stored = dict(self.keychain.values)
        answer = self.acts().email_start(
            account.EmailStartParams(email=f"  {ADDED_EMAIL}  "))
        self.assertEqual(answer, {"sent": True, "email": ADDED_EMAIL},
                         "the address was not trimmed for the person")
        url, payload, _timeout, headers, method = self.host.calls[-1]
        self.assertEqual((url, method), (account.EMAIL_START_URL, "POST"))
        self.assertEqual(payload, {"email": ADDED_EMAIL})
        self.assertIsNone(headers, "a code was requested with the session")
        self.assertEqual(self.keychain.values, stored,
                         "asking for a code wrote something")

    def test_email_start_needs_no_session_signed_out_too(self):
        """"Continue with email" is `email_start` with nobody signed in yet —
        the same call §2.5's add-email form makes, and the same no-bearer
        wire shape either way (the previous test)."""
        acts = self.acts()
        answer = acts.email_start(account.EmailStartParams(email=ADDED_EMAIL))
        self.assertEqual(answer, {"sent": True, "email": ADDED_EMAIL})
        url, payload, _timeout, headers, method = self.host.calls[-1]
        self.assertEqual((url, method), (account.EMAIL_START_URL, "POST"))
        self.assertEqual(payload, {"email": ADDED_EMAIL})
        self.assertIsNone(headers)
        self.assertEqual(self.keychain.values, {})

    def test_email_verify_signed_out_mints_a_session_through_the_email_door(self):
        """§2.6's own door: no bearer went out, so the host resolved an
        account and answered with a session, which this stores the same way
        a sign-in through a provider does."""
        self.host.email_verify_result = (200, {
            "account_id": "acct-2", "provider": "email", "email": ADDED_EMAIL,
            "linked": True, "session_token": OTHER_TOKEN})
        acts = self.acts()
        answer = acts.email_verify(account.EmailVerifyParams(
            email=ADDED_EMAIL, code=" 123456 "))
        self.assertEqual(answer, {"added": True, "email": ADDED_EMAIL})
        url, payload, _timeout, headers, method = self.host.calls[-1]
        self.assertEqual((url, method), (account.EMAIL_VERIFY_URL, "POST"))
        self.assertEqual(payload, {"email": ADDED_EMAIL, "code": "123456"})
        self.assertIsNone(headers, "a fresh sign-in carried a bearer it never had")
        self.assertEqual(self.keychain.values[account.SESSION_KEY], OTHER_TOKEN)
        self.assertEqual(acts.status()["doors"], [{"door": "email", "email": ADDED_EMAIL}])

    def test_email_verify_signed_out_with_no_session_in_the_answer_stores_nothing(self):
        """The host's own contract for this branch is a `session_token` — an
        answer without one is a bug on the wire, not a wrong code, so nothing
        is stored on the strength of it."""
        self.host.email_verify_result = (200, {
            "account_id": "acct-2", "provider": "email", "email": ADDED_EMAIL,
            "linked": True})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.email_verify(account.EmailVerifyParams(email=ADDED_EMAIL, code="123456"))
        self.assertIn("carried no session", raised.exception.message)
        self.assertEqual(self.keychain.values, {})

    def test_the_verify_carries_the_bearer_and_adds_the_email_door(self):
        """§2.5: the account is already known, so the answer mints no session
        and the local link gains the row the sign-in row draws. Held to both
        halves — the header that makes it the added-email path, and the doors
        the row reads back."""
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        acts = self.acts()
        answer = acts.email_verify(account.EmailVerifyParams(
            email=ADDED_EMAIL, code=" 123456 "))
        self.assertEqual(answer, {"added": True, "email": ADDED_EMAIL})
        url, payload, _timeout, headers, method = self.host.calls[-1]
        self.assertEqual((url, method), (account.EMAIL_VERIFY_URL, "POST"))
        self.assertEqual(payload, {"email": ADDED_EMAIL, "code": "123456"})
        self.assertEqual(headers, {"Authorization": f"Bearer {TOKEN}"},
                         "the verify did not carry the session, so the door "
                         "resolved an account instead of attaching to one")
        self.assertEqual(acts.status()["doors"],
                         [NO_EMAIL_DOOR, {"door": "email", "email": ADDED_EMAIL}],
                         "§5's door order is not the link's order")
        self.assertEqual(self.keychain.values[account.SESSION_KEY], TOKEN,
                         "adding an email replaced the session")

    def test_a_second_address_corrects_the_email_row_instead_of_adding_one(self):
        """One row per door name (`_remember_door`): adding a second address
        is a correction, not a second door, so §5's list cannot grow a
        duplicate the backend does not have."""
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        acts = self.acts()
        acts.email_verify(account.EmailVerifyParams(email=ADDED_EMAIL, code="1"))
        # The door answers the address it normalised, so the row follows the
        # door and not what was typed — the same value §2.4's guard keys on.
        self.host.email_verify_result = (200, {"provider": "email",
                                               "email": "other@vori.dev",
                                               "linked": True})
        acts.email_verify(account.EmailVerifyParams(email="Other@Vori.dev", code="1"))
        self.assertEqual([d for d in acts.status()["doors"] if d["door"] == "email"],
                         [{"door": "email", "email": "other@vori.dev"}])

    def test_an_address_held_by_another_account_is_refused_in_the_designs_words(self):
        """§2.5's own sentence for the one refusal it names. Nothing is
        stored: the account that holds the address keeps it, and this Mac's
        link is untouched."""
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        self.host.email_verify_result = (409, {"error": "email_attached_to_another_account"})
        stored = dict(self.keychain.values)
        with self.assertRaises(HandlerError) as raised:
            self.acts().email_verify(account.EmailVerifyParams(
                email=ADDED_EMAIL, code="123456"))
        self.assertEqual(raised.exception.message,
                         "That email is already attached to another Ginu account.")
        self.assertEqual(self.keychain.values, stored)

    def test_a_wrong_code_is_one_answer_and_stores_nothing(self):
        """§2.9.6 collapses a wrong code, an expired one and no pending code
        at all into one reply; this side has nothing to tell apart and must
        not invent a distinction the door declined to publish."""
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        self.host.email_verify_result = (401, {"error": "invalid_or_expired"})
        stored = dict(self.keychain.values)
        with self.assertRaises(HandlerError) as raised:
            self.acts().email_verify(account.EmailVerifyParams(
                email=ADDED_EMAIL, code="000000"))
        self.assertIn("wrong or has expired", raised.exception.message)
        self.assertNotIn("session", raised.exception.message,
                         "a wrong code was reported as a dead session")
        self.assertEqual(self.keychain.values, stored)

    def test_a_rejected_session_signs_this_mac_out_rather_than_storing_an_email(self):
        """`authentication required` is a different answer from a wrong code
        on the same status, and leaving the entry in place would have the row
        claim "signed in" over a session the host has rejected. Same call
        `delete` makes on the same answer."""
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        self.host.email_verify_result = (401, {"error": "authentication required"})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.email_verify(account.EmailVerifyParams(
                email=ADDED_EMAIL, code="123456"))
        self.assertIn("signed out", raised.exception.message)
        self.assertEqual(self.keychain.values, {})
        self.assertFalse(acts.status()["signed_in"])

    def test_an_empty_address_or_code_never_reaches_the_host(self):
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.email_start(account.EmailStartParams(email="   "))
        self.assertIn("Type an email address", raised.exception.message)
        with self.assertRaises(HandlerError) as raised:
            acts.email_verify(account.EmailVerifyParams(email=ADDED_EMAIL, code=" "))
        self.assertIn("six-digit code", raised.exception.message)
        self.assertEqual(self.host.calls, [])

    def test_a_host_that_cannot_be_reached_says_so_and_adds_nothing(self):
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        self.host.unreachable.add(account.EMAIL_VERIFY_URL)
        stored = dict(self.keychain.values)
        with self.assertRaises(HandlerError) as raised:
            self.acts().email_verify(account.EmailVerifyParams(
                email=ADDED_EMAIL, code="123456"))
        self.assertIn("could not reach", raised.exception.message)
        self.assertEqual(self.keychain.values, stored)

    def test_a_backend_without_the_email_door_is_refused_in_words(self):
        """Every route is 501 before its deploy (§9.1), so this is the answer
        a person meets today rather than a hypothetical."""
        self.signed_in(doors=(NO_EMAIL_DOOR,))
        self.host.email_start_result = (501, {"error": "api not yet available"})
        self.host.email_verify_result = (501, {"error": "api not yet available"})
        acts = self.acts()
        with self.assertRaises(HandlerError) as raised:
            acts.email_start(account.EmailStartParams(email=ADDED_EMAIL))
        self.assertIn("does not offer email sign-in yet", raised.exception.message)
        with self.assertRaises(HandlerError) as raised:
            acts.email_verify(account.EmailVerifyParams(email=ADDED_EMAIL, code="1"))
        self.assertIn("does not offer email sign-in yet", raised.exception.message)

    # ── the numbers the design fixes ─────────────────────────────────

    def test_the_doors_and_intervals_are_the_designs_own(self):
        """§2.2 and §2.3: three provider doors, none of them a default — the
        row names one explicitly on every press — a poll every two seconds,
        ten minutes and no more. Nothing else in the tree holds these — a
        build that drifted to a one-minute ceiling would look identical from
        the outside."""
        self.assertEqual(account.STARTABLE_PROVIDERS, ("google", "apple", "github"))
        self.assertFalse(hasattr(account, "DEFAULT_PROVIDER"),
                         "a default provider is exactly what ADR 0035 refuses")
        self.assertEqual(account.POLL_INTERVAL_S, 2.0)
        self.assertEqual(account.POLL_CEILING_S, 600.0)
        self.assertEqual(account.SESSION_KEY, "ginu/account/session")

    def test_rendering_the_row_again_does_not_ask_the_host_again(self):
        """The query runs on every profile render. One probe a minute is what
        keeps that from being a request per paint — and the minute after,
        it does ask again."""
        self.signed_in()
        acts = self.acts()
        acts.status()
        wait_for(lambda: len(self.host.calls) == 1)
        for _ in range(5):
            acts.status()
        time.sleep(0.05)
        self.assertEqual(len(self.host.calls), 1, "the probe is not throttled")
        self.clock.now += account.PROBE_TTL_S
        acts.status()
        wait_for(lambda: len(self.host.calls) == 2)

    def test_a_probe_with_no_news_does_not_republish_the_slice(self):
        """Probe → patch → refetch → probe is a loop, and it converges only
        while a probe that learned nothing writes nothing."""
        runtime.reset()
        account.reset_for_tests()
        self.addCleanup(runtime.reset)
        self.signed_in()
        acts = self.acts()
        acts.status()
        wait_for(lambda: account.POLL_URL in self.host.urls())
        time.sleep(0.05)
        data, version = runtime.get().snapshot("account")
        self.assertTrue(data["reachable"])
        self.assertEqual(version, 0,
                         "a probe with nothing to report republished the slice")

    # ── the slice: how a finished sign-in reaches the row ────────────

    def test_a_resolved_sign_in_pushes_the_slice_the_row_watches(self):
        """`account.status` is refetched when the `account` slice patches
        (connection/query.ts). Without this the row would sit on "not signed
        in" until the person navigated away and back."""
        runtime.reset()
        account.reset_for_tests()
        self.addCleanup(runtime.reset)
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: runtime.get().snapshot("account")[0].get("signed_in"))
        data, _version = runtime.get().snapshot("account")
        self.assertEqual(data["doors"], [DOOR])
        self.assertTrue(data["reachable"])

    def test_register_makes_the_slice_the_keychains_value(self):
        """From the first paint: a Mac that is signed in does not read as
        signed out until somebody clicks."""
        runtime.reset()
        account.reset_for_tests()
        self.addCleanup(runtime.reset)
        self.signed_in()
        account.register(Registry(), acts=self.acts())
        wait_for(lambda: runtime.get().snapshot("account")[0]["signed_in"])
        data, _version = runtime.get().snapshot("account")
        self.assertTrue(data["signed_in"])
        self.assertEqual(data["doors"], [DOOR])

    def test_a_keychain_read_that_hangs_does_not_block_register(self):
        """`register` runs inside `Session.start()`, ahead of `models_ready`.
        A macOS access dialog blocks `SecItemCopyMatching` until a person
        answers, so a read that never returns must not hold the caller — and
        when it does return, the slice catches up."""
        runtime.reset()
        account.reset_for_tests()
        self.addCleanup(runtime.reset)
        self.signed_in()
        release = threading.Event()
        real_get = self.keychain.get

        def hung(ref):
            release.wait(30)
            return real_get(ref)

        self.keychain.get = hung
        self.addCleanup(release.set)
        started = time.monotonic()
        account.register(Registry(), acts=self.acts())
        self.assertLess(time.monotonic() - started, 1.0, "register waited on the keychain")
        data, _ = runtime.get().snapshot("account")
        self.assertFalse(data["signed_in"], "signed-out until the keychain answers")
        release.set()
        wait_for(lambda: runtime.get().snapshot("account")[0]["signed_in"])

    def test_a_refused_keychain_read_reads_signed_out_and_boot_survives(self):
        runtime.reset()
        account.reset_for_tests()
        self.addCleanup(runtime.reset)

        def refused(ref):
            raise RuntimeError("-60008 user cancelled")

        self.keychain.get = refused
        account.register(Registry(), acts=self.acts())
        time.sleep(0.2)
        data, _ = runtime.get().snapshot("account")
        self.assertFalse(data["signed_in"])

    def test_one_boot_reads_each_item_once(self):
        """Each read can be its own dialog, so the token and the link are read
        once each however many callers ask, until something writes."""
        account.reset_for_tests()
        self.signed_in()
        reads: list[str] = []
        real_get = self.keychain.get
        self.keychain.get = lambda ref: (reads.append(ref), real_get(ref))[1]
        for _ in range(3):
            account.read_token()
            account.read_link()
            account.keychain_usable()
        self.assertEqual(sorted(reads), sorted([account.SESSION_KEY, account.LINK_REF]))
        account.clear_local()
        self.assertIsNone(account.read_token(), "a clear must not serve the old value")


# ── the agreement copy (vori-server ADR 0032) ────────────────────────────

ACCEPTED = {
    "agreement": {"version": "1", "sha256": "a" * 64,
                  "accepted_at": "2026-09-20T08:15:02Z",
                  "app_version": "0.1.0", "declined_at": None},
    "privacy_notice": {"version": "1", "sha256": "b" * 64},
}

#: What the host must be sent for `ACCEPTED`: the record's own six fields,
#: the acceptance time as recorded on this machine, nothing else.
ACCEPTED_PAYLOAD = {
    "terms_version": "1", "terms_sha256": "a" * 64,
    "privacy_version": "1", "privacy_sha256": "b" * 64,
    "accepted_at": "2026-09-20T08:15:02Z", "app_version": "0.1.0",
}


class AgreementCopy(unittest.TestCase):
    """Acceptance stays local-first; a signed-in account gets a copy.
    The property each test holds is one of the user's rules: the copy
    goes on sign-in, on a new acceptance and on every boot; it is the record
    as written, never re-stamped; and nothing — not a host that is down, not
    a host that hangs — stands between a person and signing in.
    """

    # The doors' own fixture, borrowed rather than inherited so the doors'
    # tests do not run a second time under this class.
    opener = AccountDoors.opener
    acts = AccountDoors.acts
    sign_in = AccountDoors.sign_in
    signed_in = AccountDoors.signed_in
    notices = AccountDoors.notices

    def setUp(self) -> None:
        AccountDoors.setUp(self)
        from vori.onboarding import record
        self.record = record
        self.addCleanup(self.forget_record)
        runtime.reset()
        account.reset_for_tests()
        self.addCleanup(runtime.reset)

    def forget_record(self) -> None:
        try:
            os.remove(self.record.path())
        except FileNotFoundError:
            pass

    def accepted(self, **overrides) -> None:
        rec = self.record.FirstRunRecord(
            agreement=dict(ACCEPTED["agreement"], **overrides),
            privacy_notice=dict(ACCEPTED["privacy_notice"]))
        self.record.save(rec)

    def copies(self) -> list[tuple]:
        return [c for c in self.host.calls if c[0] == account.AGREEMENT_URL]

    def wait_for_copies(self, n: int) -> list[tuple]:
        wait_for(lambda: len(self.copies()) >= n)
        return self.copies()

    def test_signing_in_copies_the_record_to_the_account(self):
        self.accepted()
        self.sign_in(self.acts())
        (url, payload, _t, headers, method), = self.wait_for_copies(1)
        self.assertEqual(method, "POST")
        self.assertEqual(payload, ACCEPTED_PAYLOAD,
                         "the copy is not the record as written")
        self.assertEqual(headers, {"Authorization": f"Bearer {TOKEN}"},
                         "the copy was not sent with the session just minted")

    def test_signing_in_through_email_copies_it_too(self):
        self.accepted()
        self.host.email_verify_result = (200, {"session_token": TOKEN,
                                               "email": ADDED_EMAIL})
        self.acts().email_verify(account.EmailVerifyParams(
            email=ADDED_EMAIL, code="123456"))
        (_u, payload, _t, headers, _m), = self.wait_for_copies(1)
        self.assertEqual(payload, ACCEPTED_PAYLOAD)
        self.assertEqual(headers, {"Authorization": f"Bearer {TOKEN}"})

    def test_a_copy_that_hangs_does_not_hold_up_sign_in(self):
        """The copy is held open for as long as the test likes; the session
        must land, and the row must read signed in, regardless."""
        self.accepted()
        self.host.agreement_gate.clear()
        self.addCleanup(self.host.agreement_gate.set)
        acts = self.acts()
        self.sign_in(acts)
        wait_for(lambda: self.keychain.values.get(account.SESSION_KEY) == TOKEN)
        wait_for(lambda: runtime.get().snapshot("account")[0].get("signed_in"))
        self.assertTrue(acts.status()["signed_in"])
        self.wait_for_copies(1)   # …and the copy really was in flight

    def test_a_copy_that_hangs_does_not_hold_up_the_email_sign_in_ack(self):
        """The email door answers the person's own press, so it is the one
        place an inline copy would make them wait: the ack must come back
        while the copy is still held open."""
        self.accepted()
        self.host.email_verify_result = (200, {"session_token": TOKEN,
                                               "email": ADDED_EMAIL})
        self.host.agreement_gate.clear()
        self.addCleanup(self.host.agreement_gate.set)
        started = time.monotonic()
        answer = self.acts().email_verify(account.EmailVerifyParams(
            email=ADDED_EMAIL, code="123456"))
        self.assertLess(time.monotonic() - started, 1.0,
                        "the sign-in waited for the agreement copy")
        self.assertEqual(answer, {"added": True, "email": ADDED_EMAIL})
        self.assertEqual(self.keychain.values.get(account.SESSION_KEY), TOKEN)
        self.wait_for_copies(1)

    def test_a_failed_copy_still_signs_in_and_says_so_in_the_log(self):
        for failure in ("unreachable", (500, {"error": "internal"}),
                        (404, {"error": "not found"}), (401, {"error": "authentication required"})):
            with self.subTest(failure=failure):
                self.keychain.values.clear()
                runtime.reset()
                account.reset_for_tests()
                self.host.calls.clear()
                self.events.clear()
                self.accepted()
                if failure == "unreachable":
                    self.host.unreachable.add(account.AGREEMENT_URL)
                else:
                    self.host.unreachable.discard(account.AGREEMENT_URL)
                    self.host.agreement_result = failure
                acts = self.acts()
                self.sign_in(acts)
                self.wait_for_copies(1)
                wait_for(lambda: "could not be copied" in self.notices())
                self.assertEqual(self.keychain.values.get(account.SESSION_KEY), TOKEN,
                                 "a failed copy cost the sign-in")
                self.assertTrue(acts.status()["signed_in"])
                self.assertIn("next sign-in or start", self.notices())

    def test_a_failed_copy_is_sent_again_at_the_next_boot(self):
        self.accepted()
        self.host.unreachable.add(account.AGREEMENT_URL)
        acts = self.acts()
        self.sign_in(acts)
        self.wait_for_copies(1)
        wait_for(lambda: "could not be copied" in self.notices())

        # The next start: same Mac, same keychain, the host back.
        self.host.unreachable.discard(account.AGREEMENT_URL)
        runtime.reset()
        account.reset_for_tests()
        account.register(Registry(), acts=self.acts())
        first, second = self.wait_for_copies(2)
        self.assertEqual(second[1], first[1], "the retry sent a different record")
        self.assertEqual(second[3], {"Authorization": f"Bearer {TOKEN}"})

    def test_every_boot_while_signed_in_sends_it_and_kept_is_success(self):
        """The host keys the copy on its content, so the boot's re-send is a
        no-op there (`recorded: false`) and is not reported as a failure."""
        self.accepted()
        self.signed_in()
        self.host.agreement_result = (200, {"recorded": False})
        acts = self.acts()
        self.assertEqual(acts.sync_agreement(), "kept")
        self.assertNotIn("could not be copied", self.notices())
        account.register(Registry(), acts=acts)
        self.assertEqual(len(self.wait_for_copies(2)), 2)

    def test_a_new_acceptance_while_signed_in_is_copied_at_once(self):
        """Accepting a new version in a running session sends the new record
        then — not at the next boot — with the new version and its own time."""
        from vori.onboarding import acts as onboarding_acts
        self.accepted()
        self.signed_in()
        legal = self.record.shipped_legal()
        terms, privacy = legal.get("terms") or {}, legal.get("privacy") or {}
        params = {"terms_version": terms.get("version") or "2",
                  "terms_sha256": terms.get("sha256") or "c" * 64,
                  "privacy_version": privacy.get("version") or "2",
                  "privacy_sha256": privacy.get("sha256") or "d" * 64,
                  "reporting_enabled": False}

        class Session:
            _state_session = None
            _account = self.acts()

        ok, why = onboarding_acts.accept(Session(), params)
        self.assertTrue(ok, why)
        (_u, payload, _t, headers, _m), = self.wait_for_copies(1)
        rec = self.record.load()
        self.assertEqual(payload["terms_sha256"], params["terms_sha256"])
        self.assertEqual(payload["privacy_sha256"], params["privacy_sha256"])
        self.assertEqual(payload["accepted_at"], rec.agreement["accepted_at"])
        self.assertNotEqual(payload["accepted_at"], ACCEPTED_PAYLOAD["accepted_at"])
        self.assertEqual(headers, {"Authorization": f"Bearer {TOKEN}"})

    def test_signed_out_sends_nothing(self):
        self.accepted()
        acts = self.acts()
        self.assertEqual(acts.sync_agreement(), "signed-out")
        account.register(Registry(), acts=acts)
        time.sleep(0.1)
        self.assertEqual(self.copies(), [])

    def test_a_decline_or_a_half_record_sends_nothing(self):
        self.signed_in()
        for overrides, privacy in (({"declined_at": "2026-09-20T08:00:00Z",
                                     "accepted_at": None}, ACCEPTED["privacy_notice"]),
                                   ({}, {})):
            with self.subTest(overrides=overrides):
                self.record.save(self.record.FirstRunRecord(
                    agreement=dict(ACCEPTED["agreement"], **overrides),
                    privacy_notice=dict(privacy)))
                self.assertEqual(self.acts().sync_agreement(), "nothing")
        self.assertEqual(self.copies(), [])


# ── the door, over a real socket ─────────────────────────────────────────

class TestClient:
    """A minimal RFC 6455 client, the same one `test_consequential.py` uses:
    the door the browser gates on is the hello frame, and only a socket can
    show what is in it."""

    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
             f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        assert b"101" in self.rfile.readline()
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self._iter = ws.FrameReader(self.rfile).messages()

    def send(self, obj: dict) -> None:
        self.sock.sendall(ws.encode_text(json.dumps(obj), mask=True))

    def recv(self, want_type: str | None = None, timeout: float = 5.0) -> dict | None:
        deadline = time.time() + timeout
        self.sock.settimeout(timeout)
        while time.time() < deadline:
            try:
                _, payload = next(self._iter)
            except (StopIteration, OSError):
                return None
            msg = json.loads(payload.decode())
            if want_type is None or msg.get("type") == want_type:
                return msg
        return None


class DoorsOnTheWire(unittest.TestCase):
    def test_the_four_doors_the_row_gates_on_are_served(self):
        runtime.reset()
        account.reset_for_tests()
        self.addCleanup(runtime.reset)
        keychain = FakeKeychain()
        quiet = mock.patch.object(ui, "event", lambda *a, **k: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        stopped = mock.patch.object(account, "keychain", keychain)
        stopped.start()
        self.addCleanup(stopped.stop)
        host = FakeHost()
        reg = Registry()
        account.register(reg, acts=account.AccountActs(
            transport=host, opener=lambda url: True))

        rt = runtime.get()
        relay = Relay(rt)
        with tempfile.TemporaryDirectory() as web:
            pathlib.Path(web, "index.html").write_text("<title>v</title>")
            srv = StateServer(rt, relay, port=0, web_root=web)
            srv.attach_registry(reg)
            try:
                client = TestClient(srv.port)
                client.send({"type": "have", "versions": {}})
                hello = client.recv("hello")
                for act in ("account.sign_in", "account.sign_out", "account.delete",
                            "account.email_start", "account.email_verify"):
                    self.assertIn(act, hello["acts"], f"{act} is not served")
                self.assertIn("account.status", hello["queries"])

                client.send({"type": "query", "id": "q_1",
                             "name": "account.status", "params": {}})
                result = client.recv("result")
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["data"],
                                 {"signed_in": False, "reachable": True,
                                  "doors": []})

                # The row sends `{}` — it arms the button in the browser
                # (AccountRow's own confirm step), so a door that rode
                # `commands.CONSEQUENTIAL_ACTS` would refuse every press.
                client.send({"type": "act", "id": "a_2", "name": "account.delete",
                             "params": {}})
                ack = client.recv("ack")
                self.assertFalse(ack["ok"])
                self.assertIn("not signed in", ack["why"])
                self.assertNotIn("confirm", ack["why"])

                # Every button names its own door explicitly (ADR 0035) — no
                # provider means a refusal, proved on the wire once here.
                client.send({"type": "act", "id": "a_0", "name": "account.sign_in",
                             "params": {}})
                ack = client.recv("ack")
                self.assertFalse(ack["ok"])

                client.send({"type": "act", "id": "a_1", "name": "account.sign_in",
                             "params": {"provider": "github"}})
                ack = client.recv("ack")
                self.assertTrue(ack["ok"], ack)
                self.assertEqual(ack["data"], {"opened": True, "provider": "github"})

                client.send({"type": "act", "id": "a_3", "name": "account.sign_out",
                             "params": {}})
                ack = client.recv("ack")
                self.assertTrue(ack["ok"], ack)
                self.assertEqual(ack["data"], {"signed_out": True})

                # §2.9's pair, on the same door: signed out by the call above,
                # and mailing a code needs no session either way — "Continue
                # with email" is this same call with nobody signed in yet.
                client.send({"type": "act", "id": "a_4",
                             "name": "account.email_start",
                             "params": {"email": ADDED_EMAIL}})
                ack = client.recv("ack")
                self.assertTrue(ack["ok"], ack)
                self.assertEqual(ack["data"], {"sent": True, "email": ADDED_EMAIL})
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
