#!/usr/bin/env python3
"""A rejected credential is a fact of its own, not a crash.

Two halves, matching the two things that used to report identically:
  1. each engine RECOGNISES its own auth failure, off structured fields —
     the Claude event shapes here are the ones the installed 2.1.261
     actually emitted under an invalid key, and the Codex ones
     are the `codexErrorInfo` variants its own protocol schema declares;
  2. a worker buried after one says so, instead of quoting an exit code
     that reads the same for a segfault.

Run: python scripts/test_cli_auth.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def check(name: str, got, want=True) -> int:
    ok = got == want
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got {got!r}, want {want!r}")
    return 0 if ok else 1


_real_event = None


def _capture_events() -> list[tuple[str, str, int]]:
    """Every `ui.event` the bridge makes, kind and level intact — the channel
    assertion is made against the real routing table rather than against a
    string we happen to recognise."""
    global _real_event
    from vori import ui

    rows: list[tuple[str, str, int]] = []
    _real_event = ui.event
    ui.event = lambda kind, text, level=ui.NORMAL, **k: rows.append(
        (kind, text, level))
    return rows


def _restore_events() -> None:
    from vori import ui

    if _real_event is not None:
        ui.event = _real_event


def _retry(attempt: int, *, status: int = 401,
           error: str = "authentication_failed") -> dict:
    return {"type": "system", "subtype": "api_retry", "attempt": attempt,
            "max_retries": 10, "retry_delay_ms": 513, "error_status": status,
            "error": error, "session_id": "s"}


def _bridge(**kw):
    from vori.cli_bridge import ClaudeBridge, Turn

    said: list[str] = []
    bridge = ClaudeBridge(on_text=lambda t: None,
                          on_auth_failed=said.append, **kw)
    bridge._current = Turn(text_blocks=[], tool_calls=[], seq=1)
    bridge._turn_done.clear()
    return bridge, said


def claude_side() -> int:
    from vori import ui
    from vori.cli_bridge import Turn

    failed = 0
    bridge, said = _bridge()
    bridge._handle(_retry(1))
    failed += check("one 401 marks the turn", bridge._current.auth_failed)
    failed += check("one 401 stays quiet — a refresh may yet work", said, [])
    bridge._handle(_retry(2))
    failed += check("the second 401 is announced", len(said), 1)
    bridge._handle(_retry(3))
    failed += check("and is announced only once per turn", len(said), 1)
    failed += check("the detail names the credential, never a token",
                    "credential" in said[0] and "401" in said[0])

    # A retry that is not about auth must not be mistaken for one — the CLI
    # backs off on 429s and 500s through this same event.
    bridge, said = _bridge()
    rows = _capture_events()
    bridge._handle(_retry(1, status=429, error="rate_limit"))
    bridge._handle(_retry(2, status=429, error="rate_limit"))
    failed += check("a 429 retry is not an auth failure",
                    (bridge._current.auth_failed, said), (False, []))
    # But it must not vanish either: every
    # non-401 status used to fall to a bare `return` — no log row, no UI
    # event, nothing — so a CLI backing off against an overloaded API
    # streamed nothing for four and a half minutes and left no trace at all,
    # which is why candidate A could not be settled from disk.
    retries = [r for r in rows if "api_retry" in r[1]]
    failed += check("...but it IS recorded, which is the whole of fix 3",
                    len(retries), 2)
    first = retries[0] if retries else ("", "", -1)
    failed += check("...naming the status and the attempt",
                    "429" in first[1] and "1/10" in first[1])
    failed += check("...on the MACHINE channel, at QUIET — a row only "
                    "written under raised verbosity is not evidence",
                    (ui.channel_of(first[0]), first[2]),
                    (ui.MACHINE, ui.QUIET))
    _restore_events()

    # The result event that ends an auth-failed turn carries no auth field
    # at all (verified: subtype "success", is_error true, terminal_reason
    # "api_error"). The flag has to survive it.
    bridge, said = _bridge()
    bridge._handle(_retry(1))
    bridge._handle(_retry(2))
    bridge._handle({"type": "result", "subtype": "success", "is_error": True,
                    "terminal_reason": "api_error", "usage": {}})
    turn = bridge._current
    failed += check("the ended turn is an error AND an auth failure",
                    (turn.is_error, turn.was_interrupted, turn.auth_failed),
                    (True, False, True))
    failed += check("a fresh turn starts clean",
                    Turn(text_blocks=[], tool_calls=[]).auth_failed, False)
    return failed


def codex_side() -> int:
    from vori.codex_bridge import _auth_error_reason

    failed = 0
    failed += check("the bare `unauthorized` category is recognised",
                    bool(_auth_error_reason({"message": "no",
                                             "codexErrorInfo": "unauthorized"})))
    failed += check("a 401 forwarded on a variant is recognised",
                    bool(_auth_error_reason({
                        "message": "no",
                        "codexErrorInfo": {
                            "responseStreamConnectionFailed": {
                                "httpStatusCode": 401}}})))
    failed += check("a 500 on the same variant is not",
                    _auth_error_reason({
                        "message": "no",
                        "codexErrorInfo": {
                            "httpConnectionFailed": {"httpStatusCode": 500}}}), "")
    failed += check("another closed category is not",
                    _auth_error_reason({"message": "slow down",
                                        "codexErrorInfo": "rateLimitExceeded"}), "")
    failed += check("prose alone never convicts",
                    _auth_error_reason({"message": "401 unauthorized"}), "")
    failed += check("a missing error is not an auth failure",
                    _auth_error_reason(None), "")
    return failed


def worker_side() -> int:
    """The report a buried worker writes."""
    from vori import workers

    failed = 0

    class Bridge:
        platform = "codex"
        auth_detail = "the CLI's credential was rejected (401)"

    worker = workers.Worker.__new__(workers.Worker)
    worker.bridge = Bridge()
    note = worker._auth_note()
    failed += check("the note names the fix, not the exit code",
                    "sign the codex cli back in" in note.lower())
    failed += check("and never quotes a process exit code",
                    "exited with code" not in note)

    Bridge.auth_detail = ""
    failed += check("no auth failure, no note", worker._auth_note(), "")
    return failed


def gate_side() -> int:
    """`auth_for` is the front half: cheap enough to ask before the work,
    and asymmetric about which answers it is willing to remember."""
    from vori import cli_discovery

    failed = 0
    original_installed, original_run = cli_discovery._installed, cli_discovery._run
    answer = {"claude": '{"loggedIn": true}'}
    calls: list[str] = []

    def run(binary: str, args: list[str]):
        if args == ["--version"]:
            return 0, "1.2.3"
        calls.append(binary)
        if binary.endswith("claude"):
            return 0, answer["claude"]
        return 0, "Logged in using ChatGPT"

    cli_discovery.reset_for_tests()
    cli_discovery._installed = lambda _binary: True
    cli_discovery._run = run
    try:
        failed += check("a first ask probes",
                        (cli_discovery.auth_for("claude")["auth"], bool(calls)),
                        ("authenticated", True))
        calls.clear()
        failed += check("a fresh yes is reused — four spawns ask once",
                        (cli_discovery.auth_for("claude")["auth"], calls),
                        ("authenticated", []))
        failed += check("a yes older than the window is re-asked",
                        bool(cli_discovery.auth_for("claude", trust_s=0.0)
                             and calls))

        answer["claude"] = '{"loggedIn": false}'
        failed += check("a signed-out CLI reads as signed out",
                        cli_discovery.auth_for("claude", trust_s=0.0)["auth"],
                        "unauthenticated")
        calls.clear()
        # The user's next move after being told to sign in is to sign in.
        answer["claude"] = '{"loggedIn": true}'
        failed += check("a no is never reused — signing in takes effect at once",
                        cli_discovery.auth_for("claude")["auth"], "authenticated")
        failed += check("...because it re-probed", bool(calls))

        argv = cli_discovery.login_argv("claude")
        failed += check("the sign-in command is the CLI's own",
                        argv[1:], ["auth", "login"])
        failed += check("and there is none to guess for an unknown engine",
                        cli_discovery.login_argv("nope"), [])
    finally:
        cli_discovery._installed, cli_discovery._run = original_installed, original_run
        cli_discovery.reset_for_tests()
    return failed


def refusal_side() -> int:
    """A signed-out spawn is refused before it reserves anything.

    `auth_refusal` takes the platform explicitly (dualstack) — the caller
    (`Pool.spawn`) resolves it against the TASK's own engine, not the
    session's, so there is no `models.engine_status` to monkeypatch here
    any more.
    """
    from vori import cli_discovery, workers

    failed = 0
    original = cli_discovery.auth_for
    status = {"id": "claude", "label": "Claude Code", "installed": True,
              "auth": "authenticated", "version": "1.2.3"}
    cli_discovery.auth_for = lambda platform, **kw: status
    try:
        failed += check("signed in, nothing to say",
                        workers.auth_refusal("claude"), "")
        status["auth"] = "unauthenticated"
        why = workers.auth_refusal("claude")
        failed += check("signed out refuses", bool(why))
        failed += check("and the refusal names the sign-in command",
                        "auth login" in why)
        status["auth"], status["installed"] = "unknown", True
        failed += check("an unknown answer fails OPEN — uncertainty never "
                        "blocks every task on the machine",
                        workers.auth_refusal("claude"), "")
        status["installed"] = False
        failed += check("a CLI that is not there refuses",
                        "not installed" in workers.auth_refusal("claude"))
    finally:
        cli_discovery.auth_for = original
    return failed


def main() -> int:
    failed = (claude_side() + codex_side() + worker_side()
              + gate_side() + refusal_side())
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
