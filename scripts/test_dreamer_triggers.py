#!/usr/bin/env python3
"""mem/dreamer-triggers — the pass runs on its own, on two triggers.

The dreamer only ran when somebody asked, so
memory only grew when somebody remembered. It ships as two default
triggers — the session going quiet, and boot as a catch-up that asks "is
anything unprocessed" rather than running a pass unconditionally.

Guards:
  - both definitions are seeded, valid, and deletable (`system: false`)
  - the sources are what the design says: a schedule for the quiet check,
    `startup` for the catch-up
  - seeding happens once, ever: a deleted trigger is not resurrected by
    the next boot, and the marker is what remembers
  - the idle callback refuses while the session is in use, and a fresh
    session (nothing said yet) counts as in use, not as idle
  - a pass only starts when something is unprocessed
  - the minimum gap stops a committing pass from starting the next one
  - `DREAMER_TRIGGERS` off answers `skipped`, never an error
  - `scope.pending()` answers the catch-up question without reading logs

Run:  python scripts/test_dreamer_triggers.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yaml

from vori import triggers as engine
from vori.config import CFG
from vori.memory.dreamer import scope as scope_mod
from vori.memory.dreamer import triggers as dt
from vori.storage import bootstrap, logs, paths

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakeDreamer:
    def __init__(self):
        self.runs = 0
        self.busy = False

    def run(self, *, block: bool = True):
        if self.busy:
            return None
        self.runs += 1
        return f"pass_{self.runs:04d}"


class FakeSystem:
    def __init__(self, vault):
        self.vault = vault
        self.dreamer = FakeDreamer()


def definition(slug: str) -> dict:
    p = paths.vault() / "extensions" / "triggers" / f"{slug}.yaml"
    if not p.exists():
        return {}
    text = p.read_text()
    if text.startswith("---\n"):                # envelope frontmatter form
        end = text.find("\n---", 4)
        text = text[4:end] if end > 0 else text
    return yaml.safe_load(text) or {}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        CFG.DREAMER_TRIGGERS = True
        vault = bootstrap.start(skip_lock=True).vault
        system = FakeSystem(vault)
        quiet = {"s": 0.0}
        dt._last_pass_at = 0.0

        print("seeding")
        slugs = dt.register(system, idle_s=lambda: quiet["s"])
        check("both slugs registered", slugs == [dt.IDLE_SLUG, dt.BOOT_SLUG],
              str(slugs))
        idle_def, boot_def = definition(dt.IDLE_SLUG), definition(dt.BOOT_SLUG)
        check("the quiet-session definition exists", bool(idle_def))
        check("…on a schedule",
              idle_def.get("trigger_source", {}).get("kind") == "schedule",
              str(idle_def.get("trigger_source")))
        check("…that does not catch up (boot has its own trigger)",
              idle_def.get("trigger_source", {}).get("catch_up") is False,
              str(idle_def.get("trigger_source")))
        check("the catch-up definition exists", bool(boot_def))
        check("…on startup",
              boot_def.get("trigger_source", {}).get("kind") == "startup",
              str(boot_def.get("trigger_source")))
        check("both are deletable",
              idle_def.get("system") is False and boot_def.get("system") is False,
              f"{idle_def.get('system')}/{boot_def.get('system')}")
        check("both say what they are for",
              bool(idle_def.get("use_when")) and bool(boot_def.get("use_when")))
        check("the seed marker is written", dt._seeded())

        print("seeded once, ever")
        (paths.vault() / "extensions" / "triggers"
         / f"{dt.IDLE_SLUG}.yaml").unlink()
        engine.unregister_system_trigger(dt.IDLE_SLUG)
        engine.unregister_system_trigger(dt.BOOT_SLUG)
        dt.register(system, idle_s=lambda: quiet["s"])
        check("a deleted trigger is not resurrected",
              definition(dt.IDLE_SLUG) == {}, str(definition(dt.IDLE_SLUG)))
        check("…but the callback is registered again",
              dt.IDLE_SLUG in engine._system_callbacks)

        print("the quiet check")
        idle = dt.idle_callback(system, lambda: quiet["s"])
        quiet["s"] = 0.0
        r = idle()
        check("a fresh session is not idle", r["outcome"] == "skipped", str(r))
        check("…and no pass started", system.dreamer.runs == 0)
        quiet["s"] = float(CFG.DREAMER_IDLE_S) - 1
        check("one second short is still not idle",
              idle()["outcome"] == "skipped")

        quiet["s"] = float(CFG.DREAMER_IDLE_S) + 1
        r = idle()
        check("quiet for long enough starts a pass", r["outcome"] == "started",
              str(r))
        check("…and the run record carries the pass id",
              r.get("ref", "").startswith("pass_"), str(r))
        check("…once", system.dreamer.runs == 1)

        print("the minimum gap")
        r = idle()
        check("a second pass right away is skipped", r["outcome"] == "skipped",
              str(r))
        check("…and nothing ran", system.dreamer.runs == 1)
        dt._last_pass_at = 0.0

        print("nothing unprocessed")
        # Record a pass that has seen everything there is to see.
        logs.append(scope_mod.PASS_LOG, {
            "id": "pass_seen", "to_head": vault.head(),
            "log_offsets": {"sessions": 0, "agents": 0, "awareness": 0}})
        verdict = scope_mod.pending(vault)
        check("pending says no", verdict["pending"] is False, str(verdict))
        r = idle()
        check("the idle trigger skips", r["outcome"] == "skipped", str(r))
        boot = dt.boot_callback(system)
        r = boot()
        check("so does the catch-up", r["outcome"] == "skipped", str(r))
        check("no pass ran", system.dreamer.runs == 1)

        print("something to read")
        logs.append("sessions/2026-09-22.jsonl",
                    {"at": "2026-09-22T01:00:00Z", "who": "user",
                     "text": "a thing worth remembering"})
        verdict = scope_mod.pending(vault)
        check("pending says yes", verdict["pending"] is True, str(verdict))
        check("…and says why", "sessions" in verdict["why"], str(verdict))
        r = boot()
        check("the catch-up runs it", r["outcome"] == "started", str(r))
        check("a pass started", system.dreamer.runs == 2)

        print("a pass already running")
        dt._last_pass_at = 0.0
        system.dreamer.busy = True
        r = boot()
        check("acknowledged, not an error", r["outcome"] == "skipped", str(r))
        check("…and says so", "already running" in r["detail"], str(r))
        system.dreamer.busy = False

        print("the switch")
        dt._last_pass_at = 0.0
        CFG.DREAMER_TRIGGERS = False
        check("off skips the quiet check", idle()["outcome"] == "skipped")
        check("off skips the catch-up", boot()["outcome"] == "skipped")
        check("nothing ran", system.dreamer.runs == 2)
        CFG.DREAMER_TRIGGERS = True

        print("a first pass has everything to read")
        os.remove(paths.logs() / scope_mod.PASS_LOG)
        v = scope_mod.pending(vault)
        check("no pass ever run → pending", v["pending"] is True, str(v))

        engine.unregister_system_trigger(dt.IDLE_SLUG)
        engine.unregister_system_trigger(dt.BOOT_SLUG)
        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
