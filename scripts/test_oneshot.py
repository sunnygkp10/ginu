#!/usr/bin/env python3
"""memory/1 — `vori/oneshot.py`, the shared one-shot primitive.

Guards (memory design §1.2):
  - failure (nonzero exit, timeout, missing binary) returns "" — never
    None, never raises
  - newlines in the model's reply survive: `oneshot.run` must not flatten
    whitespace the way janitor's own wrapper does, or a classifier's
    `merged_body` loses its line breaks
  - `janitor._oneshot`'s own output is byte-identical to before the lift:
    still flattened to one line, still None (not "") on failure

Stubs `subprocess.run` — no real model call.

Run:  .venv/bin/python scripts/test_oneshot.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import janitor, oneshot

# oneshot.run() unconditionally os.makedirs(BARE_DIR) before the (stubbed)
# subprocess call — BARE_DIR has no CFG/env override, so left alone this
# creates a real directory under the user's live ~/.vori.
oneshot.BARE_DIR = os.path.join(tempfile.mkdtemp(), "oneshot")

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class _Proc:
    def __init__(self, returncode: int, stdout: str, stderr: str = ""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _stub(returncode: int, stdout: str, stderr: str = ""):
    def fake_run(*a, **k):
        return _Proc(returncode, stdout, stderr)
    return fake_run


def main() -> int:
    real_run = subprocess.run

    print("failure returns '', never None, never raises")

    def raising_run(*a, **k):
        raise subprocess.TimeoutExpired(cmd="claude", timeout=20.0)
    subprocess.run = raising_run
    try:
        got = oneshot.run("hello")
        check("timeout -> ''", got == "", repr(got))
    finally:
        subprocess.run = real_run

    subprocess.run = _stub(1, "some output anyway")
    try:
        got = oneshot.run("hello")
        check("nonzero exit -> ''", got == "", repr(got))
    finally:
        subprocess.run = real_run

    print("\nnewlines survive")

    subprocess.run = _stub(0, "line one\nline two\n  line three  \n")
    try:
        got = oneshot.run("hello")
        check("internal newlines preserved", got == "line one\nline two\n  line three",
              repr(got))
    finally:
        subprocess.run = real_run

    print("\njanitor's wrapper is byte-identical to its pre-lift behaviour")

    subprocess.run = _stub(0, "  line one\nline two  \n")
    try:
        got = janitor._oneshot("hello")
        check("flattened to one line, joined on whitespace",
              got == "line one line two", repr(got))
    finally:
        subprocess.run = real_run

    subprocess.run = _stub(1, "whatever")
    try:
        got = janitor._oneshot("hello")
        check("failure -> None, not ''", got is None, repr(got))
    finally:
        subprocess.run = real_run

    subprocess.run = _stub(0, "   \n  \n")
    try:
        got = janitor._oneshot("hello")
        check("blank success output -> None", got is None, repr(got))
    finally:
        subprocess.run = real_run

    print("\na failed call's real reason reaches the machine feed — the "
          "dreamer's own blind spot (memory/model.py's 'parse-failed' with "
          "nothing behind it)")

    from vori import ui
    real_event = ui.event
    seen: list[tuple[str, str, int]] = []
    ui.event = lambda kind, text, level=ui.NORMAL, **k: seen.append(
        (kind, text, level))

    subprocess.run = _stub(
        1, "", "Invalid API key: sk-ant-api03-not1234a5real6789key0123456789 "
        "· Please run /login")
    try:
        got = oneshot.run("some prompt that must never appear in the log")
    finally:
        subprocess.run = real_run
    check("still returns '' — the failure contract is unchanged",
          got == "", repr(got))
    rows = [r for r in seen if r[0] == "error"]
    check("a kind:error row was logged", len(rows) >= 1)
    if rows:
        text = rows[-1][1]
        check("...naming the platform and exit code", "exit 1" in text, text)
        check("...carrying the CLI's own stderr", "Please run /login" in text, text)
        check("...with the token-shaped part redacted",
              "[redacted]" in text and "not1234a5real6789key0123456789" not in text,
              text)
        check("...and never the prompt itself",
              "some prompt that must never appear" not in text, text)
        check("...at QUIET, so it is never dropped by verbosity",
              rows[-1][2] == ui.QUIET, str(rows[-1][2]))
    seen.clear()

    print("\n...and a clean run logs nothing")
    subprocess.run = _stub(0, "fine")
    try:
        oneshot.run("hello")
    finally:
        subprocess.run = real_run
    error_rows = [r for r in seen if r[0] == "error"]
    check("no error row for a successful call",
          error_rows == [], str(error_rows))
    ui.event = real_event

    print("\nthe prompt rides on stdin, never argv — Windows caps a command "
          "line at 32767 chars (WinError 206 on every dreamer pass)")
    big = "transcript line that is long enough to matter. " * 1000  # ~47k
    seen_calls: list[tuple[list, dict]] = []

    def spy(cmd, **k):
        # Only the one-shot call itself: with a CLI missing from PATH,
        # cli_discovery.resolve_binary() first runs `npm prefix -g` through
        # this same subprocess.run, and that probe is not what is under test
        # (it made seen_calls[0] an npm call on a runner that has npm and no
        # codex).
        if not (len(cmd) > 1 and cmd[1:3] == ["prefix", "-g"]):
            seen_calls.append((cmd, k))
        return _Proc(0, "ok")

    for platform in ("claude", "codex"):
        seen_calls.clear()
        real_status = oneshot.models.engine_status
        oneshot.models.engine_status = lambda p=platform: {"platform": p}
        subprocess.run = spy
        try:
            oneshot.run(big)
        finally:
            subprocess.run = real_run
            oneshot.models.engine_status = real_status
        cmd, kw = seen_calls[0]
        check(f"{platform}: {len(big)}-char prompt is not in argv",
              all(big not in a and len(a) < 5000 for a in cmd)
              and len(subprocess.list2cmdline(cmd)) < 8000,
              str(len(subprocess.list2cmdline(cmd))))
        check(f"{platform}: it is delivered as input=",
              big in (kw.get("input") or ""))
        check(f"{platform}: stdin is not inherited", "stdin" not in kw)

    print("\ngemini: -p always carries a value (a bare -p exits 1 with "
          "'Not enough arguments following: p'), prompt stays on stdin")
    for caller, system in (("dreamer-extract", oneshot._SYSTEM_PROMPT),
                           ("dreamer-extract", ""), ("", "   ")):
        seen_calls.clear()
        real_status = oneshot.models.engine_status
        oneshot.models.engine_status = lambda: {"platform": "gemini"}
        subprocess.run = spy
        try:
            oneshot.run(big, system=system, caller=caller)
        finally:
            subprocess.run = real_run
            oneshot.models.engine_status = real_status
        cmd, kw = seen_calls[0]
        i = cmd.index("-p") if "-p" in cmd else -1
        tag = f"gemini {caller or 'no-caller'} system={system[:6]!r}"
        check(f"{tag}: -p present with a non-empty, non-flag value",
              i >= 0 and i + 1 < len(cmd) and cmd[i + 1].strip() != ""
              and not cmd[i + 1].startswith("-"), str(cmd))
        check(f"{tag}: prompt on stdin, not argv, no Claude-only flags",
              big in (kw.get("input") or "") and big not in " ".join(cmd)
              and not {"--system-prompt", "--disallowed-tools",
                       "--strict-mcp-config",
                       "--no-session-persistence"} & set(cmd), str(cmd[:6]))

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
