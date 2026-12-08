"""T15 — file separation between the main brain and VS Code tabs, and
between tabs (vscode design §4.3, §12.3).

Every verdict below comes off a real `/lease-check` on a real `StateServer`
socket, the door the PreToolUse hook knocks on — never a call into the table
directly — and the tabs are real `IdeWorker`s whose touch set is fed through
the bridge's own `on_tool_use` callback. One test also runs the hook script
itself as a subprocess, the way the CLI does.

Run:  python scripts/test_ide_file_separation.py   (or pytest)
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import checkout_guard, clock, tasks, workers  # noqa: E402
from vori.state import lease_hook  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ide_worker import FakeBridge, FakeTurn, _wait, env_ctx  # noqa: E402

HOLD = CFG.IDE_TOUCH_HOLD_S      # ten minutes, the design's number


class FakeClock:
    def __init__(self):
        self.t = clock.now()

    def __call__(self):
        return self.t


@contextlib.contextmanager
def rig():
    """A pool with two tabs on one folder, the tab table wired to a real
    state server, and a clock the test moves."""
    with env_ctx() as (pool, folder, mp, _events):
        fake = FakeClock()
        mp.setattr(clock, "now", fake)
        # a fresh tab table per test, built exactly as the module builds it
        mp.setattr(workers, "ide_leases", workers.LeaseTable(
            on_expire=workers._ide_lease_expired, timeout_s=HOLD,
            deny_reason=workers._ide_deny_reason))
        with tempfile.TemporaryDirectory() as web:
            with open(os.path.join(web, "index.html"), "w") as f:
                f.write("<title>vori</title>")
            srv = StateServer(runtime.Runtime(), Relay(runtime.Runtime()),
                              port=0, web_root=web)
            srv.ide_leases = workers.ide_leases
            srv.merge_check = pool.merge_refusal
            try:
                ok, a = pool.spawn_ide("vscode-proj-1", folder, "fix the parser",
                                       title="parser fix")
                assert ok, a
                ok, b = pool.spawn_ide("vscode-proj-2", folder, "write the migration",
                                       title="migration")
                assert ok, b
                yield type("Rig", (), dict(
                    pool=pool, folder=folder, port=srv.port, clock=fake,
                    a=pool.get(a), b=pool.get(b), mp=mp))
            finally:
                srv.stop()


def ask(port, **q) -> dict:
    url = f"http://127.0.0.1:{port}/lease-check?{urllib.parse.urlencode(q)}"
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.load(r)


def edit(w, path):
    """What the CLI's stream does before the write: the tool call."""
    w.bridge.kw["on_tool_use"]("Edit", {"file_path": path,
                                        "old_string": "a", "new_string": "b"})


def end_turn(w, text="done"):
    w.bridge.turn = FakeTurn(text)
    assert _wait(lambda: w.rec.status == tasks.IDLE), w.rec.status


def test_main_brain_on_a_touched_path_is_denied_with_the_forward():
    with rig() as r:
        target = os.path.join(r.folder, "src", "parse.ts")
        edit(r.a, target)
        v = ask(r.port, path=target, lease="")
        assert v["allow"] is False, v
        assert v["reason"] == (
            "VS Code is editing this file. Forward the change with "
            "`taskctl send vscode-proj-1 …` and tell the user you did."), v
        # the touch set is on the wire as the lease, nothing more
        assert r.a.touching == [os.path.realpath(target)]
        # a Read is not a touch
        r.b.bridge.kw["on_tool_use"]("Read", {"file_path": os.path.join(
            r.folder, "README.md")})
        assert ask(r.port, path=os.path.join(r.folder, "README.md"))["allow"]


def test_tab_b_on_tab_a_path_is_denied_naming_tab_a():
    with rig() as r:
        target = os.path.join(r.folder, "src", "parse.ts")
        edit(r.a, target)
        # B's own tool call comes through first, as it would: it must NOT
        # take the path from A
        edit(r.b, target)
        assert r.b.touching == []
        v = ask(r.port, path=target, lease=r.b.lease_id)
        assert v["allow"] is False, v
        assert v["reason"] == (
            'Another VS Code chat ("parser fix") is editing this file. '
            "Forward the change with `taskctl send vscode-proj-1 …` and "
            "tell the user you did."), v
        # and the lease ids are the processes' own env, never shared
        assert FakeBridge.instances[-1].kw["env_extra"]["VORI_LEASE_ID"] \
            == r.b.lease_id != r.a.lease_id


