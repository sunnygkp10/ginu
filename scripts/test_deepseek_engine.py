#!/usr/bin/env python3
"""DeepSeek as a worker engine, and the wall that keeps it off the brain.

DeepSeek publishes an Anthropic-compatible endpoint, so it is an adapter
rather than a third CLI: the Claude binary and the Claude bridge, with
`ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` pointed elsewhere.

That cheapness is exactly what makes it dangerous. Those two variables are
global in spirit — exported into the session's own environment they would
move the CONVERSATION onto DeepSeek as well, silently, and the first sign
would be the assistant behaving differently for no visible reason. The
requirement: the workers go to DeepSeek, the brain does not.

So the assertions below come in pairs. Every one that proves DeepSeek is
wired proves, beside it, that Claude is untouched — because a change that
sets the variables too widely would satisfy the first half alone.

Run:  python scripts/test_deepseek_engine.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        # A real Anthropic key in the parent environment is the realistic
        # case and the one the blanking below exists for.
        os.environ["ANTHROPIC_API_KEY"] = "sk-parent-anthropic-key"
        os.environ["DEEPSEEK_API_KEY"] = "sk-deepseek-test"

        from vori.config import CFG
        from vori import models
        from vori import cli_bridge

        CFG.DEEPSEEK_API_KEY = "sk-deepseek-test"

        print("\n  the adapter is registered and speaks its own model names\n")
        check("deepseek is in the registry", "deepseek" in models.REGISTRY)
        adapter = models.REGISTRY.get("deepseek")
        check("a worker tier lands on the cheap model",
              adapter is not None and adapter.model_for_tier("standard") == "deepseek-flash",
              repr(adapter and adapter.model_for_tier("standard")))
        check("a deep tier lands on the expensive one",
              adapter is not None and adapter.model_for_tier("deep") == "deepseek-v4-pro",
              repr(adapter and adapter.model_for_tier("deep")))
        # Not cosmetic: `Adapter.binary` decides which executable is spawned,
        # and DeepSeek has none of its own.
        check("it runs on the Claude binary, not one of its own",
              adapter is not None and adapter.binary == CFG.CLAUDE_BIN)

        print("\n  a missing key is refused up front, not mid-task\n")
        CFG.DEEPSEEK_API_KEY = ""
        reason = models.bridge_unavailable_reason("deepseek")
        check("no key means unavailable, with a reason a person can act on",
              bool(reason) and "DEEPSEEK_API_KEY" in (reason or ""), repr(reason))
        CFG.DEEPSEEK_API_KEY = "sk-deepseek-test"
        check("with a key it is available",
              models.bridge_unavailable_reason("deepseek") is None)

        print("\n  the wall: the worker moves, the brain does not\n")
        # Construct through the real seam. ClaudeBridge stores env_extra
        # without starting a process, so this reads what the child WOULD get.
        worker = cli_bridge.bridge_for(lambda _t: None, platform="deepseek")
        env = dict(getattr(worker, "_env_extra", {}))
        check("the worker is pointed at DeepSeek",
              env.get("ANTHROPIC_BASE_URL") == CFG.DEEPSEEK_BASE_URL,
              repr(env.get("ANTHROPIC_BASE_URL")))
        check("the worker carries the DeepSeek token",
              env.get("ANTHROPIC_AUTH_TOKEN") == "sk-deepseek-test")
        # The CLI prefers ANTHROPIC_API_KEY when both are set. Left alone,
        # the worker would quietly bill Anthropic while claiming DeepSeek.
        check("the inherited Anthropic key is blanked for the worker",
              env.get("ANTHROPIC_API_KEY") == "")

        brain = cli_bridge.bridge_for(lambda _t: None, platform="claude")
        brain_env = dict(getattr(brain, "_env_extra", {}))
        check("a Claude bridge is given no DeepSeek base URL",
              "ANTHROPIC_BASE_URL" not in brain_env, repr(brain_env))
        check("a Claude bridge is given no DeepSeek token",
              "ANTHROPIC_AUTH_TOKEN" not in brain_env)
        # The session's OWN environment is the thing that must never move.
        check("this process was never pointed at DeepSeek",
              os.environ.get("ANTHROPIC_BASE_URL") is None,
              repr(os.environ.get("ANTHROPIC_BASE_URL")))
        check("this process still holds its own Anthropic key",
              os.environ.get("ANTHROPIC_API_KEY") == "sk-parent-anthropic-key")

        print("\n  a caller's own env_extra survives the injection\n")
        carried = cli_bridge.bridge_for(
            lambda _t: None, platform="deepseek",
            env_extra={"VORI_LEASE_ID": "abc"})
        carried_env = dict(getattr(carried, "_env_extra", {}))
        check("the lease wiring is not trampled",
              carried_env.get("VORI_LEASE_ID") == "abc")
        check("and DeepSeek is still wired alongside it",
              carried_env.get("ANTHROPIC_BASE_URL") == CFG.DEEPSEEK_BASE_URL)

        print("\n  a DeepSeek conversation says so, and a swap keeps it there\n")
        # the mislabel note: as a plain ClaudeBridge it
        # reported "claude", so a swap rebuilt it on Claude's endpoint and a
        # switch Claude <-> DeepSeek looked like a no-op.
        from vori.session import VoiceSession
        live = cli_bridge.bridge_for(platform="deepseek", on_text=lambda t: None)
        check("bridge_for(deepseek) reports platform deepseek",
              live.platform == "deepseek", repr(live.platform))
        stub = type("S", (), {
            "_core_for": staticmethod(VoiceSession._core_for),
            "_with_runtime_rules": staticmethod(VoiceSession._with_runtime_rules),
            "_main_hook_wiring": lambda self: {}})()
        stub.bridge = live
        stub._core_prompt = stub._core_prompt_base = stub._system_prompt = "CORE"
        rebuilt = VoiceSession.swap_build_bridge(stub)
        check("a context swap rebuilds it on DeepSeek",
              rebuilt.platform == "deepseek"
              and rebuilt._env_extra.get("ANTHROPIC_BASE_URL") == CFG.DEEPSEEK_BASE_URL,
              f"{rebuilt.platform} {rebuilt._env_extra.get('ANTHROPIC_BASE_URL')!r}")
        check("on a DeepSeek model", rebuilt.model in set(adapter.roles.values()),
              repr(rebuilt.model))
        stub.bridge = cli_bridge.bridge_for(platform="claude", on_text=lambda t: None)
        moved = VoiceSession.swap_build_bridge(stub, platform="deepseek")
        check("a switch Claude -> DeepSeek builds a DeepSeek process",
              moved.platform == "deepseek"
              and moved._env_extra.get("ANTHROPIC_BASE_URL") == CFG.DEEPSEEK_BASE_URL)

    print()
    if FAILED:
        print(f"FAIL — {FAILED} check(s) failed")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
