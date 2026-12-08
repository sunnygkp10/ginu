#!/usr/bin/env python3
"""T8 (permission-modes design §1.3, §3.3; decision 0040 §3): Gemini's
honest modes. agy cannot ask vori anything, so it runs Full auto (ungated,
and says so once) or Read only (the plain headless spawn, which denies
every write); Ask and Edit automatically are refused with the reason, and a
Gemini worker is refused below Full auto.

    python scripts/test_gemini_modes.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import cli_bridge, permissions, workers  # noqa: E402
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


def argv(mode, permission_mode=None):
    CFG.PERMISSION_MODE = mode
    b = cli_bridge.bridge_for(lambda _t: None, platform="gemini",
                              permission_mode=permission_mode)
    return b._argv()


def main() -> int:
    td = tempfile.mkdtemp()
    os.environ.pop("VORI_PERMISSION_MODE", None)
    CFG.PERMISSION_MODE_PATH = os.path.join(td, "mode.json")
    CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
    permissions._mode_cache.clear()
    saved = CFG.PERMISSION_MODE
    BYPASS = "--dangerously-skip-permissions"
    try:
        print("\n\033[1mthe spawn, per mode\033[0m\n")
        check(BYPASS in argv("full_auto"), "Full auto: the bypass flag (ungated)")
        check(BYPASS not in argv("read_only"),
              "Read only: no bypass flag — headless agy denies every write")
        for m in ("ask", "edit"):
            try:
                argv("full_auto", permission_mode=m)
                why = ""
            except permissions.ModeUnavailable as e:
                why = str(e)
            check(why == permissions.GEMINI_REASON,
                  f"a Gemini worker asked for {m} is refused with the reason")
        check(BYPASS not in argv("ask") and BYPASS not in argv("edit"),
              "the main engine on Ask/Edit falls back to Read only, never "
              "to the bypass")
        check(BYPASS in argv("bypassPermissions"),
              "an old bypassPermissions setting is Full auto")

        print("\n\033[1mwhat the rest of the app is told\033[0m\n")
        for m, want in (("ask", True), ("edit", True), ("full_auto", False),
                        ("read_only", False)):
            check(bool(permissions.mode_unavailable("gemini", m)) == want,
                  f"gemini {m}: {'unavailable' if want else 'available'}")
        check(not any(permissions.mode_unavailable(p, m)
                      for p in ("claude", "codex") for m in permissions.MODES),
              "Claude and Codex offer all four modes")
        for m, refused in (("ask", True), ("edit", True), ("full_auto", False),
                           ("read_only", False)):
            permissions.set_mode(m)
            r = workers.mode_refusal("gemini")
            check(bool(r) == refused and (not r or "Gemini" in r),
                  f"spawn on {m}: {'refused, with the reason' if refused else 'allowed'}")
        permissions.set_mode("ask")
        check(workers.mode_refusal("claude") == "",
              "a Claude worker is never refused for the mode")

        print("\n\033[1mWorkerPool.spawn refuses a Gemini task below Full auto\033[0m\n")
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import lane_repo
        from vori import tasks, tasklog
        from vori.state import runtime as state_runtime
        CFG.INCOGNITO = True
        CFG.WORKER_WORKTREES = False
        tasklog.PATH = os.path.join(td, "task-log.jsonl")
        saved_bridge, saved_auth = workers.bridge_for, workers.auth_refusal
        built: list = []

        class Bridge:
            def __init__(self, **kw):
                built.append(kw)
                self.alive, self.session_id = True, None
                self._never = threading.Event()

            def start(self): pass
            def send(self, text): pass
            def interrupt(self): pass
            def stop(self): self.alive = False; self._never.set()

            def wait_for_turn(self, timeout=0, turn=None):
                self._never.wait(30)

        workers.bridge_for = lambda **kw: Bridge(**kw)
        workers.auth_refusal = lambda platform: ""
        try:
            state_runtime.reset()
            pool = workers.WorkerPool(on_event=lambda *a: None,
                                      store=tasks.TaskStore(root=tempfile.mkdtemp()))
            lane_repo.bind(pool)
            permissions.set_mode("edit")
            ok, why = pool.spawn("gem1", "draw it", platform="gemini")
            check(not ok and "Gemini" in why and not built,
                  "Edit automatically: refused with the reason, nothing built")
            permissions.set_mode("full_auto")
            ok, why = pool.spawn("gem2", "draw it", platform="gemini")
            check(ok and built and built[-1].get("permission_mode") == "full_auto",
                  "Full auto: spawned, under full_auto rather than 'vori'")
            for w in list(pool.workers.values()):
                try:
                    w.bridge.stop()
                except Exception:
                    pass
        finally:
            workers.bridge_for, workers.auth_refusal = saved_bridge, saved_auth

        print("\n\033[1mungated is logged, and said once\033[0m\n")
        permissions.set_mode("full_auto")
        permissions._ungated_noted.clear()
        events: list = []
        stub = type("W", (), {})()
        stub.rec = type("R", (), {"label": "artpass"})()
        stub.gate = object()
        stub.effective_mode = lambda: permissions.current_mode()
        stub.on_event = lambda kind, rec, detail: events.append((kind, detail))
        m1 = workers.Worker._bridge_permission_mode(stub, "gemini")
        m2 = workers.Worker._bridge_permission_mode(stub, "gemini")
        check(m1 == m2 == "full_auto",
              "a Gemini worker spawns under the user's mode, not 'vori'")
        check(events == [("permission_ungated", permissions.UNGATED_LINE)],
              "the ungated line is raised once, not per task")
        rows = [json.loads(x) for x in open(CFG.PERMISSIONS_LOG_PATH)]
        check(len([r for r in rows if r["outcome"] == "ungated"
                   and r["engine"] == "gemini" and r["label"] == "artpass"]) == 2,
              "...while every ungated spawn gets its own log row")
        check(workers.Worker._bridge_permission_mode(stub, "claude") == "full_auto",
              "a Claude worker spawns under its effective mode (gated, T9)")

        print("\n\033[1mthe session refuses what Gemini can't do\033[0m\n")
        lines: list = []
        s = VoiceSession.__new__(VoiceSession)
        s.ui = type("U", (), {"event": lambda self, k, t, lvl=None:
                              lines.append(t)})()
        s.bridge = type("B", (), {"platform": "gemini", "restarts": 0,
                                  "session_id": None,
                                  "set_permission_mode": lambda self, *a, **k: False,
                                  "restart": lambda self, resume=True: None})()
        s._pool = None
        s._main_gate = None
        s._pending_consent = None
        s._pending_restart = None
        s._state_session = None
        s._turn_active = threading.Event()
        s._state_attention_sync = lambda: None
        CFG.PERMISSION_MODE = "full_auto"
        s._set_permission("ask")
        check(CFG.PERMISSION_MODE == "full_auto"
              and permissions.current_mode() == "full_auto"
              and "Gemini can't ask yet" in lines[-1],
              "switching a Gemini session to Ask is refused, with the reason")
        s._set_permission("read_only")
        check(CFG.PERMISSION_MODE == "read_only",
              "...and Read only is allowed")
    finally:
        CFG.PERMISSION_MODE = saved
        permissions._mode_cache.clear()

    print(f"\n  {N - len(FAILS)}/{N} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
