#!/usr/bin/env python3
"""The enrolment client (`vori/remote/enrol.py`, design.md §11) and the
signed-out refusal it replaces (backend-identity-and-feedback tasks.md
`^4c7b96a3f791`).

The proof this file exists to give, in the row's own words: a signed-in
install with no `secrets/remote` file ends up with one after the first
`/remote`, with no manual copy — and a signed-out install gets the sign-in
sentence, never `vori/config.py`'s `ADR 0006` file-path error and never a
traceback. Both the module in isolation and `RemoteController.open()` driving
it end to end (the "fake relay" the row asks for, since server-platform's
real `POST /api/enrol/redeem` doesn't exist yet) are exercised here, against
a fake keychain and a fake transport rather than a real macOS keychain or a
real socket to vori.dev — a test that read the real keychain would leak a
real session token into a network call the moment it ran on a signed-in Mac.

Run:  uv run scripts/test_remote_enrol.py
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.remote import enrol  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402
from vori.storage.secrets import KeychainUnavailable  # noqa: E402

GREEN, RED, DIM, BOLD, OFF = (
    "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m")

TOKEN = "the-account-session-token"
ASSERTION = {"v": 1, "iss": "vori.dev", "aud": "remote.vori.dev",
             "account_id": "a_1", "jti": "j" * 16, "iat": 0, "exp": 120}
CREDENTIAL = "minted-host-credential"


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


class FakeKeychain:
    """`vori.storage.secrets`, with a dict where macOS keeps a keychain —
    the same shape `scripts/test_account.py`'s fixture uses."""

    def __init__(self, values: dict | None = None):
        self.values = dict(values or {})

    def get(self, ref: str):
        return self.values.get(ref)

    def set(self, ref: str, value: str) -> None:
        self.values[ref] = value

    def delete(self, ref: str) -> None:
        self.values.pop(ref, None)


class NoKeychain:
    """A Mac with no keychain backend at all."""

    def get(self, ref: str):
        raise KeychainUnavailable("no keychain backend")


class FakeRelay:
    """The two-call contract the enrolment client speaks (design.md §11):
    `POST /api/enrol/approve` at vori.dev, bearer-authenticated, answers an
    assertion; `POST /api/enrol/redeem` at the relay, unauthenticated,
    trades that assertion for a credential once. Records every call so a
    test can assert what was — or was never — attempted.
    """

    def __init__(self, *, approve=(200, {"assertion": ASSERTION}),
                 redeem=(200, {"credential": CREDENTIAL})):
        self.approve_result = approve
        self.redeem_result = redeem
        self.calls: list[tuple] = []

    def __call__(self, url, payload, headers, timeout_s):
        self.calls.append((url, payload, headers))
        if url == enrol.APPROVE_URL:
            return self.approve_result
        if url.endswith(enrol.REDEEM_PATH):
            return self.redeem_result
        raise AssertionError(f"the transport was asked for {url}")

    def urls(self) -> list[str]:
        return [call[0] for call in self.calls]


def _secret_path(td: str) -> str:
    return os.path.join(td, "remote-secret")


