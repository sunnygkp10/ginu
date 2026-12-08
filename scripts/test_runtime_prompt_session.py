#!/usr/bin/env python3
"""The runtime prompt's two seams in the session:

  - a session log row carries the engine that was the brain, so a
    correction can be scoped to it; a row without one carries no field
  - a context swap re-reads the live platform's rules onto the kept core
    prompt — unchanged rules give byte-identical prompts (the cached
    prefix survives), changed ones land in the replacement and only there
  - a swap never reads another platform's rules

Run:  python scripts/test_runtime_prompt_session.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="rp-sess-")
    from vori import runtime_prompt as rp
    from vori import session as session_mod
    from vori.storage import paths
    from vori.storage import sessions as session_log

    print("session rows carry the engine")
    session_log.record_turn("user", "give that to the team", session="s1",
                            engine="codex")
    session_log.record_turn("user", "no engine here", session="s1")
    day = paths.logs() / session_log.path_for()
    rows = [json.loads(ln) for ln in day.read_text().splitlines()]
    check("engine stamped", rows[0].get("engine") == "codex", str(rows[0]))
    check("absent when unknown", "engine" not in rows[1], str(rows[1]))

    print("a swap re-reads the live platform's rules")
    built: list[dict] = []
    real = session_mod.bridge_for
    session_mod.bridge_for = lambda **k: built.append(k) or SimpleNamespace(**k)
    try:
        VS = session_mod.VoiceSession
        core = "CORE"
        fake = SimpleNamespace(
            bridge=SimpleNamespace(platform="codex"),
            _core_prompt=core,
            _system_prompt=VS._with_runtime_rules(core, "codex"),
            _main_hook_wiring=lambda: {},
            _with_runtime_rules=VS._with_runtime_rules)
        first = fake._system_prompt
        check("bridge build composes core + codex block",
              first.startswith(core) and "Give the team" in first, first)

        VS.swap_build_bridge(fake)
        check("unchanged rules: byte-identical prompt",
              built[-1]["system_prompt"] == first)

        ok, why, _ = rp.save_rule("codex", "Keep spoken replies under three sentences.")
        check("a rule saved mid-session", ok, why)
        check("…does not touch the prompt already built",
              "three sentences" not in first)
        VS.swap_build_bridge(fake)
        check("…and lands at the swap", "three sentences" in built[-1]["system_prompt"])
        check("the swap stays on the live platform", built[-1]["platform"] == "codex")

        rp.save_rule("claude", "Claude-only rule about brevity.")
        check("another engine's rules never reach it",
              "Claude-only" not in built[-1]["system_prompt"])
    finally:
        session_mod.bridge_for = real

    print("Settings reads every engine through one query")
    q = session_mod.VoiceSession._query_runtime_rules(None)
    by = {e["engine"]: e for e in q["engines"]}
    check("cap served", q["cap"] == rp.CAP_TOKENS)
    check("every registered engine listed", set(by) == set(rp.engines()), str(set(by)))
    check("labels served", by["codex"]["label"] and by["codex"]["label"] != "", str(by["codex"]))
    check("codex shows the seed and the saved rule",
          any(r["source"] == "seed" for r in by["codex"]["rules"])
          and any("three sentences" in r["text"] for r in by["codex"]["rules"]))
    check("tokens counted against the cap",
          0 < by["codex"]["tokens"] <= q["cap"], str(by["codex"]["tokens"]))

    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all ok'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
