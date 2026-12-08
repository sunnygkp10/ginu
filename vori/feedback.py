"""The local half of the feedback sheet and its durable outbox.

The browser can ask this module to build and edit a scrubbed excerpt, but it
never receives a path or reconstructs the upload bytes itself.

A submitted report is persisted to a durable spool before anything touches
the network (see :func:`FeedbackActs.submit`), and a single background
drain thread — started on construction, so it picks up whatever a previous
process left behind — owns delivery from there: retry with backoff, remove
the on-disk record only on confirmed success. `queued` therefore means "on
disk," never "in flight." Statistics keeps the older single-slot,
no-retry `BackgroundSender` from `background_transport.py` unchanged: losing
one heartbeat sample is fine, losing a bug report a user was given a
reference number for is not.
"""
from __future__ import annotations

import base64
import json
import platform
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import __version__, ui
from .background_transport import TIMEOUT_S, post_json
from .config import CFG
from .report_excerpt import (
    ExcerptConfirmation,
    ExcerptPreview,
    ExcerptTooLarge,
    build_preview,
    send_confirmed_excerpt,
)
from .installation import mint_installation
from .state.disk import write_json_atomic
from .storage import logs as storage_logs, paths
from .storage.secrets import KeychainUnavailable, get as get_secret

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_REFERENCE_RE = re.compile(r"^P-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+$")
_MAX_EMAIL_LEN = 254
_TYPES = {"bug", "feature", "feedback"}
_FEEDBACK_URL = f"{CFG.API_BASE_URL}/api/feedback"
Transport = Callable[[str, dict[str, Any], float, dict[str, str] | None], object]

# A spooled bug report's excerpt is a copy of lines already sitting in this
# machine's own session log (report_excerpt.py's collector) — spooling it
# exposes nothing that wasn't already on disk. It still needs its own cap:
# an unreachable API host must not let reports accumulate here forever.
#
# A week covers a laptop closed over a long weekend; past that the report
# is stale enough (and the host down long enough) that holding on longer
# buys nothing.
OUTBOX_MAX_AGE_S = 7 * 24 * 60 * 60
# Far more than a real week's worth of reports even while venting, and
# cheap to keep as small per-record JSON files — but still a hard ceiling,
# so a permanently-unreachable host can't grow the spool without bound.
OUTBOX_MAX_RECORDS = 200

_BACKOFF_BASE_S = 1.0
_BACKOFF_MAX_S = 60.0
# The idle re-check cadence: bounds how long a retention cap crossed only by
# the passage of time (no new submit, no notify) can go unnoticed.
#
# Seconds, not milliseconds, and the reason is that nothing here is waiting on
# it. `submit` notifies the condition directly, so a new report is picked up
# immediately regardless of this value, and a delivery retry sleeps on its own
# backoff. The ONLY thing this bounds is noticing an age-based eviction with no
# other activity in the process — and OUTBOX_MAX_AGE_S is seven days, so five
# seconds late and 0.2 seconds late are the same answer. At 0.2 this thread
# woke and globbed the spool directory five times a second for the entire life
# of an idle session, which is real disk churn bought for nothing.
_POLL_INTERVAL_S = 5.0


def _default_backoff(attempt: int) -> float:
    return min(_BACKOFF_MAX_S, _BACKOFF_BASE_S * (2**attempt))


def _reference() -> str:
    groups = ["".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(2)]
    return f"P-{'-'.join(groups)}"


def _os_family() -> str:
    """The coarse value used by the feedback/statistics schemas."""
    name = platform.system().lower()
    return "macos" if name == "darwin" else name


def _preview_data(preview: ExcerptPreview) -> dict[str, Any]:
    return {
        "lines": list(preview.lines),
        "disabled": preview.disabled,
        "reason": preview.reason,
        "confirmed": False,
    }