def test_signed_in_writes_the_file(fails: list) -> None:
    print(f"\n{BOLD}signed in, no file: enrol() mints and writes the "
          f"credential{OFF}\n")

    with tempfile.TemporaryDirectory() as td:
        secret_path = _secret_path(td)
        relay = FakeRelay()
        with mock.patch.object(enrol, "keychain",
                               FakeKeychain({enrol.SESSION_KEY: TOKEN})):
            check(fails, not os.path.exists(secret_path),
                  "nothing on disk before enrol() runs",
                  "the secret file already existed before the test began")

            credential = enrol.enrol(remote_base_url="https://relay.example",
                                     secret_path=secret_path, transport=relay)

            check(fails, credential == CREDENTIAL,
                  "enrol() returns the relay's credential",
                  f"enrol() returned {credential!r}")
            check(fails, os.path.exists(secret_path),
                  "the secret file exists after enrol()",
                  "no file was written")
            check(fails, Path(secret_path).read_text().strip() == CREDENTIAL,
                  "the file holds exactly the credential the relay minted",
                  f"the file held {Path(secret_path).read_text()!r}")
            mode = stat.S_IMODE(os.stat(secret_path).st_mode)
            check(fails, mode == 0o600,
                  "the file is written 0600",
                  f"the file was written {oct(mode)}")
            check(fails, relay.urls() == [enrol.APPROVE_URL,
                                          "https://relay.example" + enrol.REDEEM_PATH],
                  "approve is called before redeem, each exactly once",
                  f"the relay saw {relay.urls()!r}")
            sent_assertion = relay.calls[1][1].get("assertion")
            check(fails, sent_assertion == ASSERTION,
                  "the assertion approve returned is forwarded to redeem "
                  "verbatim",
                  f"redeem was sent {sent_assertion!r}")
            check(fails, relay.calls[0][2].get("Authorization") == f"Bearer {TOKEN}",
                  "approve carries the account session as a bearer",
                  f"approve's headers were {relay.calls[0][2]!r}")
            check(fails, "Authorization" not in relay.calls[1][2],
                  "redeem carries no bearer — the relay verifies the "
                  "signature, not a session",
                  f"redeem's headers were {relay.calls[1][2]!r}")


def test_signed_out_refuses_with_the_plain_sentence(fails: list) -> None:
    print(f"\n{BOLD}no account session: the sign-in sentence, no traceback, "
          f"nothing written{OFF}\n")

    for label, keychain in (("empty keychain", FakeKeychain()),
                            ("no keychain backend", NoKeychain())):
        with tempfile.TemporaryDirectory() as td:
            secret_path = _secret_path(td)
            relay = FakeRelay()
            with mock.patch.object(enrol, "keychain", keychain):
                raised = None
                try:
                    enrol.enrol(remote_base_url="https://relay.example",
                               secret_path=secret_path, transport=relay)
                except enrol.EnrolError as error:
                    raised = error
                check(fails, isinstance(raised, enrol.EnrolError),
                      f"{label}: enrol() raises EnrolError, never an "
                      f"uncaught exception",
                      f"{label}: enrol() raised {raised!r}")
                check(fails, str(raised) == enrol.SIGN_IN_MESSAGE,
                      f"{label}: the message is the plain sign-in sentence, "
                      f"verbatim",
                      f"{label}: got {raised!r}")
                check(fails, relay.calls == [],
                      f"{label}: neither approve nor redeem was ever called",
                      f"{label}: the relay saw {relay.urls()!r}")
                check(fails, not os.path.exists(secret_path),
                      f"{label}: nothing was written to disk",
                      f"{label}: a secret file appeared anyway")


def test_relay_refusal_is_plain_and_writes_nothing(fails: list) -> None:
    print(f"\n{BOLD}the relay (or vori.dev) refuses: a plain stated error, "
          f"no file{OFF}\n")

    def redeem_unreachable(url, payload, headers, timeout_s):
        if url == enrol.APPROVE_URL:
            return 200, {"assertion": ASSERTION}
        raise enrol.Unreachable("connection refused")

    cases = [
        ("approve refused", FakeRelay(approve=(401, {"error": "session_expired"}))),
        ("redeem refused (relay declines the assertion)",
         FakeRelay(redeem=(403, {"error": "jti_reused"}))),
        ("redeem unreachable", redeem_unreachable),
    ]
    for label, relay in cases:
        with tempfile.TemporaryDirectory() as td:
            secret_path = _secret_path(td)
            with mock.patch.object(enrol, "keychain",
                                   FakeKeychain({enrol.SESSION_KEY: TOKEN})):
                raised = None
                try:
                    enrol.enrol(remote_base_url="https://relay.example",
                               secret_path=secret_path, transport=relay)
                except enrol.EnrolError as error:
                    raised = error
                check(fails, isinstance(raised, enrol.EnrolError),
                      f"{label}: refuses as EnrolError, never a raw "
                      f"exception or a traceback",
                      f"{label}: raised {raised!r}")
                check(fails, raised is not None
                      and "Traceback" not in str(raised)
                      and str(raised) != enrol.SIGN_IN_MESSAGE,
                      f"{label}: the message is its own plain sentence, "
                      f"not the sign-in refusal",
                      f"{label}: got {raised!r}")
                check(fails, not os.path.exists(secret_path),
                      f"{label}: nothing was written to disk",
                      f"{label}: a secret file appeared anyway")


