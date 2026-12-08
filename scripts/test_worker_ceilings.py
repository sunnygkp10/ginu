#!/usr/bin/env python3
"""T9 (permission-modes design §3): worker ceilings per role, the effective
mode (never wider than the user's), A15 (a read-only role stays read-only in
a Full auto session), a live worker following a switch, and `checking`.

    python scripts/test_worker_ceilings.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from vori import permissions as P, roles, tasks, workers  # noqa: E402
from vori.config import CFG  # noqa: E402

FAILS: list[str] = []
N = 0


def check(ok: bool, what: str) -> None:
    global N
    N += 1
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {what}")
    if not ok:
        FAILS.append(what)


def role(tier, mandate, ceiling=""):
    return roles.Role(word="r", slot="", tier=tier, mandate=mandate, work="",
                      brief="", spoken="", ceiling=ceiling)


def main() -> int:
    td = tempfile.mkdtemp()
    os.environ.pop("VORI_PERMISSION_MODE", None)
    CFG.PERMISSION_MODE_PATH = os.path.join(td, "mode.json")
    CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
    CFG.PERMISSIONS_GRANTS_PATH = os.path.join(td, "g.toml")
    P._mode_cache.clear()
    from vori import models

    print("\n\033[1mceilings default by mandate, and min by rank\033[0m\n")
    tiers = (models.LIGHT, models.STANDARD, models.DEEP)
    mandates = (roles.CODE, roles.TESTS, roles.READ_ONLY)
    for t in tiers:
        for m in mandates:
            r = role(t, m)
            want_ceiling = P.READ_ONLY if m == roles.READ_ONLY else P.FULL_AUTO
            ok = roles.ceiling_of(r) == want_ceiling
            for user in P.MODES:
                eff = roles.effective_mode(user, r)
                ok = ok and P.RANK[eff] <= P.RANK[user]
                if m != roles.READ_ONLY:
                    ok = ok and eff == user     # ceiling full_auto: user is the limit
            check(ok, f"{t} x {m}: ceiling {want_ceiling}, never wider than "
                      f"the user in any mode")
    for user in P.MODES:
        for ceil in P.MODES:
            r = role(models.STANDARD, roles.CODE, ceil)
            want = user if P.RANK[user] <= P.RANK[ceil] else ceil
            if roles.effective_mode(user, r) != want:
                check(False, f"min({user}, {ceil}) should be {want}")
                break
        else:
            continue
        break
    else:
        check(True, "an explicit ceiling gives min(user, ceiling) for all 16 pairs")
    check(roles.effective_mode("full_auto", None) == "full_auto",
          "no role: the user's mode")

    print("\n\033[1muser agents store a ceiling\033[0m\n")
    row = {"slug": "artlead", "name": "art lead", "tier": "standard",
           "mandate": "code", "ceiling": "edit"}
    r = roles._user_role(row)
    check(r is not None and r.ceiling == "edit" and roles.ceiling_of(r) == "edit",
          "an agent row's ceiling is read")
    check(roles._user_role(dict(row, ceiling="yolo")).ceiling == "",
          "a ceiling that is not a mode is ignored (mandate default), not guessed")
    check(roles.effective_mode("full_auto", r) == "edit",
          "a Full auto session runs an Edit-ceiling agent at Edit automatically")

    print("\n\033[1mA15: a read-only role stays read-only under Full auto\033[0m\n")
    out: list = []
    ws = tempfile.mkdtemp()
    ro = role(models.DEEP, roles.READ_ONLY)
    P.set_mode("full_auto")
    gate = P.PermissionGate(lambda rid, a, m, i: out.append((rid, a)), ws,
                            label="diag", read_only=True, actor="worker",
                            mode=lambda: roles.effective_mode(P.current_mode(), ro))
    gate.handle("e1", "Edit", {"file_path": "src/app.py"})
    check(out[-1] == ("e1", False), "a source edit is refused (the mandate)")
    gate.handle("e2", "Write", {"file_path": "notes/finding.md"})
    check(out[-1] == ("e2", True),
          "...while its own note is written — the role keeps its job (§3.2)")
    P.set_mode("read_only")
    gate.handle("e3", "Write", {"file_path": "notes/finding.md"})
    check(out[-1] == ("e3", False),
          "and in a Read only session not even the note is written")

    print("\n\033[1ma live worker follows a switch\033[0m\n")
    import lane_repo
    from vori import tasklog
    from vori.state import runtime as state_runtime
    CFG.INCOGNITO = True
    CFG.WORKER_WORKTREES = False
    tasklog.PATH = os.path.join(td, "task-log.jsonl")
    saved_bridge, saved_auth = workers.bridge_for, workers.auth_refusal
    built: list = []

    class Bridge:
        def __init__(self, **kw):
            built.append(self)
            self._permission_mode = kw.get("permission_mode")
            self.switched: list = []
            self.alive, self.session_id = True, None
            self._never = threading.Event()

        def start(self): pass
        def send(self, text): pass
        def interrupt(self): pass
        def stop(self): self.alive = False; self._never.set()
        def respond_permission(self, *a): pass

        def set_permission_mode(self, mode, on_result=None):
            self.switched.append(mode)
            return True

        def wait_for_turn(self, timeout=0, turn=None):
            self._never.wait(30)

    workers.bridge_for = lambda **kw: Bridge(**kw)
    workers.auth_refusal = lambda platform: ""
    try:
        state_runtime.reset()
        pool = workers.WorkerPool(on_event=lambda *a: None,
                                  store=tasks.TaskStore(root=tempfile.mkdtemp()))
        lane_repo.bind(pool)
        P.set_mode("full_auto")
        ok, why = pool.spawn("lane1", "build it", platform="claude")
        w = pool.get("lane1")
        check(ok and w is not None and w.gate is not None
              and built[-1]._permission_mode == "full_auto",
              "spawned gated, under its effective mode (not 'vori')")
        check(w.gate.mode() == "full_auto" and w.gate.actor == "worker",
              "the gate reads the effective mode")
        P.set_mode("ask")
        check(w.gate.mode() == "ask", "a switch reaches the gate with no call")
        P.set_mode("read_only")
        pool.redecide_permissions()
        check(built[-1]._permission_mode == "read_only"
              and built[-1].switched == ["plan"],
              "into Read only: the live engine is switched to plan in place")
        P.set_mode("edit")
        pool.redecide_permissions()
        check(built[-1].switched == ["plan", "default"],
              "...and back to default on the way out")
        w.rec.status = tasks.RUNNING
        w.rec.checking = "write outside the workspace: ~/x"
        pool.store.save(w.rec)
        view = pool.query("lane1", reconcile=False) or {}
        check(view.get("checking") == "write outside the workspace: ~/x"
              and workers._record_view(w.rec, [])["checking"]
              == "write outside the workspace: ~/x",
              "the task view and the agents slice show what Ginu is checking")
        check("checking" in workers.TASK_ROW_FIELDS,
              "...and the board card row carries it")
        w.rec.status = tasks.BLOCKED
        pool.store.save(w.rec)
        view = pool.query("lane1", reconcile=False) or {}
        check("checking" not in view, "checking is a RUNNING sub-state only")
        for x in list(pool.workers.values()):
            try:
                x.bridge.stop()
            except Exception:
                pass
    finally:
        workers.bridge_for, workers.auth_refusal = saved_bridge, saved_auth
        P._mode_cache.clear()

    print(f"\n  {N - len(FAILS)}/{N} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
