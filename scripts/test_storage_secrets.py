#!/usr/bin/env python3
"""storage/7 — secrets and the token lint.

Guards (storage spec §14 test 9 + §7):
  - a vault write containing a ghp_/sk-/AKIA/private-key/long-run shape
    is refused, naming the path and pattern; the vault stays clean
  - secret_ref pointer lines pass the lint
  - refs are validated (ginu/<integration>/<key> only)
  - an unavailable keychain backend raises KeychainUnavailable (no
    plaintext fallback path exists to test — that is the point)
  - redact() strips token shapes from surface-bound text

Run:  .venv/bin/python scripts/test_storage_secrets.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.storage import bootstrap, git, secrets
from vori.storage.writer import VaultWriter

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


SHAPES = {
    "github": "token: ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz012345",
    "openai": "key: sk-proj-AbCdEfGhIjKlMnOpQrStUv",
    "aws": "id: AKIAIOSFODNN7EXAMPLE",
    "aws-secret": 'aws_secret_access_key: "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"',
    "bearer": "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature",
    "quoted-secret": 'password: "C0rrect-Horse-Battery!"',
    "slack": "xoxb-123456789012-abcdefghijklmnop",
    "pem": "-----BEGIN RSA PRIVATE KEY-----",
    "hex": "h: " + "a1" * 40,
}


def check_context_bound_patterns() -> None:
    print("context-bound patterns")
    pattern_cases = {
        "AWS secret assignment": (
            "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "digest: 0123456789abcdef0123456789abcdef01234567",
        ),
        "AWS secret beside access id": (
            '{"AccessKeyId": "AKIAIOSFODNN7EXAMPLE", '
            '"SecretAccessKey": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"}',
            "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "AKIA is an AWS access-key prefix; this sentence has no credential pair.",
        ),
        "Bearer authorization header": (
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9."
            "eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature",
            "eyJhbGciOiJIUzI1NiJ9",
            "The API docs describe an Authorization: Bearer header.",
        ),
        "quoted secret assignment": (
            'password = "C0rrect-Horse-Battery!"',
            "C0rrect-Horse-Battery!",
            'token = "read-from-keychain"',
        ),
    }
    for label, (positive, secret_value, negative) in pattern_cases.items():
        positive_redacted = secrets.redact(positive)
        check(f"{label} redacted",
              "[redacted]" in positive_redacted and secret_value not in positive_redacted,
              positive_redacted)
        check(f"{label} lookalike preserved", secrets.redact(negative) == negative,
              secrets.redact(negative))
        try:
            secrets.lint_content("negative-example.md", negative)
            check(f"{label} lookalike passes lint", True)
        except secrets.SecretRefused as e:
            check(f"{label} lookalike passes lint", False, str(e))


async def run() -> None:
    check_context_bound_patterns()
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        w = VaultWriter(v, content_lint=secrets.lint_content)

        print("token lint refuses")
        for label, payload in SHAPES.items():
            try:
                await w.write([(f"extensions/integrations/{label}.yaml",
                                f"name: {label}\n{payload}\n")], actor="user")
                check(f"{label} refused", False)
            except secrets.SecretRefused as e:
                check(f"{label} refused naming path", label in str(e))
        check("vault clean", git.status_porcelain(v.path) == "")

        print("sanctioned forms pass")
        await w.write([("extensions/integrations/slack.yaml",
                        "name: slack\nsecret_ref: ginu/slack/bot-token\n")], actor="user")
        check("secret_ref passes", v.exists("extensions/integrations/slack.yaml"))
        # our own content hashes must not trip the hex catch-all
        secrets.lint_content("x", "content_hash: sha256:" + "ab" * 32)
        check("sha256 hex passes", True)

        print("refs")
        for bad in ["slack/bot", "ginu/slack", "ginu//x", "ginu/slack/a b"]:
            try:
                secrets.get(bad)
                check(f"bad ref refused: {bad}", False)
            except ValueError:
                check(f"bad ref refused: {bad}", True)
            except secrets.KeychainUnavailable:
                check(f"bad ref refused: {bad}", False, "ref check must precede backend")

        print("unavailable backend")
        try:
            import keyring
            from keyring.backend import KeyringBackend
            from keyring.errors import NoKeyringError
            class Dead(KeyringBackend):
                priority = 0
                def get_password(self, *a): raise NoKeyringError("no backend")
                def set_password(self, *a): raise NoKeyringError("no backend")
                def delete_password(self, *a): raise NoKeyringError("no backend")
            old = keyring.get_keyring()
            keyring.set_keyring(Dead())
            try:
                secrets.get("ginu/slack/bot-token")
                check("KeychainUnavailable raised", False)
            except secrets.KeychainUnavailable:
                check("KeychainUnavailable raised", True)
            finally:
                keyring.set_keyring(old)
        except ImportError:
            check("keyring importable", False)

        print("redact")
        red = secrets.redact("before ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz012345 after")
        check("redacts", "ghp_" not in red and "[redacted]" in red, red)

        os.environ.pop("VORI_HOME", None)


def main() -> int:
    asyncio.run(run())
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