def test_malformed_answers_refuse_too(fails: list) -> None:
    print(f"\n{BOLD}a 200 that doesn't carry what it promises still refuses, "
          f"still writes nothing{OFF}\n")

    cases = [
        ("approve: 200 with no assertion", FakeRelay(approve=(200, {}))),
        ("redeem: 200 with no credential", FakeRelay(redeem=(200, {}))),
        ("redeem: 200 with a non-string credential",
         FakeRelay(redeem=(200, {"credential": 12345}))),
    ]
    for label, relay in cases:
        with tempfile.TemporaryDirectory() as td:
            secret_path = _secret_path(td)
            with mock.patch.object(enrol, "keychain",
                                   FakeKeychain({enrol.SESSION_KEY: TOKEN})):
                raised = None
                try:
                    enrol.enrol(remote_base_url="https://relay.example",
                               secret_path=secret_path, transport=relay)
                except enrol.EnrolError as error:
                    raised = error
                check(fails, isinstance(raised, enrol.EnrolError),
                      f"{label}: refuses as EnrolError",
                      f"{label}: raised {raised!r}")
                check(fails, not os.path.exists(secret_path),
                      f"{label}: nothing was written to disk",
                      f"{label}: a secret file appeared anyway")


def test_controller_open_writes_the_file_against_a_fake_relay(fails: list) -> None:
    """The row's own proof, end to end: `RemoteController.open()` — not
    `enrol.enrol()` called directly — is what a signed-in install with no
    secret file actually drives on the first `/remote`."""
    print(f"\n{BOLD}RemoteController.open(): a signed-in install with no "
          f"file gets one after the first /remote{OFF}\n")

    with tempfile.TemporaryDirectory() as td:
        secret_path = _secret_path(td)
        relay = FakeRelay()

        def transport_for_base(base_url):
            def send(url, payload, headers, timeout_s):
                if url == enrol.APPROVE_URL:
                    return relay.approve_result
                if url == base_url.rstrip("/") + enrol.REDEEM_PATH:
                    return relay.redeem_result
                raise AssertionError(f"the transport was asked for {url}")
            return send

        with mock.patch.object(enrol, "keychain",
                               FakeKeychain({enrol.SESSION_KEY: TOKEN})), \
             mock.patch.object(enrol, "http_transport",
                               transport_for_base("https://relay.example")):
            controller = RemoteController(base_url="https://relay.example",
                                          secret_path=secret_path)
            check(fails, controller._client is None,
                  "construction never touched the network — the client is "
                  "still unset before open()",
                  "construction already built a client with no secret file "
                  "on disk")
            check(fails, not os.path.exists(secret_path),
                  "nothing on disk before the first /remote",
                  "the secret file already existed before open() ran")

            # The real relay is unreachable at this address; only the
            # enrolment leg (patched above) needs to succeed for this
            # assertion — the session-open leg failing afterwards is a
            # separate, unrelated refusal this test doesn't need to avoid.
            controller.open(1800)

            check(fails, os.path.exists(secret_path),
                  "the secret file exists after the first open()",
                  "open() never wrote a secret file")
            check(fails, Path(secret_path).read_text().strip() == CREDENTIAL,
                  "the file holds the credential the fake relay minted",
                  f"the file held {Path(secret_path).read_text()!r}")
            mode = stat.S_IMODE(os.stat(secret_path).st_mode)
            check(fails, mode == 0o600,
                  "the file is written 0600",
                  f"the file was written {oct(mode)}")
            controller.stop()


def main() -> int:
    fails: list[str] = []
    test_signed_in_writes_the_file(fails)
    test_signed_out_refuses_with_the_plain_sentence(fails)
    test_relay_refusal_is_plain_and_writes_nothing(fails)
    test_malformed_answers_refuse_too(fails)
    test_controller_open_writes_the_file_against_a_fake_relay(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print(f"  {RED}{len(fails)} failed{OFF}")
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {GREEN}all good{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
