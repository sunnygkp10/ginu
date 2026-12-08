#!/usr/bin/env python3
"""Regression checks for platform selection reaching the live bridge.

The point of the engine screen is that choosing Codex actually runs Codex.
These checks pin the three seams that decide it — the bridge class, the
one-shot argv and the version probe — plus the degrade rule: a stored
platform whose bridge cannot run must fall back, never raise.

Run: .venv/bin/python scripts/test_codex_bridge.py
"""
from __future__ import annotations

import dataclasses
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def check(name: str, got, want=True) -> int:
    ok = got == want
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got {got!r}, want {want!r}")
    return 0 if ok else 1


def main() -> int:
    from vori import cli_bridge, cli_discovery, engine_automap, models, oneshot
    from vori.codex_bridge import CodexBridge

    restore = models.read_engine_settings()["platform"]
    failed = 0
    try:
        # --- Codex selected: every seam must speak Codex ------------------
        models.write_engine_settings(platform="codex")
        failed += check("codex is selectable",
                        models.engine_status(),
                        {"platform": "codex", "fallback": None})
        failed += check("MAIN resolves to the codex declaration",
                        models.resolve(models.MAIN), "gpt-6-astra")

        bridge = cli_bridge.bridge_for(on_text=lambda _t: None)
        failed += check("bridge_for builds a CodexBridge",
                        isinstance(bridge, CodexBridge))
        failed += check("codex bridge spawns the app-server over stdio",
                        bridge._argv(),
                        ["codex", "app-server", "--listen", "stdio://"])

        argv = oneshot.codex_argv("gpt-6-astra", "/tmp/out")
        # The one-shot spells the binary as discovery resolves it — an
        # absolute path on a machine where codex is installed, else "codex".
        codex = cli_discovery.resolve_binary("codex") or "codex"
        # `codex exec`'s own -p is --profile: the prompt rides on stdin, and
        # a system prompt has nowhere to go but the front of it.
        failed += check("one-shot keeps the prompt out of argv",
                        argv[:3], [codex, "exec", "-m"])
        failed += check("one-shot prepends the system prompt to the stdin text",
                        oneshot.codex_prompt("PROMPT", "SYS"), "SYS\n\nPROMPT")
        failed += check("one-shot never uses -p for the prompt",
                        "-p" not in argv)
        failed += check("one-shot reads the last message from a file",
                        argv[-2:], ["-o", "/tmp/out"])

        seen: list[list[str]] = []
        original = engine_automap.subprocess.run

        def fake_run(cmd, **_kwargs):
            seen.append(cmd)
            return _Completed(cmd)

        engine_automap.subprocess.run = fake_run
        try:
            engine_automap.cli_version()
        finally:
            engine_automap.subprocess.run = original
        failed += check("the version probe asks the codex binary",
                        seen and seen[0][0], codex)

        # --- a platform whose bridge cannot run degrades, never raises ----
        grounded = dataclasses.replace(models.CODEX, live_bridge=False)
        models.REGISTRY["codex"] = grounded
        try:
            status = models.engine_status()
            failed += check("a bridgeless stored platform falls back",
                            status["platform"], "claude")
            failed += check("and says why",
                            bool(status["fallback"]))
            failed += check("resolve degrades rather than raising",
                            models.resolve(models.MAIN), "opus")
            failed += check("and so does the bridge",
                            type(cli_bridge.bridge_for(
                                on_text=lambda _t: None)).__name__,
                            "ClaudeBridge")
        finally:
            models.REGISTRY["codex"] = models.CODEX

        # --- Claude selected: nothing about the default moved -------------
        models.write_engine_settings(platform="claude")
        failed += check("claude still resolves to opus",
                        models.resolve(models.MAIN), "opus")
        failed += check("and still gets the claude bridge",
                        type(cli_bridge.bridge_for(
                            on_text=lambda _t: None)).__name__,
                        "ClaudeBridge")
        failed += switched_onto_codex()
    finally:
        models.write_engine_settings(platform=restore)

    print("FAILED" if failed else "all ok")
    return 1 if failed else 0


def switched_onto_codex() -> int:
    """Engine switching §6.8: a Claude conversation switched onto Codex.
    The swap builds a CodexBridge with no thread to resume, on Codex's own
    model and effort (a Claude `/model` alias does not cross), so its
    `thread/start` is fresh and the seed is its first `turn/start`."""
    from vori import models
    from vori.config import CFG
    from vori.codex_bridge import CodexBridge
    from vori.session import VoiceSession
    failed = 0
    saved = CFG.MODEL
    try:
        models.write_engine_settings(platform="claude")
        CFG.MODEL = "opus"
        stub = type("S", (), {
            "_core_for": staticmethod(VoiceSession._core_for),
            "_with_runtime_rules": staticmethod(VoiceSession._with_runtime_rules),
            "_main_hook_wiring": lambda self: {}})()
        stub.bridge = type("B", (), {"platform": "claude"})()
        stub._core_prompt = stub._core_prompt_base = "CORE"
        stub._system_prompt = "CORE"
        b = VoiceSession.swap_build_bridge(stub, platform="codex")
        want_model, want_effort = models.switch_model(models.MAIN, platform="codex")
        failed += check("the swap builds a CodexBridge", isinstance(b, CodexBridge))
        failed += check("on Codex's model, not the Claude alias",
                        (b.model, b.effort), (want_model, want_effort))
        failed += check("and that is Codex's declared main model",
                        b.model, models.resolve_declared(models.MAIN, platform="codex"))
        tp = b._thread_params()
        failed += check("thread/start is fresh: no thread to resume",
                        "threadId" in tp, False)
        failed += check("and carries the switched prompt as developer instructions",
                        tp["developerInstructions"] == b.system_prompt
                        and tp["developerInstructions"].startswith("CORE"))
        sent: list = []
        b._request = lambda method, params, *a, **k: (
            sent.append((method, params)) or {"turn": {"id": "turn-1"}})
        b.session_id = "thread-new"
        b.send("SEED: the handover note")
        method, params = sent[0]
        failed += check("the seed is the first turn/start", method, "turn/start")
        failed += check("carrying the seed text",
                        params["input"][0]["text"], "SEED: the handover note")
        failed += check("and the target's model and effort",
                        (params["model"], params.get("effort", "")),
                        (want_model, want_effort))
    finally:
        CFG.MODEL = saved
    return failed


class _Completed:
    """The shape `subprocess.run` returns, narrowed to what the probe reads."""

    def __init__(self, cmd=None):
        self.args = cmd
        self.returncode = 0
        self.stdout = "1.2.3"
        self.stderr = ""


if __name__ == "__main__":
    # This test switches engine settings. Never borrow the user's vault,
    # and create its own settings directory when run by the offline suite.
    with tempfile.TemporaryDirectory(prefix="vori-codex-bridge-test-") as tmp:
        os.environ["VORI_HOME"] = tmp
        (Path(tmp) / "vault" / "settings").mkdir(parents=True)
        raise SystemExit(main())