def _credentials() -> tuple[dict[str, str], dict[str, str]]:
    """Return mutually exclusive HTTP headers and body authentication."""
    try:
        session = get_secret("ginu/account/session")
    except KeychainUnavailable:
        session = None
    if session:
        return {"Authorization": f"Bearer {session}"}, {}

    install_path = paths.home() / "install.json"
    if not install_path.exists():
        mint_installation()
    try:
        record = json.loads(install_path.read_text(encoding="utf-8"))
        report_key = record["report_key"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Could not load the anonymous feedback key.") from exc
    if not isinstance(report_key, str):
        raise RuntimeError("Could not load the anonymous feedback key.")
    return {}, {"report_key": report_key}


def _signed_in() -> bool:
    """Whether an account session is held. A signed-in report is reached
    through the account, so an address typed by somebody who then signed in
    is never sent alongside it. Fails closed: if the keychain cannot be read,
    treat as signed out (the server drops the address for a session anyway)."""
    try:
        return bool(get_secret("ginu/account/session"))
    except KeychainUnavailable:
        return False


def _to_spool_json(record: dict[str, Any]) -> dict[str, Any]:
    """A JSON-safe copy of a submitted record.

    ``record["excerpt"]["body"]`` is bytes (`ExcerptConfirmation.body`, via
    `send_confirmed_excerpt`) and `json.dumps` cannot serialize it, so it is
    base64-encoded for the spool file and decoded again on the way back by
    :func:`_from_spool_json`.
    """
    spoolable = dict(record)
    excerpt = spoolable.get("excerpt")
    if excerpt is not None:
        spoolable["excerpt"] = {
            **excerpt,
            "body": base64.b64encode(excerpt["body"]).decode("ascii"),
        }
    return spoolable


def _from_spool_json(spoolable: dict[str, Any]) -> dict[str, Any]:
    record = dict(spoolable)
    excerpt = record.get("excerpt")
    if excerpt is not None:
        record["excerpt"] = {
            **excerpt,
            "body": base64.b64decode(excerpt["body"]),
        }
    return record


def _drop_log_path(when: datetime | None = None) -> str:
    """`feedback/<UTC day>.jsonl` — the rel path `logs.append` takes, same
    day-partitioned scheme as `storage/machine.py`."""
    when = when or datetime.now(timezone.utc)
    return f"feedback/{when.astimezone(timezone.utc):%Y-%m-%d}.jsonl"


def _log_drop(report_id: str, reason: str) -> None:
    """A durable row so a spool eviction is never silent (outbox retention).

    Never raises: the eviction already happened, and a ledger that cannot
    be written is not a reason to also fail the eviction (same rule as
    `storage/machine.py`'s `record`).
    """
    row = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "report_id": report_id,
        "reason": reason,
    }
    try:
        storage_logs.append(_drop_log_path(), row)
    except Exception:  # noqa: BLE001 - the drop already happened
        pass


def _log_delivery_failure(report_id: str, attempt: int, exc: Exception) -> None:
    """One QUIET line per failed attempt, so a stuck outbox shows up in
    session.log instead of only in a retry loop nobody is watching (a bug
    report that never reached the backend, on a Windows box, was
    diagnosed with nothing but an empty outbox and a missing row to go on).

    Deliberately just the exception's class and message — never `record`
    itself, which carries the report's title/text/excerpt and, via
    `_credentials`, is the only place a session or report-key value lives.
    A bare `RuntimeError` here already spells out "no credentials" on its
    own; nothing more needs to be logged to see that.
    """
    try:
        ui.event(
            ui.KIND_NOTICE,
            f"   feedback {report_id}: delivery attempt {attempt + 1} failed — "
            f"{exc.__class__.__name__}: {exc}",
            ui.QUIET,
        )
    except Exception:  # noqa: BLE001 - a log line is not a reason to fail louder
        pass


def _note(text: str) -> None:
    """One QUIET session.log line. Never raises, and callers pass only
    reasons and ids — never a report's title, text, excerpt or credential."""
    try:
        ui.event(ui.KIND_NOTICE, f"   feedback {text}", ui.QUIET)
    except Exception:  # noqa: BLE001 - a log line is not a reason to fail louder
        pass


