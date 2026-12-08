#!/usr/bin/env python3
"""`vori/agent_models.py` — one agent's model override. Without it an agent
could only name a tier, so a designer and an implementer could not be put on
two different models of the same engine.

Guards:
  - no override: exactly the tier, on the platform the spawn resolved
  - `always` off: the override applies only on its own engine; anywhere
    else the agent is on its tier
  - `always` on: the agent moves to the chosen engine, even when the
    conversation is elsewhere — unless that engine can't run, when it falls
    back to the tier, keeps running, and says so once
  - a model gone from the CLI's own list falls back to the tier, told once
  - an explicit `--engine` is never moved by `always`; an explicit
    `--model` bypasses the override entirely
  - the act is a door (0035): unknown agent, unknown engine and an id the
    engine doesn't list are all refused; an empty model clears
  - deleting the agent deletes its override, so a reused slug starts clean
  - end to end through `WorkerPool.spawn`: the record carries the chosen
    model and platform, the bridge is built with them, and the tier still
    decides the effort

Run:  python scripts/test_agent_models.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

for _var in ("VORI_MODEL", "VORI_WORKER_MODEL", "VORI_WORKER_SUMMARY_MODEL"):
    os.environ.pop(_var, None)

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


CODEX_IDS = ["gpt-6.1-sol", "gpt-6.1-astra", "gpt-6-astra", "gpt-6-sol",
             "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"]


class _FakeTurn:
    text, error, interrupted, tool_uses, result = "done\nNEWS: done", None, False, 0, {}
    auth_failed = False
    usage = None


class _FakeBridge:
    def __init__(self, **kw):
        self.kw = kw
        self.platform = kw.get("platform") or "claude"
        self.session_id = "fake-session"
        self.alive = True

    def start(self):
        pass

    def send(self, text):
        return None

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.05)
        return _FakeTurn()

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import agent_models, engine_models, models, ui
        from vori.storage import bootstrap
        report = bootstrap.start(skip_lock=True)

        listing = {"ids": list(CODEX_IDS)}
        engine_models.LISTERS["codex-app-server"] = lambda adapter: [
            engine_models.ModelInfo(id=i, tier=engine_models.classify(adapter, i))
            for i in listing["ids"]]
        engine_models.refresh("codex")

        said: list[str] = []
        real_event = ui.event
        ui.event = lambda kind, text, level=1: said.append(text)
        unavailable: dict[str, str] = {}
        real_unavailable = models.platform_unavailable_reason
        models.platform_unavailable_reason = lambda p: unavailable.get(p)

        print("\n  no override: the tier, unchanged\n")
        r = agent_models.resolve("hard", "claude")
        check("platform as resolved, no model", (r.platform, r.model, r.note), ("claude", None, None))

        print("\n  always off: only on its own engine\n")
        agent_models.set_override("hard", "codex", "gpt-6.1-astra")
        check("stored by slug, as ids", agent_models.get("hard"),
              agent_models.Override("hard", "codex", "gpt-6.1-astra", False))
        r = agent_models.resolve("hard", "codex")
        check("on codex: astra", (r.platform, r.model), ("codex", "gpt-6.1-astra"))
        r = agent_models.resolve("hard", "claude")
        check("on claude: the tier, on claude", (r.platform, r.model, r.note), ("claude", None, None))
        check("another agent is untouched", agent_models.resolve("standard", "codex").model, None)

        print("\n  always on: the agent moves to its engine\n")
        agent_models.set_override("hard", "codex", "gpt-6.1-astra", always=True)
        r = agent_models.resolve("hard", "claude")
        check("conversation on claude, agent on codex astra", (r.platform, r.model), ("codex", "gpt-6.1-astra"))
        r = agent_models.resolve("hard", "claude", can_switch=False)
        check("an explicit --engine is never moved", (r.platform, r.model), ("claude", None))
        unavailable["codex"] = "codex is not installed"
        r = agent_models.resolve("hard", "claude")
        check("engine not installed: the tier on claude", (r.platform, r.model), ("claude", None))
        check("...and says why", "not installed" in (r.note or ""), True)
        agent_models.resolve("hard", "claude")
        check("told once, not per spawn", len(said), 1)
        del unavailable["codex"]

        print("\n  a model gone from the CLI's list: the tier, told once\n")
        listing["ids"] = [i for i in CODEX_IDS if i != "gpt-6.1-astra"]
        engine_models.refresh("codex")
        said.clear()
        r = agent_models.resolve("hard", "claude")
        check("falls back to the tier on the natural platform", (r.platform, r.model), ("claude", None))
        agent_models.resolve("hard", "codex")
        check("told once, naming the model", (len(said), "gpt-6.1-astra" in said[0]), (1, True))
        view = models.engine_slice_view()["agent_overrides"]["hard"]
        check("the slice says missing", (view["missing"], view["always"]), (True, True))
        listing["ids"] = list(CODEX_IDS)
        engine_models.refresh("codex")
        check("back on the list: in force again", agent_models.resolve("hard", "claude").model, "gpt-6.1-astra")

        print("\n  the act is the door (decision 0035)\n")
        import types
        from vori.session import VoiceSession
        stub = types.SimpleNamespace()
        ok, why = VoiceSession._set_agent_model(stub, "no-such-agent", "codex", "gpt-6.1-sol", False)
        check("an unknown agent is refused", (ok, "no agent" in why), (False, True))
        ok, why = VoiceSession._set_agent_model(stub, "standard", "nope", "gpt-6.1-sol", False)
        check("an unknown engine is refused", ok, False)
        ok, why = VoiceSession._set_agent_model(stub, "standard", "codex", "GPT-6.1 Sol", False)
        check("a display name is refused where the engine lists its models", ok, False)
        ok, why = VoiceSession._set_agent_model(stub, "standard", "claude", "claude-opus-4-7", False)
        check("an unlisted id on a registry engine is saved (the CLI may accept it)", ok, True)
        ok, why = VoiceSession._set_agent_model(stub, "standard", "codex", "gpt-6.1-sol", False)
        check("a listed id is saved, replacing the previous one",
              (ok, agent_models.get("standard")),
              (True, agent_models.Override("standard", "codex", "gpt-6.1-sol", False)))
        ok, why = VoiceSession._set_agent_model(stub, "standard", "", "", False)
        check("an empty model clears it", (ok, agent_models.get("standard")), (True, None))

        print("\n  deleting the agent deletes its override\n")
        from vori.extensions import agents as agents_mod
        from vori.storage.writer import VaultWriter
        w = VaultWriter(report.vault)
        agents_mod.create_agent({"name": "Designer", "use_when": "design work", "tier": "deep"},
                                writer=w, actor="test")
        agent_models.set_override("designer", "codex", "gpt-6.1-astra")
        check("shown on the slice while the agent exists",
              "designer" in models.engine_slice_view()["agent_overrides"], True)
        agents_mod.delete_agent("designer", writer=w, actor="test")
        check("gone with the agent", agent_models.get("designer"), None)
        agent_models.set_override("ghost", "codex", "gpt-6.1-astra")
        check("an override for a slug no agent has is not shown",
              "ghost" in models.engine_slice_view()["agent_overrides"], False)
        agent_models.clear("ghost")

        print("\n  end to end through WorkerPool.spawn\n")
        import lane_repo
        from vori import cli_discovery, tasks, workers
        from vori.config import CFG
        real_bridge_for = workers.bridge_for
        workers.bridge_for = lambda **kw: _FakeBridge(**kw)
        real_auth_for = cli_discovery.auth_for
        cli_discovery.auth_for = lambda platform, **kw: {
            "id": platform, "label": platform, "installed": True,
            "auth": "authenticated", "version": "0.0.0"}
        CFG.WORKER_WORKTREES = False
        try:
            pool = workers.WorkerPool(on_event=lambda *a: None,
                                      store=tasks.TaskStore(root=tempfile.mkdtemp()))
            lane_repo.bind(pool)
            models.write_engine_settings(platform="claude")
            agent_models.set_override("hard", "codex", "gpt-6.1-astra", always=True)
            ok, label = pool.spawn("designer", "design it", role="hard", title="Design")
            check("spawn accepted", ok, True)
            time.sleep(0.2)
            rec = pool.store.load(label)
            check("the record: codex, astra, tier kept",
                  (rec.platform, rec.agent_model, rec.model), ("codex", "gpt-6.1-astra", "deep"))
            bridge = pool.get(label).bridge
            check("the bridge runs astra on codex",
                  (bridge.kw.get("platform"), bridge.kw.get("model")), ("codex", "gpt-6.1-astra"))
            check("...at the deep tier's effort", bridge.kw.get("effort"),
                  models.effort_for("deep", platform="codex"))

            agent_models.set_override("hard", "codex", "gpt-6.1-astra", always=False)
            ok, label = pool.spawn("designer2", "design it", role="hard", title="Design 2")
            time.sleep(0.2)
            rec = pool.store.load(label)
            check("always off, conversation on claude: tier on claude",
                  (rec.platform, rec.agent_model), ("claude", ""))

            agent_models.set_override("hard", "codex", "gpt-6.1-astra", always=True)
            ok, label = pool.spawn("designer3", "design it", role="hard", model="light",
                                   title="Design 3")
            time.sleep(0.2)
            rec = pool.store.load(label)
            check("an explicit --model bypasses the override",
                  (rec.platform, rec.agent_model, rec.model), ("claude", "", "light"))
        finally:
            workers.bridge_for = real_bridge_for
            cli_discovery.auth_for = real_auth_for
            ui.event = real_event
            models.platform_unavailable_reason = real_unavailable

    passed = sum(_results)
    print(f"\n{passed}/{len(_results)} passed")
    return 0 if passed == len(_results) else 1


if __name__ == "__main__":
    sys.exit(main())
