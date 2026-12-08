"""Secrets (storage spec §7): the vault stores references, the OS keychain
stores values, and nothing above the platform seam names a keychain
library.

Reference format: `ginu/<integration>/<key-name>`. That format is vori's
convention rather than any OS's, so validating it stays here; where the
value actually lives is the `Secrets` service's (design §1.2), and
`keyring` now sits under `vori/platform/<os>/secrets.py` with the rest of
the operating system. A missing or locked credential store raises
`KeychainUnavailable`; the integration surfaces as needs-credentials, it
never crashes and never falls back to plaintext files or env vars.

`KeychainUnavailable` is `platform.services`', re-exported here under the
name it has always had. One class and one name: every existing
`except secrets.KeychainUnavailable` keeps catching the same object it
always did, and an implementation three directories away raises the very
same thing.

`lint_content` is the write-side guard: anything token-shaped refuses the
vault write naming the finding, so a credential cannot land in Git even
by accident. It doubles as the redaction helper's detector. It has nothing
to do with the OS and does not move.
"""
from __future__ import annotations

import re

from ..capability import is_absent, reason_of
from ..platform import select as platform_select
from ..platform import services as platform_services
from ..platform.services import KeychainUnavailable  # noqa: F401 — re-export


class SecretRefused(ValueError):
    """A vault write contained something token-shaped."""


def _store():
    """The credential store, or `KeychainUnavailable` naming why there is
    none.

    A machine with no secret service is exactly the case this module has
    always reported as unavailable — a Linux box without gnome-keyring is
    not a broken build, it is a machine an integration must surface
    needs-credentials on. So an `Absent` service becomes the same
    exception a dead backend does, rather than a second failure shape
    every caller would have to learn.
    """
    store = platform_select.use(platform_services.SECRETS)
    if is_absent(store):
        raise KeychainUnavailable(
            reason_of(store) or "no credential store on this machine")
    return store


def _check_ref(ref: str) -> None:
    if not re.fullmatch(r"ginu/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", ref):
        raise ValueError(f"bad secret ref (want ginu/<integration>/<key>): {ref}")


def get(ref: str) -> str | None:
    _check_ref(ref)
    return _store().get(ref)


def set(ref: str, value: str) -> None:
    _check_ref(ref)
    _store().set(ref, value)


def delete(ref: str) -> None:
    _check_ref(ref)
    _store().delete(ref)


# ── the write-side lint (§7) ─────────────────────────────────────────────

_TOKEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("OpenAI/Anthropic-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}")),
    ("AWS secret access key", re.compile(
        r"(?:\bAKIA[0-9A-Z]{16}\b[^\r\n]{0,80}?"
        r"(?<![A-Za-z0-9/+=])[\"']?"
        r"[A-Za-z0-9/+=]{40}[\"']?(?![A-Za-z0-9/+=])|"
        r"\b(?i:aws_secret_access_key)[ \t]*[:=][ \t]*"
        r"(?:\"[A-Za-z0-9/+=]{40}\"|'[A-Za-z0-9/+=]{40}'|"
        r"[A-Za-z0-9/+=]{40}(?![A-Za-z0-9/+=])))")),
    ("AWS access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Bearer authorization header", re.compile(
        r"(?im)^[ \t]*Authorization[ \t]*:[ \t]*Bearer[ \t]+"
        r"[A-Za-z0-9._~+/=-]{16,}[ \t]*\r?$")),
    ("quoted secret assignment", re.compile(
        r"(?im)^[ \t]*(?:password|token|secret)[ \t]*[:=][ \t]*"
        r"(?:\"(?=[^\"\r\n]{12,}\"[ \t]*$)(?=[^\"\r\n]*[A-Za-z])"
        r"(?=[^\"\r\n]*[0-9])(?=[^\"\r\n]*[^A-Za-z0-9\s\"])[^\"\r\n]+\"|"
        r"'(?=[^'\r\n]{12,}'[ \t]*$)(?=[^'\r\n]*[A-Za-z])"
        r"(?=[^'\r\n]*[0-9])(?=[^'\r\n]*[^A-Za-z0-9\s'])[^'\r\n]+')"
        r"[ \t]*\r?$")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    # long unbroken base64/hex runs — the catch-all; 64+ avoids hashes we
    # write ourselves (sha256 hex is 64, so require 65+ for hex)
    ("long base64 run", re.compile(r"\b[A-Za-z0-9+/]{80,}={0,2}\b")),
    ("long hex run", re.compile(r"\b[0-9a-fA-F]{65,}\b")),
]


def lint_content(path: str, content: str) -> None:
    """Refuse token-shaped content before it can land in Git. Raises
    SecretRefused naming the path and the pattern; `secret_ref:` values
    (the sanctioned pointer form) are exempt by construction because a
    ref never matches these shapes."""
    for label, pat in _TOKEN_PATTERNS:
        m = pat.search(content)
        if m:
            raise SecretRefused(
                f"{path}: refusing to write what looks like a {label} "
                f"({m.group(0)[:12]}…). Store it in the keychain and put a "
                "secret_ref in the vault instead.")


def match_label(content: str) -> str:
    """The label of the first token pattern this content matches, or "".

    `lint_content` raises a sentence built for a developer, and that
    sentence quotes the first twelve characters of the finding. Anything
    that wants to *show a user* why a file was set aside needs the label
    without the sample, which is what this returns — the import screen's
    "blocked" reason (onboarding design §9.2) is the caller.
    """
    for label, pat in _TOKEN_PATTERNS:
        if pat.search(content):
            return label
    return ""


def redact(text: str) -> str:
    """Replace token-shaped spans for content headed to a surface."""
    for _, pat in _TOKEN_PATTERNS:
        text = pat.sub("[redacted]", text)
    return text