@dataclass
class FeedbackActs:
    """Session-scoped drafts and a durable, drain-owned delivery outbox."""

    session_id: str
    preview: ExcerptPreview | None = None
    confirmation: ExcerptConfirmation | None = None
    transport: Transport = field(default=post_json, repr=False)
    #: Injectable for tests; production uses capped exponential backoff.
    retry_backoff_s: Callable[[int], float] = field(default=_default_backoff, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _condition: threading.Condition = field(init=False, repr=False)
    _outbox_dir: Path = field(init=False, repr=False)
    _drain_thread: threading.Thread = field(init=False, repr=False)
    _stopping: bool = field(default=False, init=False, repr=False)
    #: report_id -> 'sent' | 'dropped', for the sheet's `feedback_status` poll.
    #: In-memory on purpose: it answers "did the thing I just submitted land",
    #: and a record still on disk is always 'queued' regardless.
    _outcomes: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self._condition = threading.Condition()
        self._outbox_dir = paths.feedback_outbox_dir()
        self._outbox_dir.mkdir(parents=True, exist_ok=True)
        self._drain_thread = threading.Thread(
            target=self._drain, name="feedback-outbox-drain", daemon=True
        )
        self._drain_thread.start()

    def excerpt(self, params: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        result = self._excerpt(params)
        if not result[0]:
            _note(f"excerpt {str(params.get('action', ''))!r} refused: {result[1]}")
        return result

    def _excerpt(self, params: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        action = str(params.get("action", ""))
        with self._lock:
            try:
                if action == "build":
                    self.preview = build_preview(self.session_id)
                elif action == "remove":
                    if self.preview is None:
                        return False, "Open the log preview first.", {}
                    self.preview.remove_line(int(params.get("line", 0)))
                elif action == "narrow":
                    if self.preview is None:
                        return False, "Open the log preview first.", {}
                    self.preview = self.preview.use_last_10_minutes()
                elif action == "confirm":
                    if self.preview is None:
                        return False, "Open the log preview first.", {}
                    self.confirmation = self.preview.confirm()
                    checked = send_confirmed_excerpt(self.confirmation)
                    if not checked.sent:
                        self.confirmation = None
                        return False, checked.reason, {
                            **_preview_data(self.preview),
                            "reopen_preview": checked.reopen_preview,
                        }
                    return True, "confirmed", {
                        **_preview_data(self.preview),
                        "confirmed": True,
                        "excerpt_lines": checked.excerpt_lines,
                        "excerpt_bytes": checked.excerpt_bytes,
                    }
                else:
                    return False, "Unknown excerpt action.", {}
            except ExcerptTooLarge as exc:
                self.confirmation = None
                return False, str(exc), {
                    **(_preview_data(self.preview) if self.preview else {}),
                    "too_large": True,
                    "excerpt_lines": exc.excerpt_lines,
                    "excerpt_bytes": exc.excerpt_bytes,
                    "actions": list(exc.actions),
                }
            except (IndexError, TypeError, ValueError) as exc:
                return False, str(exc), {}

            self.confirmation = None
            assert self.preview is not None
            return True, "preview", _preview_data(self.preview)

    def submit(self, params: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        try:
            result = self._submit(params)
        except Exception as exc:  # noqa: BLE001 - logged, then the act ack reports it
            _note(f"submit failed — {exc.__class__.__name__}: {exc}")
            raise
        if not result[0]:
            _note(f"submit refused: {result[1]}")
        return result

    def _submit(self, params: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        kind = str(params.get("kind", ""))
        title = str(params.get("title", "")).strip()
        text = str(params.get("text", "")).strip()
        include_log = bool(params.get("include_log"))
        if kind not in _TYPES:
            return False, "Choose a feedback type.", {}
        if not title or not text:
            return False, "Add a title and some detail.", {}
        if kind != "bug" and include_log:
            return False, "Only bug reports can include a log excerpt.", {}
        # Optional, signed-out only, never required. Used server-side only to
        # mail the registered/fixed notices about this one report.
        contact_email = str(params.get("contact_email") or "").strip().lower()
        if contact_email and (len(contact_email) > _MAX_EMAIL_LEN or not _EMAIL_RE.match(contact_email)):
            return False, "That email address does not look right. Fix it or clear it.", {}
        if contact_email and _signed_in():
            contact_email = ""

        with self._lock:
            excerpt = None
            if include_log:
                if self.confirmation is None:
                    return False, "Confirm the log excerpt before submitting.", {}
                checked = send_confirmed_excerpt(self.confirmation)
                if not checked.sent:
                    self.confirmation = None
                    return False, checked.reason, {"reopen_preview": checked.reopen_preview}
                excerpt = {
                    "body": checked.uploaded_body,
                    "lines": checked.excerpt_lines,
                    "bytes": checked.excerpt_bytes,
                    "digest": self.confirmation.digest,
                }

            report_id = _reference()
            record: dict[str, Any] = {
                "v": 1,
                "report_id": report_id,
                "type": kind,
                "title": title,
                "text": text,
            }
            if contact_email:
                record["contact_email"] = contact_email
            if kind == "bug":
                record.update(
                    app_version=__version__,
                    os=_os_family(),
                )

            if excerpt is not None:
                record["excerpt"] = excerpt

            # Durable before network: this is the only line standing between
            # a crash and a report the user was already given a reference
            # number for. Everything past this point is the drain thread's
            # job, not this call's.
            self._spool_put(record)
            self.preview = None
            self.confirmation = None

        _note(f"{report_id}: queued ({kind})")
        with self._condition:
            self._condition.notify()
        return True, "queued", {
            "reference": report_id,
            "status": "queued",
        }

    def status(self, params: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        """Where a submitted report stands: 'queued' while its record is on
        disk (so a retrying item stays visibly queued), 'sent' once the drain
        removed it after a confirmed delivery, 'dropped' if retention evicted
        it, 'unknown' for a reference this process never saw."""
        report_id = str(params.get("reference", ""))
        if not _REFERENCE_RE.match(report_id):
            return False, "Unknown reference.", {}
        if self._spool_path(report_id).exists():
            state = "queued"
        else:
            state = self._outcomes.get(report_id, "unknown")
        return True, state, {"reference": report_id, "status": state}

    # ── the durable spool ────────────────────────────────────────────

    def _spool_path(self, report_id: str) -> Path:
        return self._outbox_dir / f"{report_id}.json"

    def _spool_put(self, record: dict[str, Any]) -> None:
        envelope = {
            "v": 1,
            "spooled_at_ms": time.time_ns() // 1_000_000,
            "record": _to_spool_json(record),
        }
        write_json_atomic(str(self._spool_path(record["report_id"])), envelope)

    def _spool_read(self, path: Path) -> dict[str, Any]:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        return _from_spool_json(envelope["record"])

    def _spool_remove(self, report_id: str) -> None:
        self._spool_path(report_id).unlink(missing_ok=True)

    def _spool_paths(self) -> list[Path]:
        """Oldest first — same ordering rule as `storage/logs.py`'s janitor,
        so the drain and the count-based retention cap agree on which
        record is "oldest" without a second timestamp source."""
        return sorted(self._outbox_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)

    def _drop(self, path: Path, reason: str) -> None:
        report_id = path.stem
        self._outcomes[report_id] = "dropped"
        path.unlink(missing_ok=True)
        _log_drop(report_id, reason)

    def _apply_retention(self) -> None:
        now = time.time()
        survivors = []
        for path in self._spool_paths():
            if now - path.stat().st_mtime > OUTBOX_MAX_AGE_S:
                self._drop(path, "age")
            else:
                survivors.append(path)
        if len(survivors) > OUTBOX_MAX_RECORDS:
            excess = len(survivors) - OUTBOX_MAX_RECORDS
            for path in survivors[:excess]:
                self._drop(path, "count")

    # ── the drain ────────────────────────────────────────────────────

    def _drain(self) -> None:
        """The one daemon thread that owns feedback delivery.

        Started on construction, so a record a previous process left on
        disk is picked up on next launch. Walks the spool oldest-first,
        retrying the head of the spool with backoff until it is confirmed
        delivered (or evicted by retention) before moving to the next —
        simple, and it means one stuck record can never race a healthy one
        past it out of order.
        """
        attempts: dict[str, int] = {}
        while True:
            with self._condition:
                if self._stopping:
                    return
            try:
                self._apply_retention()
                spooled = self._spool_paths()
            except OSError as exc:
                # An unreadable outbox must not silently end delivery for
                # the rest of the session; say so and look again later.
                _note(f"outbox unreadable — {exc.__class__.__name__}: {exc}")
                with self._condition:
                    if self._stopping:
                        return
                    self._condition.wait(timeout=_POLL_INTERVAL_S)
                continue
            if not spooled:
                with self._condition:
                    if self._stopping:
                        return
                    # A submit may have spooled and notified between the
                    # listing above and taking the lock; with nobody waiting
                    # that notify is lost and delivery sat out a full poll.
                    # Look again under the lock, which submit's notify needs.
                    try:
                        if self._spool_paths():
                            continue
                    except OSError:
                        pass
                    self._condition.wait(timeout=_POLL_INTERVAL_S)
                continue
            path = spooled[0]
            report_id = path.stem
            try:
                record = self._spool_read(path)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                _note(f"{report_id}: dropped, spool file unreadable — {exc.__class__.__name__}")
                self._drop(path, "corrupt")
                attempts.pop(report_id, None)
                continue
            try:
                self._deliver(record)
            except Exception as exc:  # noqa: BLE001 - delivery failures stay local; retried
                attempt = attempts.get(report_id, 0)
                attempts[report_id] = attempt + 1
                _log_delivery_failure(report_id, attempt, exc)
                delay = self.retry_backoff_s(attempt)
                with self._condition:
                    if self._stopping:
                        return
                    self._condition.wait(timeout=delay)
                continue
            attempts.pop(report_id, None)
            # Outcome first, then the file: a status poll between the two
            # sees 'queued' (file present) or 'sent', never a gap.
            self._outcomes[report_id] = "sent"
            self._spool_remove(report_id)
            _note(f"{report_id}: delivered ({record.get('type', '?')})")

    def _deliver(self, record: dict[str, Any]) -> None:
        """Run only on this instance's drain thread."""
        headers, auth_body = _credentials()
        report = {
            key: value
            for key, value in record.items()
            if key != "excerpt"
        }
        self.transport(
            _FEEDBACK_URL,
            {**report, **auth_body},
            TIMEOUT_S,
            headers,
        )
        excerpt = record.get("excerpt")
        if excerpt is None:
            return
        confirmed_bytes = excerpt["body"]
        confirmed_text = confirmed_bytes.decode("utf-8")
        if confirmed_text.encode("utf-8") != confirmed_bytes:
            raise ValueError("confirmed excerpt bytes changed during encoding")
        self.transport(
            f"{_FEEDBACK_URL}/{record['report_id']}/excerpt",
            {
                **auth_body,
                "digest": excerpt["digest"],
                "excerpt": confirmed_text,
                "lines": excerpt["lines"],
                "bytes": excerpt["bytes"],
            },
            TIMEOUT_S,
            headers,
        )

    def stop_for_tests(self, timeout: float = 1.0) -> None:
        with self._condition:
            self._stopping = True
            self._condition.notify_all()
        self._drain_thread.join(timeout)

    def register(self, server: Any) -> None:
        server.register_act("feedback_excerpt", self.excerpt)
        server.register_act("feedback_submit", self.submit)
        server.register_act("feedback_status", self.status)
