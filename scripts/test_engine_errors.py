#!/usr/bin/env python3
"""Table-driven checks for `vori.engine_errors.classify`.

Every `error_detail` string below is built the same way
`cli_bridge._format_error_detail` builds one, or is a
prose string captured verbatim from a real source — never an invented
"plausible" error. See `vori/engine_errors.py`'s module docstring for where
each one comes from.

Run: .venv/bin/python scripts/test_engine_errors.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, got, want=True) -> int:
    ok = got == want
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got {got!r}, want {want!r}")
    return 0 if ok else 1


def _detail(subtype: str = "", terminal_reason: str = "", result: str = "",
           stderr: str = "") -> str:
    """Reproduces `cli_bridge._format_error_detail`'s join, without
    importing it (that module belongs to task/claudeerr, still in flight).
    Keeping the two independent means a format drift there will show up as
    a real classification miss here rather than being hidden by sharing code.
    """
    parts = []
    if subtype:
        parts.append(f"subtype={subtype}")
    if terminal_reason:
        parts.append(f"terminal_reason={terminal_reason}")
    if result:
        parts.append(f"result={result[:300]!r}")
    head = " ".join(parts) or "no structured fields on the result event"
    if stderr:
        head += f" | stderr: {stderr}"
    return head


def main() -> int:
    global FAILED
    from vori.engine_errors import classify, EngineFailure, ErrorKind

    failed = 0

    # -- not installed --------------------------------------------------
    msg = classify(EngineFailure(platform="codex", binary_missing="codex",
                                 install_hint="npm install -g @openai/codex"))
    failed += check("codex binary missing -> NOT_INSTALLED", msg.kind, ErrorKind.NOT_INSTALLED)
    failed += check("...install hint reaches the screen text",
                    "npm install -g @openai/codex" in msg.text, True)
    failed += check("...voice names the engine, not the binary",
                    "Codex" in msg.voice and "codex" not in msg.voice, True)

    msg = classify(EngineFailure(platform="gemini", binary_missing="agy"))
    failed += check("gemini binary missing, no hint -> still NOT_INSTALLED",
                    msg.kind, ErrorKind.NOT_INSTALLED)
    failed += check("...no hint means no 'Install it with' clause",
                    "Install it with" in msg.text, False)

    # -- auth: the structured flag wins regardless of prose --------------
    msg = classify(EngineFailure(platform="claude", auth_failed=True,
                                 error_detail=_detail("success", "api_error",
                                                      "some unrelated API error")))
    failed += check("claude auth_failed=True -> AUTH_EXPIRED", msg.kind, ErrorKind.AUTH_EXPIRED)
    failed += check("...points at Engine settings' sign-in button",
                    "Engine" in msg.text and "sign-in" in msg.text.lower(), True)
    failed += check("...voice is short and mentions the engine",
                    msg.voice.startswith("Claude") and "\n" not in msg.voice, True)

    # -- claude: real captures, joined the way _format_error_detail joins -
    model_detail = _detail(
        "success", "api_error",
        "There's an issue with the selected model (definitely-not-a-real-"
        "model-xyz). It may not exist or you may not have access to it. "
        "Run --model to pick a different model.")
    msg = classify(EngineFailure(platform="claude", error_detail=model_detail))
    failed += check("claude bad --model (live probe, 2.1.282) -> MODEL_UNAVAILABLE",
                    msg.kind, ErrorKind.MODEL_UNAVAILABLE)
    failed += check("...text suggests a fix", "Engine settings" in msg.text, True)

    session_limit_detail = _detail(
        "success", "api_error",
        "You've hit your session limit · resets 4:15pm (America/Denver)")
    msg = classify(EngineFailure(platform="claude", error_detail=session_limit_detail))
    failed += check("claude session limit (docs/task-deaths-analysis.md) -> RATE_LIMIT",
                    msg.kind, ErrorKind.RATE_LIMIT)
    failed += check("...reset time is lifted into the voice line",
                    "4:15pm (America/Denver)" in msg.voice, True)

    overload_detail = _detail(
        "success", "api_error",
        "I'll start by finding the code and reading the specs.\n"
        "API Error: 529 Overloaded. This is a server-side issue, usually temporary")
    msg = classify(EngineFailure(platform="claude", error_detail=overload_detail))
    failed += check("claude 529 (docs/task-deaths-analysis.md) -> OVERLOADED",
                    msg.kind, ErrorKind.OVERLOADED)

    network_detail = _detail(stderr="Error: connect ECONNREFUSED 127.0.0.1:9")
    msg = classify(EngineFailure(platform="claude", error_detail=network_detail))
    failed += check("claude process died with a connection-refused stderr tail "
                    "-> NETWORK_UNREACHABLE", msg.kind, ErrorKind.NETWORK_UNREACHABLE)

    http_msg = classify(EngineFailure(platform="claude", http_status=529,
                                      error_detail="anything, even empty"))
    failed += check("an explicit http_status=529 outranks prose", http_msg.kind,
                    ErrorKind.OVERLOADED)

    context_detail = _detail("success", "api_error",
                             "prompt is too long: 512000 tokens > 200000 maximum")
    msg = classify(EngineFailure(platform="claude", error_detail=context_detail))
    failed += check("claude context-length message -> CONTEXT_TOO_LONG",
                    msg.kind, ErrorKind.CONTEXT_TOO_LONG)

    # -- codex: the structured enum, both shapes -------------------------
    for info, want, label in (
        ("usageLimitExceeded", ErrorKind.RATE_LIMIT, "usageLimitExceeded"),
        ("rateLimitExceeded", ErrorKind.RATE_LIMIT, "rateLimitExceeded"),
        ("sessionBudgetExceeded", ErrorKind.RATE_LIMIT, "sessionBudgetExceeded"),
        ("serverOverloaded", ErrorKind.OVERLOADED, "serverOverloaded"),
        ("contextWindowExceeded", ErrorKind.CONTEXT_TOO_LONG, "contextWindowExceeded"),
        ("unauthorized", ErrorKind.AUTH_EXPIRED, "unauthorized"),
    ):
        msg = classify(EngineFailure(platform="codex", codex_error_info=info))
        failed += check(f"codex codexErrorInfo={label!r} -> {want.value}", msg.kind, want)

    msg = classify(EngineFailure(
        platform="codex",
        codex_error_info={"httpConnectionFailed": {"httpStatusCode": None}}))
    failed += check("codex httpConnectionFailed (no status) -> NETWORK_UNREACHABLE",
                    msg.kind, ErrorKind.NETWORK_UNREACHABLE)

    msg = classify(EngineFailure(
        platform="codex",
        codex_error_info={"responseStreamConnectionFailed": {"httpStatusCode": 401}}))
    failed += check("codex object variant carrying httpStatusCode=401 -> AUTH_EXPIRED "
                    "(status inside the variant outranks the variant's own default)",
                    msg.kind, ErrorKind.AUTH_EXPIRED)

    msg = classify(EngineFailure(
        platform="codex",
        codex_error_info={"responseTooManyFailedAttempts": {"httpStatusCode": None}}))
    failed += check("codex responseTooManyFailedAttempts -> OVERLOADED",
                    msg.kind, ErrorKind.OVERLOADED)

    # badRequest carries no bucket of its own; the caller's message text is
    # what actually says why, same as every unwired case.
    msg = classify(EngineFailure(
        platform="codex", codex_error_info="badRequest",
        error_detail="the model does not have access to this endpoint"))
    failed += check("codex badRequest + a model-shaped message -> MODEL_UNAVAILABLE",
                    msg.kind, ErrorKind.MODEL_UNAVAILABLE)

    # -- gemini: prose only, same precedent gemini_bridge.py already uses -
    msg = classify(EngineFailure(platform="gemini", auth_failed=True,
                                 error_detail="Gemini credential rejected: 401 unauthorized"))
    failed += check("gemini credential rejected -> AUTH_EXPIRED", msg.kind, ErrorKind.AUTH_EXPIRED)

    msg = classify(EngineFailure(platform="gemini",
                                 error_detail="rate limit exceeded, please retry later"))
    failed += check("gemini rate limit prose -> RATE_LIMIT", msg.kind, ErrorKind.RATE_LIMIT)

    msg = classify(EngineFailure(
        platform="gemini",
        error_detail="the requested model does not have access to this feature"))
    failed += check("gemini model-access prose -> MODEL_UNAVAILABLE",
                    msg.kind, ErrorKind.MODEL_UNAVAILABLE)

    msg = classify(EngineFailure(platform="gemini",
                                 error_detail="context window exceeded for this request"))
    failed += check("gemini context-window prose -> CONTEXT_TOO_LONG",
                    msg.kind, ErrorKind.CONTEXT_TOO_LONG)

    msg = classify(EngineFailure(
        platform="gemini",
        error_detail="fetch failed: getaddrinfo ENOTFOUND generativelanguage.googleapis.com"))
    failed += check("gemini DNS/fetch failure prose -> NETWORK_UNREACHABLE",
                    msg.kind, ErrorKind.NETWORK_UNREACHABLE)

    # -- the unknown case: generic line kept, real text preserved --------
    msg = classify(EngineFailure(platform="gemini",
                                 error_detail="a completely novel failure nobody has filed yet"))
    failed += check("unrecognised prose -> UNKNOWN", msg.kind, ErrorKind.UNKNOWN)
    failed += check("...but the generic line is unchanged from today's",
                    msg.voice, "Something went wrong on my end.")
    failed += check("...and the real text isn't thrown away",
                    "novel failure" in msg.log_detail, True)

    # -- never crash on garbage -------------------------------------------
    for garbage in (
        EngineFailure(platform="claude", error_detail=None),  # type: ignore[arg-type]
        EngineFailure(platform="claude", error_detail=12345),  # type: ignore[arg-type]
        EngineFailure(platform="", error_detail=""),
        EngineFailure(platform="claude", codex_error_info={"nested": {"httpStatusCode": "not-an-int"}}),
        EngineFailure(platform="claude", codex_error_info=object()),
        EngineFailure(platform="claude", error_detail="result=" + "x" * 5000),
    ):
        try:
            msg = classify(garbage)
            ok = bool(isinstance(msg.kind, ErrorKind) and isinstance(msg.voice, str) and msg.voice)
        except Exception as e:
            ok = False
            print(f"        classify raised on {garbage!r}: {e!r}")
        failed += check(f"never raises: {garbage!r}", ok, True)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
