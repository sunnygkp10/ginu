#!/usr/bin/env python3
"""T7 (permission-modes design §1.3, amended by decision 0040): Codex carries
the Ginu mode on every turn.

  Read only (or no tools)      -> sandboxPolicy readOnly,       approvalPolicy never
  Ask / Edit / Full auto       -> sandboxPolicy workspaceWrite, approvalPolicy untrusted

and nothing is ever `danger-full-access` + `never` again. The Addendum's bug
is the reason for workspaceWrite: told it is read-only, the Codex model says
it cannot write and never asks, so a write role could not do its job.

    python scripts/test_codex_permission_policy.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.codex_bridge import CodexBridge  # noqa: E402
from vori.config import CFG  # noqa: E402

FAILS: list[str] = []
N = 0


def check(ok: bool, what: str) -> None:
    global N
    N += 1
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {what}")
    if not ok:
        FAILS.append(what)


def bridge(mode: str | None = None, **kw) -> tuple[CodexBridge, list, list, list]:
    asked: list = []
    b = CodexBridge(on_text=lambda t: None, permission_mode=mode,
                    on_permission=lambda rid, name, inp: asked.append((rid, name)),
                    **kw)
    sent: list = []
    written: list = []
    b._request = lambda method, params, *a, **k: (
        sent.append((method, params)) or {"turn": {"id": "turn-1"}})
    b._write = written.append
    b.session_id = "thread-1"
    return b, sent, written, asked


def turn_params(b, sent) -> dict:
    b.send("hello")
    method, params = sent[-1]
    assert method == "turn/start", method
    return params


def main() -> int:
    os.environ.pop("VORI_PERMISSION_MODE", None)
    saved = CFG.PERMISSION_MODE
    try:
        print("\n\033[1mthe main thread, per Ginu mode\033[0m\n")
        for mode, (ap, sb, kebab) in {
                "read_only": ("never", "readOnly", "read-only"),
                "ask": ("untrusted", "workspaceWrite", "workspace-write"),
                "edit": ("untrusted", "workspaceWrite", "workspace-write"),
                "full_auto": ("untrusted", "workspaceWrite", "workspace-write"),
        }.items():
            CFG.PERMISSION_MODE = mode
            b, sent, _, _ = bridge()
            tp = b._thread_params()
            check(tp["approvalPolicy"] == ap and tp["sandbox"] == kebab,
                  f"{mode}: thread/start {ap} + {kebab}")
            p = turn_params(b, sent)
            check(p["approvalPolicy"] == ap and p["sandboxPolicy"] == {"type": sb},
                  f"{mode}: every turn/start carries {ap} + sandboxPolicy {sb}")
        CFG.PERMISSION_MODE = "bypassPermissions"
        b, sent, _, _ = bridge()
        tp, p = b._thread_params(), turn_params(b, sent)
        check(tp["sandbox"] != "danger-full-access" and tp["approvalPolicy"] != "never"
              and p["sandboxPolicy"] == {"type": "workspaceWrite"},
              "an old bypassPermissions setting is gated now, never full access")

        print("\n\033[1ma switch lands on the next turn\033[0m\n")
        CFG.PERMISSION_MODE = "full_auto"
        b, sent, _, _ = bridge()
        got: list = []
        check(b.set_permission_mode("plan", on_result=lambda ok, e: got.append(ok))
              and got == [True], "set_permission_mode is accepted, nothing respawns")
        CFG.PERMISSION_MODE = "read_only"
        b._turn_done.set()
        p = turn_params(b, sent)
        check(p["approvalPolicy"] == "never" and p["sandboxPolicy"] == {"type": "readOnly"},
              "the turn after Full auto -> Read only carries readOnly + never")
        CFG.PERMISSION_MODE = "edit"
        b._turn_done.set()
        p = turn_params(b, sent)
        check(p["sandboxPolicy"] == {"type": "workspaceWrite"},
              "...and back again on the turn after that")

        print("\n\033[1mapprovals: Read only never reaches the gate, Full auto does\033[0m\n")
        req = {"threadId": "thread-1", "command": "touch x", "cwd": "/tmp"}
        CFG.PERMISSION_MODE = "read_only"
        b, _, written, asked = bridge()
        b._approval(7, "item/commandExecution/requestApproval", req)
        check(not asked and written[-1] == {"id": 7, "result": {"decision": "decline"}},
              "Read only: a stray approval is declined without asking the gate")
        CFG.PERMISSION_MODE = "full_auto"
        b, _, written, asked = bridge()
        b._approval(8, "item/commandExecution/requestApproval", req)
        check(asked == [("8:0", "Bash")] and not written,
              "Full auto: the approval reaches the gate (never auto-accepted)")

        print("\n\033[1mworkers and no-tools bridges\033[0m\n")
        CFG.PERMISSION_MODE = "full_auto"
        b, sent, _, _ = bridge("vori")
        check(b._thread_params()["sandbox"] == "workspace-write"
              and turn_params(b, sent)["sandboxPolicy"] == {"type": "workspaceWrite"},
              "a gated write worker really gets write access (the Addendum)")
        b, sent, _, _ = bridge("read_only")
        check(b._thread_params()["sandbox"] == "read-only"
              and turn_params(b, sent)["approvalPolicy"] == "never",
              "a worker whose effective mode is Read only gets readOnly + never")
        b, sent, _, _ = bridge(disallow_tools=True)
        check(b._thread_params()["approvalPolicy"] == "never"
              and b._thread_params()["sandbox"] == "read-only",
              "a no-tools bridge stays readOnly + never")
    finally:
        CFG.PERMISSION_MODE = saved

    print(f"\n  {N - len(FAILS)}/{N} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
