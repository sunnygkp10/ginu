#!/usr/bin/env python3
"""Per-task engine selection (dualstack): a worker may run on a different
CLI platform than the conversation. Settings > Engine > Workers decides —
inherit the CLI platform by default, or flip an override on and pick a
platform per tier — and `--engine`/`--platform` at spawn or queue time is
the per-task escape hatch on top of that.

Guards:
  - `models.platform_for_worker` inherits the session's own platform by
    default; only a tier with its own row diverges, and only once the
    override switch is on
  - `models.for_worker`/`effort_for`/`tier_for_spec` resolve against an
    EXPLICIT platform's adapter, not the session's, when one is named —
    the seam a worker's own model/effort lookup needs
  - `workers.auth_refusal` checks the platform it is TOLD, not the
    session's, and still fails open on "unknown"
  - a Codex-platform task builds a CodexBridge while the session stays on
    Claude, proven end to end through `WorkerPool.spawn`
  - an unavailable/unknown choice — an override row or an explicit
    `--engine` — degrades to Claude, visibly: `platform_fallback` lands on
    the record and in `query()`, never silently
  - a queued `--engine` survives to `run_queued`

Run: .venv/bin/python scripts/test_dualstack_engine.py
"""
from __future__ import annotations

import dataclasses
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def platform_functions() -> None:
    from vori import models

    restore = models.read_engine_settings()["platform"]
    try:
        print("\n  platform_for_worker: inheritance is the default\n")
        models.write_engine_settings(platform="claude")
        models.write_worker_engine_settings(
            override=False, tiers={"light": "", "standard": "codex", "deep": ""})
        check("override off ignores a stored row — inherits the session platform",
              models.platform_for_worker("standard"), ("claude", None))

        models.write_engine_settings(platform="codex")
        check("...and moves live when the session platform moves — no copy was taken",
              models.platform_for_worker("standard"), ("codex", None))
        models.write_engine_settings(platform="claude")

        print("\n  platform_for_worker: override on, per-tier rows\n")
        models.write_worker_engine_settings(
            override=True, tiers={"light": "", "standard": "codex", "deep": ""})
        check("an unset tier still inherits even with override on",
              models.platform_for_worker("light"), ("claude", None))
        check("a tier with its own row diverges from the session",
              models.platform_for_worker("standard"), ("codex", None))
        check("deep, left blank, also inherits",
              models.platform_for_worker("deep"), ("claude", None))

        print("\n  platform_for_worker: an unavailable override falls back, visibly\n")
        grounded = dataclasses.replace(models.CODEX, live_bridge=False)
        models.REGISTRY["codex"] = grounded
        try:
            platform, fallback = models.platform_for_worker("standard")
            check("falls back to claude", platform, "claude")
            check("...and says why", bool(fallback))
        finally:
            models.REGISTRY["codex"] = models.CODEX

        models.write_worker_engine_settings(
            override=False, tiers={"light": "", "standard": "", "deep": ""})

        print("\n  model/effort resolve against an EXPLICIT platform's adapter\n")
        check("for_worker(platform=codex) ignores the session's claude adapter",
              models.for_worker("standard", platform="codex"), "gpt-5.6-terra")
        check("effort_for(platform=codex) too",
              models.effort_for("standard", platform="codex"), "medium")
        check("for_worker with no platform still reads the session's own",
              models.for_worker("standard"), "sonnet")
        check("tier_for_spec resolves a codex alias under the codex adapter",
              models.tier_for_spec("gpt-6-astra", platform="codex"), "deep")
        check("...and the SAME spec under claude's adapter is unrecognised, "
              "so it degrades to standard rather than raising",
              models.tier_for_spec("gpt-6-astra"), "standard")
    finally:
        models.write_engine_settings(platform=restore)
        models.write_worker_engine_settings(
            override=False, tiers={"light": "", "standard": "", "deep": ""})


def auth_precheck() -> None:
    from vori import cli_discovery, workers

    print("\n  the precheck asks about the platform it is TOLD, not the session's\n")
    original = cli_discovery.auth_for
    seen: list[str] = []

    def signed_out(platform, **_kw):
        seen.append(platform)
        return {"id": platform, "label": platform, "installed": True,
                "auth": "unauthenticated"}

    cli_discovery.auth_for = signed_out
    try:
        why = workers.auth_refusal("codex")
        check("it asked about codex, not whatever the session is on",
              seen, ["codex"])
        check("...and refuses", bool(why))
    finally:
        cli_discovery.auth_for = original

    def unknown(platform, **_kw):
        return {"id": platform, "label": platform, "installed": True,
                "auth": "unknown"}

    cli_discovery.auth_for = unknown
    try:
        check("an unknown answer still fails open, for codex same as claude",
              workers.auth_refusal("codex"), "")
    finally:
        cli_discovery.auth_for = original


class _FakeTurn:
    full_text = "Handover: done.\n\nNEWS: done."
    is_error = False
    was_interrupted = False


class _FakeBridge:
    """Stands in for ClaudeBridge/CodexBridge — same surface, no process."""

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


