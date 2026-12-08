"""state/7 — the permissions writer: asks, answers, grants, one class table.

    python scripts/test_state_permissions.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori import permctl, permissions  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.bus import MILESTONE  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe permissions writer (state/7)\033[0m\n")

    # one table everywhere
    check(permctl.CLASSES is permissions.GRANTABLE,
          "permctl and permissions share one class table (object identity)")
    check(permissions.NON_GRANTABLE.isdisjoint(permissions.GRANTABLE),
          "mandate/unknown/read are not grantable")

    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_STORE = True
        CFG.PERMISSIONS_GRANTS_PATH = os.path.join(td, "grants.toml")
        CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
        runtime.reset()
        events = []
        rt = runtime.get()
        sub = rt.bus.subscribe("test", {MILESTONE}, events.append)
        try:
            responses = []
            gate = permissions.PermissionGate(
                respond=lambda rid, allow, msg, inp:
                    responses.append((rid, allow, msg)),
                workspace=td, label="auth-refactor",
                on_notify=lambda d: None, on_ask=lambda d: None,
            )

            # an ASK-tier call parks and lands in the slice
            gate.handle("req_7", "Bash", {"command": "git push origin main"})
            sub.drain()
            data, _ = rt.snapshot("permissions")
            check(len(data["pending"]) == 1
                  and data["pending"][0]["action_class"] == "push"
                  and data["pending"][0]["agent"] == "auth-refactor"
                  and data["pending"][0]["restorable"] is False,
                  "an ask lands in the slice with its class, agent, and "
                  "restorable: false")
            check(any(e.kind == "permission_ask" for e in events),
                  "…published as the urgent-class permission_ask")

            # answering clears it
            gate.resolve(True, "yes")
            sub.drain()
            data, _ = rt.snapshot("permissions")
            check(data["pending"] == [], "answering clears the slice entry")
            check(any(e.kind == "permission_answered"
                      and e.payload.get("allow") for e in events),
                  "…published as permission_answered")
            check(responses and responses[-1][1] is True,
                  "and the CLI got its allow")

            # grants: file and slice agree; non-grantable refused
            g = permissions.Grants()
            check(g.add("shell") is True and g.add("mandate") is False,
                  "grants accept 'shell', refuse 'mandate'")
            sub.drain()
            data, _ = rt.snapshot("permissions")
            check(data["standing_grants"] == ["shell"] == g.active(),
                  "the slice and the TOML agree")
            g.remove("shell")
            sub.drain()
            data, _ = rt.snapshot("permissions")
            check(data["standing_grants"] == [] and g.active() == [],
                  "revoke reaches both too")

            # mode changes route through note_mode
            permissions.note_mode("acceptEdits")
            sub.drain()
            data, _ = rt.snapshot("permissions")
            check(data["mode"] == "acceptEdits"
                  and any(e.kind == "permission_mode" for e in events),
                  "note_mode updates the slice and publishes")
            n_switch = mode_switch(rt, sub)
            n_switch += ring_and_verb(rt, sub)
        finally:
            CFG.STATE_STORE = False
            runtime.reset()

    n_argv = claude_argv()
    n = 11 + n_switch + n_argv
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


def mode_switch(rt, sub) -> int:
    """T5: switching the Ginu mode restarts nothing (except into or out of
    Read only), lands on the slice and the mode file, and re-decides parked
    asks instead of denying them."""
    import threading
    from vori import ui as vui
    from vori.session import VoiceSession
    print("\n\033[1mswitching the permission mode (T5)\033[0m\n")
    td = tempfile.mkdtemp()
    os.environ.pop("VORI_PERMISSION_MODE", None)
    CFG.PERMISSION_MODE_PATH = os.path.join(td, "permission-mode.json")
    permissions._mode_cache.clear()
    permissions.set_mode("ask")
    CFG.PERMISSION_MODE = "ask"

    class Bridge:
        restarts = 0
        session_id = None
        answers: list = []

        def restart(self, resume=True):
            Bridge.restarts += 1

        def respond_permission(self, rid, allow, msg="", inp=None):
            Bridge.answers.append((rid, allow))

    class Pool:
        calls = 0

        def redecide_permissions(self):
            Pool.calls += 1
            return 0

    lines: list = []
    s = VoiceSession.__new__(VoiceSession)
    s.ui = type("U", (), {"event": lambda self, kind, text, lvl=None:
                          lines.append(text)})()
    s.bridge = Bridge()
    s._pool = Pool()
    s._main_gate = None
    s._grants = permissions.Grants()
    s._pending_consent = None
    s._pending_restart = None
    s._state_session = None
    s._turn_active = threading.Event()
    s._state_attention_sync = lambda: None
    s._on_main_permission_ask = lambda d: None
    gate = s._ensure_main_gate()
    check(gate.actor == "main", "the main gate is built as actor=main")
    gate.handle("x1", "Write", {"file_path": "/Users/nobody/out/x.txt"})
    check(gate.pending_ids() == {"x1"}, "Ask: an outside write is parked")

    s._set_permission("full_auto")
    sub.drain()
    data, _ = rt.snapshot("permissions")
    n = 2
    checks = [
        (Bridge.restarts == 0, "Ask -> Full auto restarts nothing"),
        (CFG.PERMISSION_MODE == "full_auto" and data["mode"] == "full_auto",
         "...the slice shows the new mode"),
        (permissions.current_mode() == "full_auto",
         "...the mode file holds it"),
        (("x1", True) in Bridge.answers and not gate.pending_ids(),
         "...the parked outside write is re-decided and allowed, not denied"),
        (Pool.calls == 1, "...and every worker's parked asks are re-decided"),
        (lines and lines[-1].strip().startswith("Full auto."),
         "...and it is said back in one line"),
    ]
    for ok, what in checks:
        check(ok, what)
    n += len(checks)

    s._set_permission("acceptEdits")
    check(CFG.PERMISSION_MODE == "edit" and Bridge.restarts == 0
          and "is now `edit`" in lines[-1],
          "an old spelling still works and the new name is said back")
    s._set_permission("read_only")
    check(Bridge.restarts == 1, "into Read only reaches the engine (one respawn)")
    s._turn_active.set()
    s._set_permission("ask")
    check(Bridge.restarts == 1 and s._pending_restart == ("permission", "ask"),
          "...out of Read only mid-turn waits for the turn to end")
    s._turn_active.clear()
    before = CFG.PERMISSION_MODE
    s._set_permission("yolo")
    check(CFG.PERMISSION_MODE == before and "no permission mode" in lines[-1],
          "a name that is not a mode changes nothing and says so")
    check(s.PERMISSION_CYCLE == ["read_only", "ask", "edit", "full_auto"],
          "the cycle is the four modes in rank order")
    permissions._mode_cache.clear()
    return n + 5


def ring_and_verb(rt, sub) -> int:
    """T13: the activity ring, the serious list, per-engine modes, the
    engine, and `taskctl permissions log`."""
    import contextlib
    import io
    import json
    from vori import taskctl
    print("\n\033[1mthe permissions slice for Settings (T13)\033[0m\n")
    data, _ = rt.snapshot("permissions")
    n = 0
    checks = [
        (data["serious"] == list(permissions.SERIOUS),
         "the slice carries the serious list, from the one constant"),
        (data["modes"]["gemini"]["ask"] == {
            "available": False, "reason": permissions.GEMINI_REASON}
         and data["modes"]["claude"]["ask"]["available"]
         and all(data["modes"]["codex"][m]["available"] for m in permissions.MODES),
         "...and which modes each engine can honour, with the reason"),
        (data["mode_labels"]["edit"] == "Edit automatically"
         and data["mode_descriptions"]["read_only"]
         == "Looks and answers. Changes nothing.",
         "...and each mode's label and one line"),
    ]
    permissions.note_engine("codex")
    sub.drain()
    data, _ = rt.snapshot("permissions")
    checks.append((data["engine"] == "codex", "the main engine is noted"))
    out: list = []
    g = permissions.PermissionGate(lambda *a: out.append(a),
                                   tempfile.mkdtemp(), label="ringer",
                                   actor="worker", mode=lambda: "ask")
    before = len(data["recent"])
    g.handle("f1", "Read", {"file_path": "x"})
    for i in range(3):
        g.handle(f"a{i}", "Bash", {"command": f"git push origin b{i}"})
    sub.drain()
    data, _ = rt.snapshot("permissions")
    recent = data["recent"]
    checks += [
        (len(recent) == before + 3 and all(r["outcome"] == "ask"
                                           for r in recent[-3:]),
         "asks land in the ring; a free read does not"),
        ({"mode", "actor", "verdict", "label"} <= set(recent[-1])
         and recent[-1]["label"] == "ringer" and recent[-1]["why_asked"] == "serious",
         "...each row with mode, actor, verdict and why it asked"),
    ]
    for i in range(120):
        g.handle(f"b{i}", "Bash", {"command": f"git push origin c{i}"})
    sub.drain()
    data, _ = rt.snapshot("permissions")
    checks.append((len(data["recent"]) == permissions.RING_SIZE == 100,
                   "the ring holds the last 100"))
    file_rows = permissions.recent_rows(5, label="ringer")
    checks.append((len(file_rows) == 5 and file_rows[-1]["obj"].endswith("c119"),
                   "a restart rebuilds it from the end of the log file"))
    for args, want_rc in ((["permissions", "log", "--label", "ringer",
                            "--n", "2"], 0),
                          (["permissions", "log", "--n", "x"], 2),
                          (["permissions"], 2)):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = taskctl.main(args)
        reply = json.loads(buf.getvalue())
        if want_rc == 0:
            checks.append((rc == 0 and reply["ok"] and reply["label"] == "ringer"
                           and len(reply["rows"]) == 2
                           and reply["rows"][-1]["obj"].endswith("c119")
                           and "mode" in reply,
                           "taskctl permissions log --label --n: the newest "
                           "rows as JSON, no session needed"))
        else:
            checks.append((rc == 2 and not reply["ok"] and "usage" in reply["error"],
                           f"taskctl {' '.join(args)}: refused with the usage"))
    for ok, what in checks:
        check(ok, what)
        n += 1
    return n


def claude_argv() -> int:
    """T5 + decision 0040: the Claude engine is always spawned gated."""
    from vori.cli_bridge import ClaudeBridge
    print("\n\033[1mthe Claude spawn is always gated (T5)\033[0m\n")

    def argv(mode=None, **kw):
        saved = CFG.PERMISSION_MODE
        CFG.PERMISSION_MODE = mode or "full_auto"
        try:
            return ClaudeBridge(on_text=lambda t: None, **kw)._permission_argv()
        finally:
            CFG.PERMISSION_MODE = saved

    main = argv("full_auto")
    check(main == ["--permission-mode", "default", "--permission-prompt-tool",
                   "stdio", "--disallowedTools",
                   "AskUserQuestion,EnterPlanMode"],
          "main, Full auto: default + stdio, AskUserQuestion and "
          "EnterPlanMode disallowed (0040)")
    check(argv("ask")[:4] == main[:4] and argv("edit")[:4] == main[:4],
          "Ask and Edit automatically spawn exactly the same process")
    check(argv("read_only")[:2] == ["--permission-mode", "plan"]
          and "stdio" in argv("read_only"),
          "Read only: plan, still gated")
    check("bypassPermissions" not in " ".join(argv("bypassPermissions"))
          and argv("bypassPermissions") == main,
          "an old bypassPermissions setting spawns gated, as Full auto")
    worker = argv(permission_mode="vori")
    check("--disallowedTools" not in worker and "stdio" in worker,
          "a worker is gated but keeps its own tool list")
    check(argv(disallow_tools=True) == ["--permission-mode", "default"],
          "a no-tools bridge has nothing to ask and no prompt tool")
    return 6


if __name__ == "__main__":
    sys.exit(main())
