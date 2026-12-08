"""T29 — the sub-agent check for VS Code tabs (vscode design §13.3, §13.4).

Every verdict comes off a real `/subagent-check` on a real `StateServer`
socket, the door the tab's PreToolUse hook knocks on, with the tabs being
real `IdeWorker`s. One test also runs the hook script as a subprocess, the
way the CLI does, and one reads the hooks file a tab's bridge was given.

Run:  python scripts/test_ide_subagent_check.py   (or pytest)
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import tasks, workers  # noqa: E402
from vori.state import runtime, subagent_hook  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ide_worker import FakeBridge, FakeTurn, _wait, env_ctx  # noqa: E402

BG = ("Background sub-agents aren't available in a VS Code chat. Run it in "
      "the foreground, or spawn a Ginu lane with `taskctl spawn`.")


@contextlib.contextmanager
def rig(tabs=1):
    with env_ctx() as (pool, folder, mp, _events):
        with tempfile.TemporaryDirectory() as web:
            with open(os.path.join(web, "index.html"), "w") as f:
                f.write("<title>vori</title>")
            srv = StateServer(runtime.Runtime(), Relay(runtime.Runtime()),
                              port=0, web_root=web)
            srv.subagent_check = pool.subagent_check
            try:
                made = []
                for n in range(tabs):
                    ok, label = pool.spawn_ide(f"vscode-proj-{n + 1}", folder,
                                               f"task {n}", title=f"tab {n}")
                    assert ok, label
                    made.append(pool.get(label))
                yield type("Rig", (), dict(pool=pool, folder=folder, mp=mp,
                                           port=srv.port, tabs=made,
                                           tab=made[0]))
            finally:
                srv.stop()


def ask(r, tab, *, background=False, model="", call="", turn="t1") -> dict:
    q = urllib.parse.urlencode({
        "lease": tab if isinstance(tab, str) else tab.lease_id,
        "background": "1" if background else "0", "model": model,
        "id": call, "turn": turn})
    url = f"http://127.0.0.1:{r.port}/subagent-check?{q}"
    with urllib.request.urlopen(url, timeout=5) as resp:
        return json.load(resp)


def lines(tab):
    return [ln["text"] for ln in tab.lines if ln["text"].startswith("sub-agent refused:")]


def test_a_normal_call_is_allowed_and_counted():
    with rig() as r:
        assert ask(r, r.tab, call="c1") == {"allow": True, "reason": ""}
        assert set(r.tab.subagents) == {"c1"}
        assert lines(r.tab) == []
        # a model at or below the tab's own tier is fine, as is `inherit`
        assert ask(r, r.tab, call="c2", model="haiku")["allow"]
        assert ask(r, r.tab, call="c3", model="inherit")["allow"]


def test_background_is_denied_with_the_sentence_and_a_line_in_the_tab():
    with rig() as r:
        v = ask(r, r.tab, background=True, call="c1")
        assert v == {"allow": False, "reason": BG}, v
        assert r.tab.subagents == {}            # a refusal is not counted
        assert lines(r.tab) == ["sub-agent refused: " + BG]


def test_fourth_concurrent_in_a_tab_is_denied_and_a_finish_frees_a_slot():
    with rig() as r:
        for i in range(3):
            assert ask(r, r.tab, call=f"c{i}")["allow"]
        v = ask(r, r.tab, call="c3")
        assert v == {"allow": False, "reason":
                     "3 sub-agents are already running in this chat. "
                     "Wait for one to finish."}, v
        # the result of c0 comes back on the stream: a slot opens
        r.tab.bridge.kw["on_tool_result"]({"_tool_use_id": "c0"})
        assert ask(r, r.tab, call="c4")["allow"]


def test_ninth_in_a_turn_is_denied_and_a_new_turn_resets():
    with rig() as r:
        for i in range(8):
            assert ask(r, r.tab, call=f"c{i}")["allow"], i
            r.tab.bridge.kw["on_tool_result"]({"_tool_use_id": f"c{i}"})
        v = ask(r, r.tab, call="c8")
        assert v == {"allow": False, "reason":
                     "This turn has used its 8 sub-agents. "
                     "Finish with what you have."}, v
        assert ask(r, r.tab, call="n1", turn="t2")["allow"]     # next turn


def test_seventh_machine_wide_is_denied():
    with rig(tabs=3) as r:
        a, b, c = r.tabs
        for i in range(3):
            assert ask(r, a, call=f"a{i}")["allow"]
            assert ask(r, b, call=f"b{i}")["allow"]
        v = ask(r, c, call="c0")
        assert v == {"allow": False, "reason":
                     "Other chats are using the sub-agent slots. Wait, or "
                     "do it yourself."}, v
        assert lines(c) and lines(a) == []


def test_a_bigger_model_is_denied():
    with rig() as r:
        r.tab.rec.model = "sonnet"
        for big in ("opus", "claude-opus-5-5", "fable"):
            v = ask(r, r.tab, model=big, call=big)
            assert v == {"allow": False, "reason":
                         "Sub-agents can't use a bigger model than this "
                         "chat."}, (big, v)
        assert ask(r, r.tab, model="sonnet", call="s")["allow"]
        assert ask(r, r.tab, model="haiku", call="h")["allow"]


def test_no_ide_lease_is_denied():
    with rig() as r:
        for lease in ("", "lane-or-stranger"):
            v = ask(r, lease)
            assert v == {"allow": False, "reason":
                         "Lanes don't spawn sub-agents."}, v


def test_a_lanes_hooks_file_carries_the_matcher_and_its_check_denies():
    # T36: the matcher is in the lane file; a lane's env has no lease id.
    pre = workers.lane_pretool_hooks("/x/lease.py", "/x/sub.py")
    cmds = {e["matcher"]: e["hooks"][0]["command"] for e in pre}
    assert cmds == {"Write|Edit|NotebookEdit": "python3 /x/lease.py",
                    "Agent|Task": "python3 /x/sub.py"}, cmds
    with rig() as r:
        # the hook as the CLI runs it, from a lane env: port, no lease id
        env = {k: v for k, v in os.environ.items() if k != "VORI_LEASE_ID"}
        env["VORI_LEASE_PORT"] = str(r.port)
        out = subprocess.run(
            [sys.executable, subagent_hook.__file__], env=env, text=True,
            input=json.dumps({"tool_name": "Agent", "tool_input": {}}),
            capture_output=True).stdout
        h = json.loads(out)["hookSpecificOutput"]
        assert h["permissionDecision"] == "deny"
        assert h["permissionDecisionReason"] == "Lanes don't spawn sub-agents."


def test_the_turn_ending_clears_the_running_count():
    with rig() as r:
        for i in range(3):
            assert ask(r, r.tab, call=f"c{i}")["allow"]
        r.tab.bridge.turn = FakeTurn("done")
        assert _wait(lambda: r.tab.rec.status == tasks.IDLE)
        assert r.tab.subagents == {}


def hook_commands(path):
    with open(path) as f:
        pre = json.load(f)["hooks"]["PreToolUse"]
    return {e["matcher"]: e["hooks"][0]["command"] for e in pre}


def test_the_hooks_file_has_the_matcher_only_on_claude_binary_tabs():
    with rig(tabs=2) as r:
        d = tempfile.mkdtemp()
        full, plain = os.path.join(d, "full.json"), os.path.join(d, "plain.json")
        json.dump(workers.ide_hooks_settings("/x/lease.py", "/x/sub.py"),
                  open(full, "w"))
        json.dump(workers.ide_hooks_settings("/x/lease.py"), open(plain, "w"))
        r.mp.setattr(workers, "ide_wiring", {
            "settings_path": full, "settings_path_plain": plain,
            "env": {"VORI_LEASE_PORT": "1"}})
        claude, codex = r.tabs
        claude.rec.platform = "claude"
        claude._build_bridge()
        k = FakeBridge.instances[-1].kw
        assert hook_commands(k["settings_path"]) == {
            "Write|Edit|NotebookEdit": "python3 /x/lease.py",
            "Agent|Task": "python3 /x/sub.py"}
        assert k["env_extra"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "sonnet"
        codex.rec.platform = "codex"
        codex._build_bridge()
        k = FakeBridge.instances[-1].kw
        assert hook_commands(k["settings_path"]) == {
            "Write|Edit|NotebookEdit": "python3 /x/lease.py"}
        assert "CLAUDE_CODE_SUBAGENT_MODEL" not in k["env_extra"]


def test_the_sub_agent_model_is_the_worker_role_and_never_above_the_tab():
    with rig() as r:
        r.tab.rec.platform = "claude"
        r.tab.rec.model = "opus"
        assert r.tab._subagent_model() == "sonnet"      # the worker role
        r.tab.rec.model = "haiku"
        assert r.tab._subagent_model() == "haiku"       # a cheaper chat wins
        r.tab.rec.platform = "deepseek"
        r.tab.rec.model = ""
        assert r.tab._subagent_model() == "deepseek-flash"


def test_the_hook_script_asks_the_server_and_prints_the_deny():
    with rig() as r:
        payload = {"tool_name": "Agent", "tool_use_id": "toolu_1",
                   "prompt_id": "p1",
                   "tool_input": {"description": "x", "run_in_background": True}}
        env = {**os.environ, "VORI_LEASE_PORT": str(r.port),
               "VORI_LEASE_ID": r.tab.lease_id}
        out = subprocess.run([sys.executable, subagent_hook.__file__],
                             input=json.dumps(payload), capture_output=True,
                             text=True, env=env, timeout=10)
        hso = json.loads(out.stdout)["hookSpecificOutput"]
        assert hso["permissionDecision"] == "deny" and hso["permissionDecisionReason"] == BG
        payload["tool_input"]["run_in_background"] = False
        out = subprocess.run([sys.executable, subagent_hook.__file__],
                             input=json.dumps(payload), capture_output=True,
                             text=True, env=env, timeout=10)
        assert out.stdout == "" and "toolu_1" in r.tab.subagents
        # unreachable vori: fail open
        env["VORI_LEASE_PORT"] = "1"
        out = subprocess.run([sys.executable, subagent_hook.__file__],
                             input=json.dumps(payload), capture_output=True,
                             text=True, env=env, timeout=10)
        assert out.returncode == 0 and out.stdout == ""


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