def test_tab_a_own_lease_is_allowed():
    with rig() as r:
        target = os.path.join(r.folder, "src", "parse.ts")
        edit(r.a, target)
        assert ask(r.port, path=target, lease=r.a.lease_id) == {
            "allow": True, "reason": ""}
        # a relative path from the CLI is the same file
        rel = os.path.join(r.folder, "src", "..", "src", "parse.ts")
        assert ask(r.port, path=rel, lease="")["allow"] is False


def test_a_lane_worktree_path_is_allowed():
    with rig() as r:
        target = os.path.join(r.folder, "src", "parse.ts")
        edit(r.a, target)
        lane = tempfile.mkdtemp(prefix="worktree-")
        same_file_in_a_lane = os.path.join(lane, "src", "parse.ts")
        assert ask(r.port, path=same_file_in_a_lane, lease="") == {
            "allow": True, "reason": ""}
        # and an untouched file in the same checkout is the main brain's
        assert ask(r.port, path=os.path.join(r.folder, "src", "other.ts"))["allow"]


def test_the_lease_drops_ten_minutes_after_the_last_turn():
    with rig() as r:
        target = os.path.join(r.folder, "src", "parse.ts")
        edit(r.a, target)
        # a long turn: the clock does not run while the turn is open
        r.clock.t += HOLD * 3
        assert ask(r.port, path=target)["allow"] is False
        end_turn(r.a)
        # the lease outlives the turn end ...
        assert r.a.touching == [os.path.realpath(target)]
        r.clock.t += HOLD - 5
        assert ask(r.port, path=target)["allow"] is False
        assert ask(r.port, path=target, lease=r.b.lease_id)["allow"] is False
        # ... and is gone ten minutes after it
        r.clock.t += 10
        assert ask(r.port, path=target) == {"allow": True, "reason": ""}
        assert r.a.touching == []
        # once free, the other tab may take it
        edit(r.b, target)
        assert ask(r.port, path=target, lease=r.b.lease_id)["allow"] is True
        assert ask(r.port, path=target, lease=r.a.lease_id)["allow"] is False


def test_a_new_turn_restarts_the_hold_and_park_drops_it():
    with rig() as r:
        target = os.path.join(r.folder, "src", "parse.ts")
        edit(r.a, target)
        end_turn(r.a)
        r.clock.t += HOLD - 5
        # the next message opens a turn before the clock runs out: held again
        r.a.bridge.turn = None
        assert r.a.send_message("and the tests")[0]
        r.clock.t += HOLD * 2
        assert ask(r.port, path=target)["allow"] is False
        end_turn(r.a)
        assert _wait(lambda: r.a.park("test"))
        assert ask(r.port, path=target)["allow"] is True
        assert r.a.touching == []


def test_closing_a_tab_drops_its_leases():
    with rig() as r:
        target = os.path.join(r.folder, "src", "parse.ts")
        edit(r.a, target)
        end_turn(r.a)
        ok, _ = r.pool.ide_close(r.a.rec.label)
        assert ok
        assert ask(r.port, path=target)["allow"] is True


def _git(cwd, *args):
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t",
                        "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


def _repo(folder):
    _git(folder, "init", "-q", "-b", "main")
    os.makedirs(os.path.join(folder, "src"), exist_ok=True)
    for name in ("parse.ts", "other.ts"):
        with open(os.path.join(folder, "src", name), "w") as f:
            f.write("x\n")
    _git(folder, "add", "src")
    _git(folder, "commit", "-qm", "base")
    for branch, name in (("task/touches", "parse.ts"), ("task/elsewhere", "other.ts")):
        _git(folder, "checkout", "-qb", branch)
        with open(os.path.join(folder, "src", name), "a") as f:
            f.write("y\n")
        _git(folder, "commit", "-qam", branch)
        _git(folder, "checkout", "-q", "main")


