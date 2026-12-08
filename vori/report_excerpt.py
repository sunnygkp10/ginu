"""Collect and scrub the only local logs eligible for a bug-report excerpt.

The path allow-list is structural: :func:`collect` accepts no path or root.
Tests that need a scratch store redirect the storage helpers, just as the
application's storage tests do.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import math
import re
import socket
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .config import CFG
from .storage import machine, paths, sessions
from .storage.secrets import redact

INCOGNITO_REASON = (
    "This session is incognito, so nothing was written down to attach."
)
EMPTY_REASON = "Nothing has been written in the last 30 minutes."
DIGEST_MISMATCH_REASON = (
    "The excerpt changed after preview; reopen the preview and confirm it again."
)

# The user's number: design may narrow this limit, but it may not widen it.
MAX_EXCERPT_BYTES = 200 * 1024
CAP_ACTIONS = ("Use the last 10 minutes instead", "Remove lines")

_WINDOW = timedelta(minutes=30)
_NARROW_WINDOW = timedelta(minutes=10)

_ENTROPY_RUN = re.compile(r"[^\s\"'{}\[\],:]{28,}")
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9.!#$%&'*+/=?^_`{|}~-])"
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+"
    r"(?![A-Za-z0-9-])"
)


@dataclass(frozen=True)
class ExcerptCollection:
    """Eligible JSONL lines, or the reason the excerpt control is disabled."""

    lines: tuple[str, ...] = ()
    reason: str = ""

    @property
    def disabled(self) -> bool:
        return bool(self.reason)


@dataclass
class ExcerptPreview:
    """The scrubbed, user-visible line buffer that will become the upload."""

    lines: list[str]
    reason: str = ""
    _session_id: str = field(default="", repr=False)
    _opened_at: datetime | None = field(default=None, repr=False)

    @property
    def disabled(self) -> bool:
        return bool(self.reason)

    def remove_line(self, line_number: int) -> str:
        """Remove and return one user-visible, one-based line."""
        if line_number < 1 or line_number > len(self.lines):
            raise IndexError("preview line number out of range")
        return self.lines.pop(line_number - 1)

    def use_last_10_minutes(self) -> ExcerptPreview:
        """Rebuild this excerpt from the final 10 minutes of the same window."""
        if not self._session_id or self._opened_at is None:
            raise ValueError("Only a collected preview can be narrowed.")
        return _build_preview(
            self._session_id,
            opened_at=self._opened_at,
            window=_NARROW_WINDOW,
        )

    def confirm(self) -> ExcerptConfirmation:
        """Serialize the final buffer once and bind that body to its digest."""
        if self.disabled:
            raise ValueError(self.reason)
        body = ("\n".join(self.lines) + ("\n" if self.lines else "")).encode(
            "utf-8"
        )
        excerpt_lines = len(self.lines)
        excerpt_bytes = len(body)
        if excerpt_bytes > MAX_EXCERPT_BYTES:
            raise ExcerptTooLarge(excerpt_lines, excerpt_bytes)
        return ExcerptConfirmation(
            body=body,
            digest=hashlib.sha256(body).hexdigest(),
            excerpt_lines=excerpt_lines,
            excerpt_bytes=excerpt_bytes,
        )


class ExcerptTooLarge(ValueError):
    """A final preview that cannot be confirmed without removing content."""

    def __init__(self, excerpt_lines: int, excerpt_bytes: int) -> None:
        self.excerpt_lines = excerpt_lines
        self.excerpt_bytes = excerpt_bytes
        self.actions = CAP_ACTIONS
        self.uploaded_body: None = None
        size_kb = math.ceil(excerpt_bytes / 1024)
        limit_kb = MAX_EXCERPT_BYTES // 1024
        super().__init__(
            f"This excerpt is {excerpt_lines:,} lines and {size_kb:,} KB. "
            f"The limit is {limit_kb:,} KB."
        )


@dataclass(frozen=True)
class ExcerptConfirmation:
    """The exact preview bytes and SHA-256 carried by the confirm act."""

    body: bytes
    digest: str
    excerpt_lines: int
    excerpt_bytes: int


@dataclass(frozen=True)
class ExcerptSendResult:
    """Observable result from the Phase 1 sender stub."""

    sent: bool
    reopen_preview: bool
    uploaded_body: bytes | None = None
    reason: str = ""
    excerpt_lines: int = 0
    excerpt_bytes: int = 0


def _replace_home(text: str) -> str:
    return text.replace(str(Path.home()), "~")


def _replace_standalone(text: str, value: str, placeholder: str) -> str:
    if not value:
        return text
    pattern = re.compile(
        rf"(?<![A-Za-z0-9_]){re.escape(value)}(?![A-Za-z0-9_])"
    )
    return pattern.sub(lambda _: placeholder, text)


def _replace_user(text: str) -> str:
    return _replace_standalone(text, getpass.getuser(), "<user>")


def _replace_host(text: str) -> str:
    hostname = socket.gethostname()
    forms = {hostname}
    if hostname and not hostname.endswith(".local"):
        forms.add(f"{hostname}.local")
    for form in sorted(forms, key=len, reverse=True):
        text = _replace_standalone(text, form, "<host>")
    return text


def _shared_extended_patterns_already_applied(text: str) -> str:
    """Mark pass 5: its patterns are included in pass 4's shared table."""
    return text


