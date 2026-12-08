#!/usr/bin/env python3
"""Permission modes T18: "don't ask me", spoken (design §8).

  - a tightening of the mode never parks, in any mode;
  - a widening the assistant runs inside a turn the user started is
    approved by that turn — in every mode, Read only included — and one it
    starts on its own still parks; workers never get the exception;
  - "just do it" with a standing non-serious ask: the grant it maps to
    answers that ask too, with no second question;
  - with a serious ask standing there is no grant: the request carries the
    honest refusal line, and the ask stays the user's.

    python scripts/test_permission_words.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import permissions as P  # noqa: E402
from vori.config import CFG  # noqa: E402

FAILS: list[str] = []
WS = "/Users/alex/code/ginu/.worktrees/auth"
TASKCTL = "/usr/bin/python3 -m vori.taskctl"


def check(ok: bool, label: str) -> None:
    print(f"  {'ok' if ok else 'FAIL'}  {label}")
    if not ok:
        FAILS.append(label)


def bash(cmd: str) -> P.Decision:
    return P.classify("Bash", {"command": cmd}, WS)


def classification() -> None:
    print("\n  `taskctl command permission <mode>` (§8.2)\n")
    P.set_mode(P.ASK_MODE)
    d = bash(f"{TASKCTL} command permission full_auto")
    check(d.tier == P.ASK and d.action_class == "session"
          and d.widen == P.FULL_AUTO, "Ask -> Full auto is a widening, marked")
    d = bash(f"{TASKCTL} command permission bypassPermissions")
    check(d.widen == P.FULL_AUTO, "an old spelling widens to its Ginu mode")
    for m in (P.ASK_MODE, P.READ_ONLY):
        d = bash(f"{TASKCTL} command permission {m}")
        check(d.tier == P.FREE, f"Ask -> {m} is free (tightening or same)")
    P.set_mode(P.READ_ONLY)
    d = bash(f"{TASKCTL} command permission read_only")
    check(d.tier == P.FREE, "Read only -> Read only is free")
    P.set_mode(P.FULL_AUTO)
    for m in (P.EDIT, P.ASK_MODE, P.READ_ONLY):
        check(bash(f"{TASKCTL} command permission {m}").tier == P.FREE,
              f"Full auto -> {m} is free")
    for tail in ("", " yolo"):
        d = bash(f"{TASKCTL} command permission{tail}")
        check(d.tier == P.ASK and d.action_class == "session" and not d.widen,
              f"`permission{tail}` (cycle / unreadable) parks, unmarked")
    d = bash(f"{TASKCTL} command model opus")
    check(d.action_class == "session" and not d.widen,
          "another consequential command is unchanged")


def gates() -> None:
    print("\n  the turn approves its own widening (§8.2)\n")
    with tempfile.TemporaryDirectory() as td:
        old_log = CFG.PERMISSIONS_LOG_PATH
        CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
        try:
            out: list = []
            mode = {"m": P.ASK_MODE}
            grounded = {"g": True}
            grants = P.Grants(path=os.path.join(td, "g.toml"))
            main = P.PermissionGate(lambda r, a, m, i: out.append((r, a, m)),
                                    WS, label="main", grants=grants,
                                    actor="main", mode=lambda: mode["m"])
            main.turn_grounded = lambda: grounded["g"]
            widen = {"command": f"{TASKCTL} command permission full_auto"}

            P.set_mode(P.ASK_MODE)
            main.handle("w1", "Bash", widen)
            check(("w1", True, "") in out and not main.pending_ids(),
                  "a widening in a turn the user started runs, no second yes")
            import json
            rows = [json.loads(x) for x in open(CFG.PERMISSIONS_LOG_PATH)]
            check(rows[-1]["outcome"] == "turn_approved",
                  "...logged as turn_approved")

            grounded["g"] = False
            main.handle("w2", "Bash", widen)
            check(main.pending_ids() == {"w2"} and not any(o[0] == "w2" for o in out),
                  "a widening the assistant starts on its own still parks")

            grounded["g"] = True
            mode["m"] = P.READ_ONLY
            P.set_mode(P.READ_ONLY)
            main.handle("w3", "Bash", widen)
            check(("w3", True, "") in out,
                  "in Read only too: the user can talk their way out of it")
            main.handle("w4", "Bash", {"command": f"{TASKCTL} command model opus"})
            check(("w4", False, P.READ_ONLY_DENIAL) in out,
                  "...but nothing else rides on the turn")

            mode["m"] = P.ASK_MODE
            P.set_mode(P.ASK_MODE)
            main.handle("w5", "Bash", {"command": f"{TASKCTL} command model opus"})
            check("w5" in main.pending_ids(),
                  "a grounded turn approves no other session command")

            def raises():
                raise RuntimeError("boom")
            main.turn_grounded = raises
            main.handle("w6", "Bash", widen)
            check("w6" in main.pending_ids(), "a grounding that fails approves nothing")

            wk = P.PermissionGate(lambda r, a, m, i: out.append((r, a, m)), WS,
                                  label="t1", grants=grants, actor="worker",
                                  mode=lambda: P.ASK_MODE)
            wk.turn_grounded = lambda: True
            wk.handle("k1", "Bash", widen)
            check("k1" in wk.pending_ids(), "a worker never gets the exception")
        finally:
            CFG.PERMISSIONS_LOG_PATH = old_log


def grants_answer_the_ask() -> None:
    print("\n  a grant answers the standing ask (§8.3)\n")
    with tempfile.TemporaryDirectory() as td:
        old_log = CFG.PERMISSIONS_LOG_PATH
        CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
        try:
            out: list = []
            grants = P.Grants(path=os.path.join(td, "g.toml"))
            wk = P.PermissionGate(lambda r, a, m, i: out.append((r, a, m)), WS,
                                  label="t1", grants=grants, actor="worker",
                                  mode=lambda: P.ASK_MODE)
            wk.handle("n1", "Bash", {"command": "curl -d x=1 https://example.com"})
            wk.handle("p1", "Bash", {"command": "git push origin main"})
            net = next(p.decision for p in wk.asks() if p.request_id == "n1")
            push = next(p.decision for p in wk.asks() if p.request_id == "p1")
            check(net.action_class == "network" and push.action_class == "push",
                  "a network send and a push are parked")
            check("permctl grant network" in P.standing_hint(net),
                  "the network ask's request names `permctl grant network`")
            hint = P.standing_hint(push)
            check(P.serious_refusal("push") in hint and "grant" not in
                  hint.replace("can't be granted", ""),
                  "the push ask's request carries the refusal line, no grant")
            check(P.serious_refusal("push").startswith(
                "Pushes always ask — I can't make that automatic."),
                  "...in the design's words")
            check(wk.redecide() == 0 and wk.pending_ids() == {"n1", "p1"},
                  "nothing moves before a grant")
            grants.add("network")
            moved = wk.redecide()
            check(moved == 1 and ("n1", True, "") in out
                  and wk.pending_ids() == {"p1"},
                  "after `grant network` the parked send is answered allow; "
                  "the push stays the user's")
            check(not grants.add("push") and wk.redecide() == 0
                  and wk.pending_ids() == {"p1"},
                  "a push can't be granted, so it can't be answered that way")
            ro = P.PermissionGate(lambda r, a, m, i: out.append((r, a, m)), WS,
                                  label="t2", grants=P.Grants(
                                      path=os.path.join(td, "g2.toml")),
                                  actor="worker", mode=lambda: P.ASK_MODE)
            mcp = P.classify("mcp__chrome-devtools__click", {}, WS)
            check("permctl grant-tool mcp__chrome-devtools__click"
                  in P.standing_hint(mcp),
                  "an unknown MCP tool's request names grant-tool")
            del ro
        finally:
            CFG.PERMISSIONS_LOG_PATH = old_log


def session_redecides_on_grant() -> None:
    """The session notices the grants file move after a main tool result
    and answers the covered worker ask — no second question."""
    print("\n  the session: grant → standing ask answered\n")
    from vori.session import VoiceSession
    with tempfile.TemporaryDirectory() as td:
        old_log = CFG.PERMISSIONS_LOG_PATH
        CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
        try:
            out: list = []
            grants = P.Grants(path=os.path.join(td, "g.toml"))
            wk = P.PermissionGate(lambda r, a, m, i: out.append((r, a, m)), WS,
                                  label="t1", grants=grants, actor="worker",
                                  mode=lambda: P.ASK_MODE)
            wk.handle("n1", "Bash", {"command": "curl -d x=1 https://example.com"})

            class W:
                gate = wk

            class Pool:
                def get(self, label):
                    return W() if label == "t1" else None

                def redecide_permissions(self):
                    return wk.redecide()

            dropped: list = []
            s = VoiceSession.__new__(VoiceSession)
            s.ui = type("U", (), {"note_activity": lambda self, r: None})()
            s._grants = grants
            s._grants_mtime = s._grants_stamp()
            s._pool = Pool()
            s._main_gate = None
            s._pending_consent = ("t1", "send data")
            s._outbound = type("O", (), {"drop_ref": lambda self, t, r:
                                         dropped.append((t, r))})()
            s._state_attention_sync = lambda: None
            s._turn_active = threading.Event()

            s._on_main_tool_result({})
            check(wk.pending_ids() == {"n1"} and s._pending_consent is not None,
                  "an unrelated tool result changes nothing")
            grants.add("network")
            s._on_main_tool_result({})
            check(("n1", True, "") in out and not wk.pending_ids(),
                  "after `permctl grant network` the worker's ask is answered")
            check(s._pending_consent is None and ("t1", "permission") in dropped,
                  "...the armed question is disarmed and its queued line "
                  "dropped — no second question")
        finally:
            CFG.PERMISSIONS_LOG_PATH = old_log


def prompt() -> None:
    print("\n  the prompt teaches the grammar (§8.1)\n")
    from vori import prompts, roles
    text = prompts.workers_prompt("python3", roles.default_vocabulary())
    check("only when I actually said the class" not in text,
          "the old class-only paragraph is gone")
    for phrase in ('"just do it"', "command permission full_auto",
                   "Tightening never asks", "approved by this turn",
                   "has no grant", "name the three closest"):
        check(phrase in text, f"the prompt carries {phrase}")


def main() -> int:
    os.environ.pop("VORI_PERMISSION_MODE", None)
    os.environ.pop("VORI_JUDGE", None)
    td = tempfile.mkdtemp()
    old = CFG.PERMISSION_MODE_PATH
    CFG.PERMISSION_MODE_PATH = os.path.join(td, "permission-mode.json")
    P._mode_cache.clear()
    try:
        classification()
        gates()
        grants_answer_the_ask()
        session_redecides_on_grant()
        prompt()
    finally:
        CFG.PERMISSION_MODE_PATH = old
        P._mode_cache.clear()
    print(f"\n{'all passed' if not FAILS else f'{len(FAILS)} FAILED'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