def test_the_merge_into_a_connected_checkout_refuses():
    with rig() as r:
        _repo(r.folder)
        sub = os.path.join(r.folder, "src")
        # mid-turn: refused whatever the merge touches
        v = ask(r.port, cmd="git merge task/elsewhere", cwd=r.folder)
        assert v["allow"] is False and "mid-turn" in v["reason"], v
        end_turn(r.a)
        end_turn(r.b)
        # settled, nothing held: allowed
        assert ask(r.port, cmd="git merge task/touches", cwd=r.folder)["allow"]
        # A wrote parse.ts this turn and still holds it
        r.a.bridge.turn = None
        r.a.send_message("one more")
        edit(r.a, os.path.join(r.folder, "src", "parse.ts"))
        end_turn(r.a)
        v = ask(r.port, cmd=f"cd {sub} && git merge --no-ff task/touches",
                cwd="/")
        assert v["allow"] is False, v
        assert "vscode-proj-1" in v["reason"] and "src/parse.ts" in v["reason"]
        # a merge that changes other files is fine, and so is a merge into
        # any other checkout
        assert ask(r.port, cmd="git merge task/elsewhere", cwd=r.folder)["allow"]
        other = tempfile.mkdtemp()
        _repo(other)
        assert ask(r.port, cmd=f"git -C {other} merge task/touches", cwd=r.folder)["allow"]
        # not a merge at all
        assert ask(r.port, cmd="git merge --abort", cwd=r.folder)["allow"]
        assert ask(r.port, cmd="git log | grep merge", cwd=r.folder)["allow"]


def test_the_hook_script_carries_the_sentence_and_the_merge():
    """The hook as the CLI runs it: stdin JSON in, the deny schema out."""
    with rig() as r:
        _repo(r.folder)
        target = os.path.join(r.folder, "src", "parse.ts")
        edit(r.a, target)
        env = {**os.environ, "VORI_LEASE_PORT": str(r.port)}
        env.pop("VORI_LEASE_ID", None)

        def hook(payload, **extra):
            out = subprocess.run(
                [sys.executable, os.path.abspath(lease_hook.__file__)],
                input=json.dumps(payload), capture_output=True, text=True,
                env={**env, **extra}, timeout=10)
            return json.loads(out.stdout)["hookSpecificOutput"] \
                if out.stdout.strip() else None

        d = hook({"tool_name": "Edit", "tool_input": {"file_path": target}})
        assert d["permissionDecision"] == "deny"
        assert d["permissionDecisionReason"].startswith("VS Code is editing")
        assert hook({"tool_name": "Edit", "tool_input": {"file_path": target}},
                    VORI_LEASE_ID=r.a.lease_id) is None
        d = hook({"tool_name": "Bash", "cwd": r.folder,
                  "tool_input": {"command": "git merge task/x"}})
        assert d["permissionDecision"] == "deny" and "mid-turn" in \
            d["permissionDecisionReason"], d
        assert hook({"tool_name": "Bash", "cwd": r.folder,
                     "tool_input": {"command": "ls"}}) is None


def test_the_main_bridge_gets_the_hook_and_tabs_keep_their_rule_out():
    """The main bridge's settings: the lease hook on writes AND on Bash.
    The checkout rule rides the main prompt, never a tab's."""
    from vori import prompts, session
    with env_ctx():
        fake = type("S", (), {"_state_server": type("Srv", (), {"port": 4242})()})()
        wiring = session.VoiceSession._main_hook_wiring(fake)
        hooks = json.load(open(wiring["settings_path"]))["hooks"]
        assert list(hooks) == ["PreToolUse"]
        m = hooks["PreToolUse"][0]
        assert set(m["matcher"].split("|")) == {"Write", "Edit", "NotebookEdit", "Bash"}
        assert "lease_hook" in m["hooks"][0]["command"]
        assert wiring["env"] == {"VORI_LEASE_PORT": "4242"}
        assert "VORI_LEASE_ID" not in wiring["env"]
        none = type("S", (), {"_state_server": None})()
        assert session.VoiceSession._main_hook_wiring(none) == {}
    assert "branch-changing git" in prompts.CHECKOUT_RULE
    assert prompts.CHECKOUT_RULE not in workers.IDE_ADDENDUM


def test_merges_in_reads_the_command():
    m = checkout_guard.merges_in
    assert m("git merge task/x", "/a") == [("/a", ["task/x"])]
    assert m('cd /b && git merge --no-ff -m "a b" task/y', "/a") == [("/b", ["task/y"])]
    assert m("git -C ../c merge task/z; git status", "/a/b") == [("/a/c", ["task/z"])]
    assert m("cd /q\ngit merge t", "/a") == [("/q", ["t"])]
    assert m("git pull", "/a") == [("/a", ["@{u}"])]
    assert m("git merge --abort", "/a") == []
    assert m("git log | grep merge", "/a") == []


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok    {t.__name__}")
        except Exception:
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"  FAIL  {t.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
