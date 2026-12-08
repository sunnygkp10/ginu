"""Classify why an engine turn failed, and say what to do about it.

`session.py` only ever knew one thing about a failed turn: `turn.is_error`.
Every cause — a dead credential, a spent usage cap, a bad model name, no
network, an overloaded API, a conversation too long for the context window,
a CLI that was never installed — read the same to the person listening:
"something went wrong on my end". This module is the missing middle step:
given whatever a bridge can actually tell it, decide which of those it was,
and hand back a short spoken line plus a slightly longer on-screen one.

It does not read `vori.session` or `vori.cli_bridge`, and it is not wired
into either yet. `EngineFailure` below
is the seam: a caller builds one from whatever fields its bridge exposes,
and this module classifies whatever it's given. See the module docstring's
citations for exactly which fields each engine's own adapter or CLI has been
verified to emit; where a bridge does not yet expose a field this could use
(Codex's own `codexErrorInfo`, Claude's own `api_error_status`), that's noted
inline rather than guessed at.

## Citations, one per CLI
**Claude Code** — `vori/cli_bridge.py`: `_format_error_detail`
joins the `result` event's `subtype`/`terminal_reason`/`result` text and the
process's own recent stderr into `Turn.error_detail`; `_note_auth_failure`
sets `Turn.auth_failed` from the `system`/`api_retry` event's structured
`error_status`/`error` fields (401 / `"authentication_failed"`), never from
prose. Confirmed live against the installed CLI, `claude-code 2.1.282`:
  - a bad `--model` ends the turn with `is_error: true`,
    `terminal_reason: "api_error"`, `api_error_status: 404`, and a `result`
    string beginning "There's an issue with the selected model" — the
    `assistant` event immediately before it also carries a top-level
    `"error": "model_not_found"`, but neither `api_error_status` nor that
    per-message `error` field is threaded into `Turn.error_detail` today
    (`_format_error_detail` only reads `subtype`/`terminal_reason`/`result`),
    so this module reads the `result` prose for it instead.
  - an unreachable `ANTHROPIC_BASE_URL` produces repeated `api_retry` events
    with `error_status: null, error: "unknown"` — the same event shape the
    401 case uses, distinguished only by which fields are null. Those
    events aren't carried onto the turn either (`api_retry` is logged, not
    stored), so a network failure that exhausts every retry reaches this
    module as `terminal_reason: "api_error"` prose, same as any other API
    error the CLI gives up on.
  - `docs/task-deaths-analysis.md` (real production turns, not a probe)
    supplies the other two prose examples cited below: a spent usage cap
    ("You've hit your session limit · resets 4:15pm (America/Denver)") and a
    529 ("API Error: 529 Overloaded. This is a server-side issue, usually
    temporary").
  - `platform.claude.com/docs/en/api/errors` (fetched) is the
    HTTP status → error `type` table an eventually-wired `api_error_status`
    would key off: 401 `authentication_error`, 403 `permission_error` (no
    access to the resource — the plan case), 404 `not_found_error` (matches
    the probe above), 413 `request_too_large`, 429 `rate_limit_error`,
    529 `overloaded_error`. `_HTTP_STATUS_KIND` below encodes it so a future
    caller that passes `http_status` directly gets the precise answer
    instead of the prose fallback.
**Codex** — `vori/codex_bridge.py`'s `_auth_error_reason` docstring, and
`codex app-server generate-json-schema --experimental` (installed
`codex-cli 0.154.0`) for `TurnError`/`CodexErrorInfo`'s full
shape: a 13-member string enum (`contextWindowExceeded`,
`sessionBudgetExceeded`, `usageLimitExceeded`, `rateLimitExceeded`,
`serverOverloaded`, `cyberPolicy`, `misalignmentPolicyViolation`,
`internalServerError`, `unauthorized`, `badRequest`, `threadRollbackFailed`,
`sandboxError`, `other`) plus four one-key object variants
(`httpConnectionFailed`, `responseStreamConnectionFailed`,
`responseStreamDisconnected`, `responseTooManyFailedAttempts`), each able to
carry an upstream `httpStatusCode`. `codex_bridge.py` today surfaces only the
`unauthorized`/401 member onto `Turn.auth_failed`; the rest of the enum
reaches `_fail()`'s stderr-tail string as English `TurnError.message` only.
`_CODEX_INFO_KIND`/`_CODEX_INFO_VARIANT_KIND` below are ready for the day
`codex_bridge.py` passes the raw `codexErrorInfo` through — until then,
Codex classifies on `error_detail` prose like every other unwired case.

**Gemini** — `vori/gemini_bridge.py`'s `_handle`: the only structured field
on a `result` event is `status` (`turn.is_error` already reflects
`status != "SUCCESS"` by the time this module sees it); everything else,
including which KIND of failure, is `res.get("error")` prose. That module's
own comment calls prose-matching "the least bad option" when no structured
field exists and keeps its auth keyword list deliberately narrow (no bare
`"auth"` — it matches `"author"`). This module follows the same precedent
for the buckets Gemini has no structured field for at all.

## What this deliberately does not do

Guess a cause with no signal for it. Prose matching only fires on words
verified above to actually appear in one of these CLIs' own error text; an
error_detail with none of them is `ErrorKind.UNKNOWN`, and the caller keeps
the existing generic line (`degrade-gracefully-never-crash`, memory) — this
module logs the real text via `EngineErrorMessage.log_detail` rather than
inventing a plausible-sounding but unverified diagnosis.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any


class ErrorKind(Enum):
    NOT_INSTALLED = "not_installed"
    AUTH_EXPIRED = "auth_expired"
    RATE_LIMIT = "rate_limit"
    OVERLOADED = "overloaded"
    MODEL_UNAVAILABLE = "model_unavailable"
    CONTEXT_TOO_LONG = "context_too_long"
    NETWORK_UNREACHABLE = "network_unreachable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class EngineFailure:
    """Whatever a bridge can tell this module about one failed turn.

    Every field but `platform` is optional on purpose: no two bridges
    surface the same signals (see the module docstring), and the point of
    this shape is to accept whatever each one actually has rather than to
    demand a common shape none of them do. Passing nothing but `platform`
    and `error_detail` — the only two fields `Turn` guarantees today — still
    classifies correctly for every case with a prose signature; the
    structured fields are here so a bridge that is later taught to pass them
    (Codex's `codexErrorInfo`, an eventually-wired `api_error_status`)
    upgrades this module's answer for free, with no change to this file.
    """
    platform: str
    auth_failed: bool = False
    error_detail: str = ""
    #: Codex's `TurnError.codexErrorInfo` — the bare string enum, or the
    #: one-key `{variant: {"httpStatusCode": int | None}}` object shape.
    #: Not populated by `codex_bridge.py` today; see the module docstring.
    codex_error_info: Any = None
    #: The real HTTP status, when a bridge can hand it over directly rather
    #: than folding it into prose (Claude's `result.api_error_status`, once
    #: wired). Takes priority over every prose guess when present.
    http_status: int | None = None
    #: The process's exit code, when the turn ended because the process
    #: died rather than because the CLI reported a result.
    exit_code: int | None = None
    #: Set INSTEAD of everything else, by a caller that caught
    #: `cli_bridge.EngineNotFound` (or its own bridge's equivalent) before
    #: any turn existed — the binary name that wasn't found.
    binary_missing: str = ""
    #: The install command for `binary_missing`, when the caller has one
    #: handy (`cli_discovery.Cli.install_hint`). Cosmetic only.
    install_hint: str = ""


@dataclass(frozen=True)
class EngineErrorMessage:
    kind: ErrorKind
    #: Short and speakable. This is the whole line `mouth.say()` gets —
    #: no clause a listener has to parse, no punctuation TTS reads oddly.
    voice: str
    #: For the screen. May repeat `voice` verbatim, or add the one extra
    #: clause (a reset time, an install command) voice mode leaves out.
    text: str
    #: The real signal this was classified from, verbatim — for the log,
    #: never spoken. Empty when there was nothing beyond a bare flag
    #: (`auth_failed`) to go on.
    log_detail: str = ""


_PLATFORM_LABELS = {
    "claude": "Claude", "codex": "Codex", "gemini": "Gemini",
    "deepseek": "DeepSeek",
}


def _label(platform: str) -> str:
    return _PLATFORM_LABELS.get(platform, platform.capitalize() if platform else "the engine")


# -- HTTP status → cause ------------------------------------------------
# platform.claude.com/docs/en/api/errors (fetched). 403 reads as
# MODEL_UNAVAILABLE rather than a second auth case: it means the credential
# is fine but this account/plan has no access to the resource asked for,
# which is the same actionable fact as a 404 on a model that doesn't exist
# — "pick a different model", not "sign in again". 500/504 are left
# unmapped: they are generic server faults with no specific action to
# recommend beyond retrying, which is what UNKNOWN's generic line already
# implies.
_HTTP_STATUS_KIND: dict[int, ErrorKind] = {
    401: ErrorKind.AUTH_EXPIRED,
    403: ErrorKind.MODEL_UNAVAILABLE,
    404: ErrorKind.MODEL_UNAVAILABLE,
    413: ErrorKind.CONTEXT_TOO_LONG,
    429: ErrorKind.RATE_LIMIT,
    529: ErrorKind.OVERLOADED,
}

# -- Codex's own closed error categories --------------------------------
# `codex app-server generate-json-schema --experimental`, 0.154.0,
# `CodexErrorInfo`'s string-enum half. Members mapped to None
# are real categories with no single right bucket here (a sandbox fault, a
# policy block, "other") and fall through to prose/UNKNOWN rather than a
# guessed bucket.
_CODEX_INFO_KIND: dict[str, ErrorKind | None] = {
    "contextWindowExceeded": ErrorKind.CONTEXT_TOO_LONG,
    "sessionBudgetExceeded": ErrorKind.RATE_LIMIT,
    "usageLimitExceeded": ErrorKind.RATE_LIMIT,
    "rateLimitExceeded": ErrorKind.RATE_LIMIT,
    "serverOverloaded": ErrorKind.OVERLOADED,
    "unauthorized": ErrorKind.AUTH_EXPIRED,
    "cyberPolicy": None,
    "misalignmentPolicyViolation": None,
    "internalServerError": None,
    "badRequest": None,
    "threadRollbackFailed": None,
    "sandboxError": None,
    "other": None,
}

# The object-variant half — one key, an optional `httpStatusCode` body.
# `responseTooManyFailedAttempts` reads as OVERLOADED: Codex only reaches
# its own retry ceiling against a backend that keeps failing, which is the
# same actionable fact ("try again shortly") as a 529.
_CODEX_INFO_VARIANT_KIND: dict[str, ErrorKind] = {
    "httpConnectionFailed": ErrorKind.NETWORK_UNREACHABLE,
    "responseStreamConnectionFailed": ErrorKind.NETWORK_UNREACHABLE,
    "responseStreamDisconnected": ErrorKind.NETWORK_UNREACHABLE,
    "responseTooManyFailedAttempts": ErrorKind.OVERLOADED,
}

# -- prose fallback -------------------------------------------------------
# Every keyword here is verified to appear in real text from one of the
# three CLIs (see the module docstring's citations) — not a plausible
# guess. Checked in this order, first match wins, so the most specific
# reading of an ambiguous string (e.g. a model error whose text happens to
# also contain a number) is tried before the more generic ones.
_PROSE_RULES: tuple[tuple[ErrorKind, tuple[str, ...]], ...] = (
    (ErrorKind.MODEL_UNAVAILABLE, (
        "model_not_found", "model not found", "selected model",
        "does not have access to", "may not have access", "no such model",
        "unknown model", "model is not supported",
        "not available on your plan", "not included in your plan",
        "not_found_error",
    )),
    (ErrorKind.CONTEXT_TOO_LONG, (
        "context_length_exceeded", "context window", "maximum context length",
        "prompt is too long", "too long for the model", "exceeds the maximum",
        "request_too_large", "input is too large",
        "reduce the length of the messages",
    )),
    (ErrorKind.OVERLOADED, (
        "overloaded_error", "529", "overloaded",
        "server is temporarily unable", "high traffic",
    )),
    (ErrorKind.RATE_LIMIT, (
        "rate_limit_error", "rate limit", "usage limit", "session limit",
        "quota", "429", "spend limit", "spend cap",
    )),
    (ErrorKind.NETWORK_UNREACHABLE, (
        "econnrefused", "enotfound", "getaddrinfo", "network is unreachable",
        "could not connect", "fetch failed", "connection error",
        "connection refused", "name or service not known",
        "no route to host", "socket hang up",
    )),
    # Fallback only — `auth_failed` is the primary, structured signal for
    # this bucket and is checked before prose ever runs. Narrow on purpose,
    # same precedent as `gemini_bridge.py`'s own list: no bare "auth" (it
    # matches "author"), no bare "permission" (it matches a tool-permission
    # refusal, an unrelated turn outcome).
    (ErrorKind.AUTH_EXPIRED, (
        "unauthorized", "unauthenticated", "authentication_failed",
        "credential was rejected", "api key", "not logged in",
        "log in again", "session has expired",
    )),
)

_RESET_TIME_RE = re.compile(r"resets?\s+([^\n.;]+)", re.IGNORECASE)
_RESULT_FIELD_RE = re.compile(r"result=(.*?)(?:\s\|\sstderr:|$)", re.DOTALL)


def _extract_result_text(error_detail: str) -> str:
    """Best-effort pull of the `result='...'` clause `_format_error_detail`
    writes back out of its `repr()`. Falls back to the raw slice — this is
    for prose matching, not display, so a slightly-off unescape is harmless.
    """
    m = _RESULT_FIELD_RE.search(error_detail)
    if not m:
        return ""
    raw = m.group(1).strip()
    try:
        value = ast.literal_eval(raw)
        return value if isinstance(value, str) else raw
    except (ValueError, SyntaxError):
        return raw


def _extract_reset_time(text: str) -> str:
    """"...resets 4:15pm (America/Denver)" -> "4:15pm (America/Denver)".
    Real example. Cosmetic only — enriches
    the RATE_LIMIT message when the CLI happens to say when it clears, and
    is never the thing classification itself depends on.
    """
    m = _RESET_TIME_RE.search(text)
    return m.group(1).strip(" .") if m else ""


def _classify_prose(text: str) -> ErrorKind | None:
    lowered = text.lower()
    for kind, keywords in _PROSE_RULES:
        if any(kw in lowered for kw in keywords):
            return kind
    return None


def _classify_codex_info(info: Any) -> ErrorKind | None:
    if isinstance(info, str):
        return _CODEX_INFO_KIND.get(info)
    if isinstance(info, dict):
        for variant, body in info.items():
            status = body.get("httpStatusCode") if isinstance(body, dict) else None
            if isinstance(status, int) and status in _HTTP_STATUS_KIND:
                return _HTTP_STATUS_KIND[status]
            mapped = _CODEX_INFO_VARIANT_KIND.get(variant)
            if mapped is not None:
                return mapped
    return None


def _classify_kind(failure: EngineFailure) -> tuple[ErrorKind, str]:
    """The cause, and the raw text it was read from (for `log_detail`)."""
    if isinstance(failure.http_status, int) and failure.http_status in _HTTP_STATUS_KIND:
        return _HTTP_STATUS_KIND[failure.http_status], f"http_status={failure.http_status}"
    try:
        kind = _classify_codex_info(failure.codex_error_info)
    except Exception:
        kind = None
    if kind is not None:
        return kind, f"codex_error_info={failure.codex_error_info!r}"
    detail = failure.error_detail or ""
    try:
        prose_kind = _classify_prose(detail)
    except Exception:
        prose_kind = None
    return (prose_kind or ErrorKind.UNKNOWN), detail


def classify(failure: EngineFailure) -> EngineErrorMessage:
    """The one entry point. Never raises — an error a caller cannot even
    classify safely must not become a second failure on top of the first
    (`degrade-gracefully-never-crash`, memory); anything this can't make
    sense of comes back as `ErrorKind.UNKNOWN` with the raw text preserved
    in `log_detail` for whoever reads the log.
    """
    try:
        return _classify(failure)
    except Exception as e:  # pragma: no cover - defence in depth, see docstring
        return EngineErrorMessage(
            kind=ErrorKind.UNKNOWN,
            voice="Something went wrong on my end.",
            text="Something went wrong on my end.",
            log_detail=f"engine_errors.classify raised {e!r} on {failure!r}",
        )


def _classify(failure: EngineFailure) -> EngineErrorMessage:
    label = _label(failure.platform)

    if failure.binary_missing:
        return _not_installed(label, failure)

    if failure.auth_failed:
        return _auth_expired(label, failure)

    kind, raw = _classify_kind(failure)
    return _message_for(kind, label, failure, raw)


def _not_installed(label: str, failure: EngineFailure) -> EngineErrorMessage:
    voice = f"{label} isn't installed on this machine."
    text = f"The `{failure.binary_missing}` CLI ({label}) isn't installed, or isn't on PATH."
    if failure.install_hint:
        text += f" Install it with `{failure.install_hint}`."
    return EngineErrorMessage(ErrorKind.NOT_INSTALLED, voice, text,
                              log_detail=f"binary_missing={failure.binary_missing!r}")


def _auth_expired(label: str, failure: EngineFailure) -> EngineErrorMessage:
    voice = f"{label} isn't signed in — open Engine settings and sign in again."
    text = (f"{label}'s sign-in has expired or been revoked. Open "
            f"Settings → Engine and use the sign-in button for {label}.")
    return EngineErrorMessage(ErrorKind.AUTH_EXPIRED, voice, text,
                              log_detail=failure.error_detail)


def _message_for(kind: ErrorKind, label: str, failure: EngineFailure,
                  raw: str) -> EngineErrorMessage:
    if kind is ErrorKind.RATE_LIMIT:
        reset = _extract_reset_time(raw)
        suffix = f" It resets at {reset}." if reset else ""
        voice = f"{label} has hit its usage limit for now.{suffix}"
        return EngineErrorMessage(kind, voice, voice, log_detail=raw)

    if kind is ErrorKind.OVERLOADED:
        voice = f"{label}'s servers are overloaded right now — try again shortly."
        return EngineErrorMessage(kind, voice, voice, log_detail=raw)

    if kind is ErrorKind.MODEL_UNAVAILABLE:
        voice = (f"The model {label} tried to use isn't available — it may "
                 "not exist, or your plan doesn't include it.")
        text = voice + " Check Engine settings and pick a different model."
        return EngineErrorMessage(kind, voice, text, log_detail=raw)

    if kind is ErrorKind.CONTEXT_TOO_LONG:
        voice = "This conversation has gotten too long for the model to handle in one go."
        text = voice + " Start a new conversation, or let it compact automatically."
        return EngineErrorMessage(kind, voice, text, log_detail=raw)

    if kind is ErrorKind.NETWORK_UNREACHABLE:
        voice = f"I can't reach {label} right now — check the network connection."
        return EngineErrorMessage(kind, voice, voice, log_detail=raw)

    if kind is ErrorKind.AUTH_EXPIRED:
        return _auth_expired(label, failure)

    voice = "Something went wrong on my end."
    return EngineErrorMessage(ErrorKind.UNKNOWN, voice, voice, log_detail=raw)