def end_to_end_spawn() -> None:
    """A Codex-platform task builds a CodexBridge while the session stays
    on Claude — the point of the feature, proven through the real
    `WorkerPool.spawn` path rather than by trusting the pieces add up."""
    from vori import cli_discovery, models, tasks, workers
    from vori.config import CFG

    real_bridge_for = workers.bridge_for
    platforms_asked: list[str | None] = []

    def fake_bridge_for(**kw):
        platforms_asked.append(kw.get("platform"))
        return _FakeBridge(**kw)

    workers.bridge_for = fake_bridge_for
    real_auth_for = cli_discovery.auth_for
    cli_discovery.auth_for = lambda platform, **kw: {
        "id": platform, "label": platform, "installed": True,
        "auth": "authenticated", "version": "0.0.0"}
    CFG.WORKER_WORKTREES = False
    restore = models.read_engine_settings()["platform"]
    try:
        pool = workers.WorkerPool(on_event=lambda *a: None,
                                  store=tasks.TaskStore(root=tempfile.mkdtemp()))
        lane_repo.bind(pool)

        print("\n  end to end: spawn resolves the setting and stamps the record\n")
        models.write_engine_settings(platform="claude")
        models.write_worker_engine_settings(
            override=True, tiers={"light": "", "standard": "codex", "deep": ""})
        ok, label = pool.spawn("codextask", "do the thing", model="standard",
                               title="Codex task")
        check("spawn accepted", ok, True)
        time.sleep(0.2)
        rec = pool.store.load(label)
        check("the record's platform is codex, not the session's claude",
              rec.platform, "codex")
        check("no fallback — codex was actually available", rec.platform_fallback, "")
        check("bridge_for was called with platform=codex",
              platforms_asked[-1], "codex")
        check("bridge_for's model/effort came from the codex adapter",
              pool.get(label).bridge.kw.get("model"), "gpt-5.6-terra")

        print("\n  the --engine escape hatch overrides the setting\n")
        models.write_worker_engine_settings(override=False, tiers={})
        ok, label2 = pool.spawn("overridden", "do another thing",
                                title="Overridden task", platform="codex")
        check("spawn accepted", ok, True)
        time.sleep(0.2)
        rec2 = pool.store.load(label2)
        check("the explicit --engine wins over the (inheriting) setting",
              rec2.platform, "codex")
        check("...and the ask itself is recorded, not just the resolution",
              rec2.platform_override, "codex")

        print("\n  an unavailable --engine degrades, visibly, on the record\n")
        ok, label3 = pool.spawn("badengine", "do a third thing",
                                title="Bad engine", platform="nonexistent")
        check("spawn still succeeds — a bad engine degrades, never refuses",
              ok, True)
        time.sleep(0.2)
        rec3 = pool.store.load(label3)
        check("falls back to claude", rec3.platform, "claude")
        check("...and the fallback note is on the record",
              bool(rec3.platform_fallback), True)
        q = pool.query(label3, reconcile=False)
        check("...and in query() too, so it can be spoken out loud",
              bool(q.get("platform_fallback")), True)

        print("\n  a queued --engine is held, then reaches the bridge at run time\n")
        ok, qlabel = pool.queue_task("queuedcodex", "later work",
                                     title="Queued codex", platform="codex")
        check("queue accepted", ok, True)
        qrec = pool.store.load(qlabel)
        check("nothing resolved yet — queueing is free", qrec.platform, "")
        check("but the ask is already on the record", qrec.platform_override, "codex")
        ok, _detail = pool.run_queued(qlabel)
        check("run_queued spawns", ok, True)
        time.sleep(0.2)
        check("...and the queued --engine reached the bridge",
              pool.store.load(qlabel).platform, "codex")
    finally:
        workers.bridge_for = real_bridge_for
        cli_discovery.auth_for = real_auth_for
        models.write_engine_settings(platform=restore)
        models.write_worker_engine_settings(
            override=False, tiers={"light": "", "standard": "", "deep": ""})


def engine_switch_click() -> None:
    """Engine switching: the Settings click is the user's choice, so
    the setting and every inheriting worker move at once; the LIVE
    conversation's bridge keeps resolving its own engine until the context
    swap installs the replacement. (The research note proposed holding the
    setting until install; the build writes it at the click — see the
    handover for why.)"""
    from types import SimpleNamespace
    from vori import ctxswap, models
    from vori.cli_bridge import ClaudeBridge
    from vori.session import VoiceSession

    print("\n  an engine switch: the click moves the setting, the swap moves the talk\n")
    restore = models.read_engine_settings()["platform"]
    try:
        models.write_engine_settings(platform="claude")
        models.write_worker_engine_settings(
            override=False, tiers={"light": "", "standard": "", "deep": ""})
        live = ClaudeBridge(on_text=lambda t: None)
        live.proc = SimpleNamespace(poll=lambda: None, pid=0)
        before = live.model
        sess = SimpleNamespace(bridge=live)
        sess._ctxswap = ctxswap.SwapController(sess)     # never started
        ok, why = VoiceSession._set_engine_platform(sess, "codex")
        check("the act succeeds and says it moves at the next pause",
              ok and "next pause" in why, True)
        check("the swap is armed onto codex", sess._ctxswap.target, "codex")
        check("an inheriting worker lands on codex from the click",
              models.platform_for_worker("standard")[0], "codex")
        live.stop = lambda: None
        live.start = lambda: None
        live.restart()
        check("the live Claude bridge restarts on its own model meanwhile",
              live.model, before)
        check("resolution for the live bridge's platform is unchanged",
              models.resolve(models.MAIN, platform=live.platform), before)
    finally:
        models.note_engine_switch(None)
        models.write_engine_settings(platform=restore)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="vori-dualstack-test-") as tmp:
        os.environ["VORI_HOME"] = tmp
        (Path(tmp) / "vault" / "settings").mkdir(parents=True)
        platform_functions()
        auth_precheck()
        end_to_end_spawn()
        engine_switch_click()

    failed = _results.count(False)
    total = len(_results)
    print(f"\n  {total - failed}/{total} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
