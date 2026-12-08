"""state/13+14 — snapshotter and validate-on-restore.

    python scripts/test_state_snapshot.py
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import restore as restoremod  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.bus import Event, MILESTONE, STREAM  # noqa: E402
from vori.state.snapshot import Snapshotter  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1msnapshotter + restore (state/13, state/14)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")
        w_agents = rt.claim("agents")
        w_perm = rt.claim("permissions")
        w_att = rt.claim("attention")
        snap = Snapshotter(rt, directory=td, session_started=1787650000.0)

        # a dead pid: spawn-and-exit; an alive pid: our own
        p = subprocess.run(["true"])
        dead_pid = subprocess.Popen(["true"])
        dead_pid.wait()
        dead = dead_pid.pid
        alive = os.getpid()

        w_sess.update(lambda d: d.update(started_at=1787650000.0),
                      kind="seed")
        w_agents.update(lambda d: d["agents"].update({
            "gone": {"label": "gone", "status": "running", "pid": dead},
            "alive-one": {"label": "alive-one", "status": "blocked",
                          "pid": alive},
            "done": {"label": "done", "status": "finished", "pid": dead},
        }), kind="agent_update")
        w_perm.update(lambda d: d["pending"].append(
            {"agent": "alive-one", "obj": "push to origin main",
             "restorable": False}), kind="permission_ask")
        w_att.update(lambda d: d.update(queue=[
            {"text": "open loop", "priority": 90, "tag": "alive-one",
             "ref": "permission", "expires_at": None},
            {"text": "stale report", "priority": 12, "tag": "done",
             "ref": "", "expires_at": time.time() - 10},
        ]), kind="attention_changed")

        # milestone storm → bounded writes
        for i in range(30):
            w_sess.update(lambda d: d.update(duration_s=i), kind="tick")
        rt.bus.publish(Event("line", STREAM, "conversation", {"text": "x"}))
        time.sleep(0.8)
        snap.flush()

        files = sorted(os.listdir(td))
        check("manifest.json" in files and "session.json" in files
              and "agents.json" in files,
              f"slices land as files ({len(files)} written)")
        sess = json.load(open(os.path.join(td, "session.json")))
        check("pairing" not in sess and "_version" in sess,
              "redacted fields absent, version stamped")
        conv_path = os.path.join(td, "conversation.json")
        conv = json.load(open(conv_path)) if os.path.exists(conv_path) else {}
        check(not conv.get("lines"),
              "stream content never reaches disk (no lines in the snapshot)")
        snap.stop()

        # -- restore -----------------------------------------------------------
        rep = restoremod.restore(directory=td)
        check(rep.found and rep.prior_session_started == 1787650000.0,
              "restore finds the prior session")
        check(rep.agents_dead == ["gone"] and rep.agents_running == ["alive-one"],
              "the OS decides who survived (kill -0, not inference)")
        check(rep.asks_died == [{"agent": "alive-one",
                                 "obj": "push to origin main"}],
              "a pending ask restores only as a death notice")
        check(len(rep.carried_items) == 1
              and rep.carried_items[0]["ref"] == "permission",
              "the open loop is carried; the stale report is counted dropped")
        check(rep.dropped_items == 1 and rep.has_news,
              "drops are counted, never silent")

        # corrupt + missing never error
        with open(os.path.join(td, "agents.json"), "w") as f:
            f.write("{corrupt")
        rep2 = restoremod.restore(directory=td)
        check(rep2.found and rep2.agents_dead == [],
              "a corrupt slice restores to nothing, not an error")
    rep3 = restoremod.restore(directory=tempfile.mkdtemp())
    check(rep3.found is False and not rep3.has_news,
          "no prior state at all is a clean empty report")

    CFG.STATE_STORE = False
    runtime.reset()
    n = 10
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
