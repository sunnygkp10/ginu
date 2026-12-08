#!/usr/bin/env python3
"""T6 (permission-modes design §1.5, decision 0040): into or out of Read only,
the Claude engine switches in place with one `set_permission_mode` control
request — no respawn — and falls back to a respawn only when the CLI cannot
take it.

    python scripts/test_claude_mode_switch.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import permissions  # noqa: E402
from vori.cli_bridge import ClaudeBridge  # noqa: E402
from vori.codex_bridge import CodexBridge  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

FAILS: list[str] = []
N = 0


def check(ok: bool, what: str) -> None:
    global N
    N += 1
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {what}")
    if not ok:
        FAILS.append(what)


class Stdin:
    def __init__(self):
        self.lines: list[str] = []

    def write(self, s):
        self.lines.extend(x for x in s.split("\n") if x)

    def flush(self):
        pass


class Proc:
    def __init__(self, alive=True):
        self.stdin = Stdin()
        self._alive = alive

    def poll(self):
        return None if self._alive else 1


def bridge(alive=True) -> ClaudeBridge:
    b = ClaudeBridge(on_text=lambda t: None)
    b.proc = Proc(alive)
    b.restarts = 0

    def restart(resume=True):
        b.restarts += 1
    b.restart = restart
    return b


def session(b):
    lines: list = []
    s = VoiceSession.__new__(VoiceSession)
    s.ui = type("U", (), {"event": lambda self, k, t, lvl=None:
                          lines.append(t)})()
    s.bridge = b
    s._pool = None
    s._main_gate = None
    s._grants = permissions.Grants(path=os.path.join(TD, "g.toml"))
    s._pending_consent = None
    s._pending_restart = None
    s._state_session = None
    s._turn_active = threading.Event()
    s._state_attention_sync = lambda: None
    s._on_main_permission_ask = lambda d: None
    return s


def wait(pred, timeout=2.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


TD = tempfile.mkdtemp()


def main() -> int:
    os.environ.pop("VORI_PERMISSION_MODE", None)
    CFG.PERMISSION_MODE_PATH = os.path.join(TD, "permission-mode.json")
    CFG.PERMISSIONS_LOG_PATH = os.path.join(TD, "log.jsonl")
    permissions._mode_cache.clear()

    print("\n\033[1mthe bridge: one control request, the exact wire shape\033[0m\n")
    b = bridge()
    got: list = []
    sent = b.set_permission_mode("plan", on_result=lambda ok, e: got.append((ok, e)))
    check(sent and [json.loads(x) for x in b.proc.stdin.lines] == [
        {"type": "control_request", "request_id": "ginu-1",
         "request": {"subtype": "set_permission_mode", "mode": "plan"}}],
        "writes exactly the request the probe verified (0040)")
    b._handle({"type": "control_response", "response": {
        "subtype": "success", "request_id": "ginu-1",
        "response": {"mode": "plan"}}})
    check(got == [(True, "")], "the success ack reaches the caller")
    b.set_permission_mode("default", on_result=lambda ok, e: got.append((ok, e)))
    b._handle({"type": "control_response", "response": {
        "subtype": "error", "request_id": "ginu-2",
        "error": "unknown subtype"}})
    check(got[-1] == (False, "unknown subtype"), "an error answer says so")
    b._handle({"type": "control_response", "response": {
        "subtype": "success", "request_id": "voice-interrupt-1"}})
    check(len(got) == 2, "an interrupt ack is not mistaken for a mode answer")
    check(not bridge(alive=False).set_permission_mode("plan"),
          "no live process: nothing sent, so the caller respawns")
    check(CodexBridge.set_permission_mode(object.__new__(CodexBridge), "plan")
          is True, "Codex needs no respawn either: the next turn carries it (T7)")

    print("\n\033[1mthe session: Read only without a respawn\033[0m\n")
    permissions.set_mode("full_auto")
    CFG.PERMISSION_MODE = "full_auto"
    b = bridge()
    s = session(b)
    s._set_permission("read_only")
    reqs = [json.loads(x) for x in b.proc.stdin.lines]
    check(b.restarts == 0 and len(reqs) == 1
          and reqs[0]["request"] == {"subtype": "set_permission_mode",
                                     "mode": "plan"},
          "Full auto -> Read only: one control request, no respawn")
    b._handle({"type": "control_response", "response": {
        "subtype": "success", "request_id": reqs[0]["request_id"],
        "response": {"mode": "plan"}}})
    check(b.restarts == 0, "...and the ack leaves the process alone")
    s._turn_active.set()
    s._set_permission("edit")
    reqs = [json.loads(x) for x in b.proc.stdin.lines]
    check(len(reqs) == 2 and reqs[1]["request"]["mode"] == "default"
          and b.restarts == 0 and s._pending_restart is None,
          "out of Read only mid-turn: sent at once, nothing deferred")
    s._turn_active.clear()

    print("\n\033[1mthe fallback\033[0m\n")
    s._set_permission("read_only")
    rid = json.loads(b.proc.stdin.lines[-1])["request_id"]
    b._handle({"type": "control_response", "response": {
        "subtype": "error", "request_id": rid, "error": "nope"}})
    check(wait(lambda: b.restarts == 1),
          "the CLI refusing the switch falls back to one respawn")
    dead = bridge(alive=False)
    s2 = session(dead)
    s2._set_permission("ask")
    check(dead.restarts == 1, "a dead process is respawned on the new mode")
    s3 = session(bridge())
    s3._set_permission("full_auto")
    check(s3.bridge.restarts == 0 and not s3.bridge.proc.stdin.lines,
          "Ask -> Full auto still sends nothing at all")

    print(f"\n  {N - len(FAILS)}/{N} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