def _shannon_entropy(value: str) -> float:
    length = len(value)
    return -sum(
        (count / length) * math.log2(count / length)
        for count in Counter(value).values()
    )


def _replace_high_entropy_runs(text: str) -> str:
    def replacement(match: re.Match[str]) -> str:
        value = match.group(0)
        if _shannon_entropy(value) > 4.0:
            return "<redacted:entropy>"
        return value

    return _ENTROPY_RUN.sub(replacement, text)


def _replace_emails(text: str) -> str:
    return _EMAIL.sub("<email>", text)


# Design §6.3 fixes this order. Pass 5 is deliberately visible but does no
# second substitution: the three extended patterns now live in redact()'s
# shared table and were therefore applied by pass 4.
_SCRUB_PASSES: tuple[tuple[str, Callable[[str], str]], ...] = (
    ("home", _replace_home),
    ("user", _replace_user),
    ("host", _replace_host),
    ("shared token patterns", redact),
    (
        "shared extended patterns (already applied)",
        _shared_extended_patterns_already_applied,
    ),
    ("excerpt-only entropy", _replace_high_entropy_runs),
    ("email", _replace_emails),
)


def scrub(text: str) -> str:
    """Scrub excerpt text in the fixed order required by design §6.3."""
    for _, apply_pass in _SCRUB_PASSES:
        text = apply_pass(text)
    return text


def build_preview(
    session_id: str,
    *,
    opened_at: datetime | None = None,
) -> ExcerptPreview:
    """Collect, scrub, then expose the result as the editable line buffer."""
    end = opened_at or datetime.now(timezone.utc)
    return _build_preview(session_id, opened_at=end, window=_WINDOW)


def _build_preview(
    session_id: str,
    *,
    opened_at: datetime,
    window: timedelta,
) -> ExcerptPreview:
    """Run the shared collection and scrub chain for one time window."""
    collection = collect(session_id, opened_at=opened_at, window=window)
    if collection.disabled:
        return ExcerptPreview(
            lines=[],
            reason=collection.reason,
            _session_id=session_id,
            _opened_at=opened_at,
        )

    scrubbed = scrub("\n".join(collection.lines))
    return ExcerptPreview(
        lines=scrubbed.splitlines(),
        _session_id=session_id,
        _opened_at=opened_at,
    )


def send_confirmed_excerpt(
    confirmation: ExcerptConfirmation,
) -> ExcerptSendResult:
    """Verify and capture an upload without making the Phase 2 network call."""
    actual_digest = hashlib.sha256(confirmation.body).hexdigest()
    if actual_digest != confirmation.digest:
        return ExcerptSendResult(
            sent=False,
            reopen_preview=True,
            reason=DIGEST_MISMATCH_REASON,
        )
    return ExcerptSendResult(
        sent=True,
        reopen_preview=False,
        uploaded_body=confirmation.body,
        excerpt_lines=confirmation.excerpt_lines,
        excerpt_bytes=confirmation.excerpt_bytes,
    )


def _timestamp(row: object) -> datetime | None:
    if not isinstance(row, dict):
        return None
    value = row.get("at")
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def collect(
    session_id: str,
    *,
    opened_at: datetime | None = None,
    window: timedelta = _WINDOW,
) -> ExcerptCollection:
    """Collect this session's lines from the requested pre-report window.

    ``opened_at`` is a time boundary, not a filesystem override. The only
    paths this function can construct come from the session and machine log
    helpers below. The public default remains 30 minutes; the preview's
    narrowing action supplies 10 minutes through the same collector.
    """
    if CFG.INCOGNITO:
        return ExcerptCollection(reason=INCOGNITO_REASON)

    end = opened_at or datetime.now(timezone.utc)
    if end.tzinfo is None:
        raise ValueError("opened_at must be timezone-aware")
    end = end.astimezone(timezone.utc)
    if window <= timedelta(0):
        raise ValueError("window must be positive")
    start = end - window

    days = [start]
    if start.date() != end.date():
        days.append(end)

    eligible: list[tuple[datetime, int, str]] = []
    sequence = 0
    for when in days:
        for relative in (sessions.path_for(when), machine.path_for(when)):
            path = paths.logs() / relative
            try:
                with open(path, encoding="utf-8") as stream:
                    for raw in stream:
                        line = raw.rstrip("\n")
                        try:
                            row = json.loads(line)
                        except (json.JSONDecodeError, TypeError):
                            continue
                        at = _timestamp(row)
                        if (
                            at is not None
                            and start <= at <= end
                            and row.get("session") == session_id
                        ):
                            eligible.append((at, sequence, line))
                            sequence += 1
            except FileNotFoundError:
                continue

    if not eligible:
        return ExcerptCollection(reason=EMPTY_REASON)
    eligible.sort(key=lambda item: (item[0], item[1]))
    return ExcerptCollection(lines=tuple(item[2] for item in eligible))
