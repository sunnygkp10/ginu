#!/usr/bin/env python3
"""extensions/41 — the shared run-history page's backend half
(implementation task 41 `runhistory`).

RunHistory.tsx itself has no server: it reads `ext.runs`/`ext.run` (task
38's `runs.py`, already wired) and nothing here needed to change for that
half. What this guards is the two pieces task 41 actually adds:

  - `vori/triggers.py`'s `ext_activity.triggers` contribution
    (`activity_view`/`register`) — the data source for the attention
    panel's failing-trigger row (decision 17 §5.3): status derived from
    `trigger_state`, `last_outcome` read back from the run log task 38
    built
  - `TriggerVerbs.pause` and the `trigger-pause` door on `on_ext` — the
    pause button on that row, gated on an engine actually running rather
    than a silent no-op

Run:  python scripts/test_extensions_runhistory.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


TRIGGER_FIELDS = {
    "name": "Flaky Watcher",
    "use_when": "watches something that sometimes fails",
    "trigger_source": {"kind": "schedule", "interval_s": 300},
    "action": {"kind": "task", "agent": "janitor", "brief": "check it"},
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import triggers as engine_mod
        from vori.extensions import runs
        from vori.extensions import trigger_state
        from vori.extensions import triggers as trigger_defs
        from vori.extensions import verbs as ext_verbs
        from vori.extensions.trigger_verbs import TriggerVerbs
        from vori.state.registry import HandlerError, Registry
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        # Forced on rather than inherited: the offline runner sets
        # VORI_TRIGGERS=0 across the suite (a session boots the beat now),
        # and half of this file drives a real engine.
        from vori.config import CFG
        CFG.TRIGGERS = True

        report = bootstrap.start(skip_lock=True, seed=False)
        w = VaultWriter(report.vault)

        row = trigger_defs.create_trigger(dict(TRIGGER_FIELDS), writer=w, actor="test")
        slug = row["slug"]

        # ── activity_view: a clean trigger reads "watching" ────────────
        # "watching", not "waiting": task 40 landed the same row shape
        # with the product's own word, which the filter row, the detail
        # modal and format.ts all already say. One word, one meaning.
        print("activity_view: a trigger nobody has touched yet")
        rows = engine_mod.activity_view()["ext_activity"]["triggers"]
        check("one row, for the one trigger", len(rows) == 1, rows)
        check("status is watching", rows[0]["status"] == "watching", rows[0])
        check("no error streak", rows[0]["consecutive_errors"] == 0, rows[0])
        check("last_outcome is blank — nothing has run", rows[0]["last_outcome"] == "", rows[0])

        # ── a run lands in the log: activity_view reads its outcome back ──
        print("activity_view: last_outcome comes from the run log (task 38)")
        run_id = runs.start_run("trigger", slug, by="schedule")
        runs.record_step("trigger", slug, run_id, ok=True, condition_detail="True")
        runs.finish_run("trigger", slug, run_id, outcome="spawned", ref="task:abc123")
        rows = engine_mod.activity_view()["ext_activity"]["triggers"]
        check("last_outcome is the run's own outcome",
              rows[0]["last_outcome"] == "spawned", rows[0])

        # ── an error streak reads "error" ──────────────────────────────
        print("activity_view: an error streak reads as failing")
        trigger_state.update(slug, consecutive_errors=3, current_interval_s=1200)
        rows = engine_mod.activity_view()["ext_activity"]["triggers"]
        check("status is error", rows[0]["status"] == "error", rows[0])
        check("the streak carries through", rows[0]["consecutive_errors"] == 3, rows[0])

        # ── a paused_reason reads "paused", and wins over the streak ──────
        print("activity_view: a pause mark reads as paused, not error")
        trigger_state.update(slug, paused_reason="paused after 3 failed checks in a row")
        rows = engine_mod.activity_view()["ext_activity"]["triggers"]
        check("status is paused", rows[0]["status"] == "paused", rows[0])
        check("last_error carries the reason",
              "3 failed checks" in rows[0]["last_error"], rows[0])
        trigger_state.update(slug, paused_reason=None, consecutive_errors=0,
                             current_interval_s=None)

        # ── register() wires it into the façade the way every area does ──
        print("register() advertises the contribution through the façade")
        from vori import extensions as ext_facade

        ext_facade.reset_for_tests()
        try:
            engine_mod.register()
            check("registered under its own name",
                  "trigger_activity" in ext_facade.registered_areas(),
                  ext_facade.registered_areas())
            composed = ext_facade.compose()
            check("ext_activity.triggers is populated without a running engine",
                  len(composed["ext_activity"]["triggers"]) == 1,
                  composed["ext_activity"]["triggers"])
        finally:
            ext_facade.reset_for_tests()

        # ── TriggerVerbs.pause: refuses cleanly with no engine running ────
        print("TriggerVerbs.pause refuses when no engine is running this session")
        verbs = TriggerVerbs(writer=w)
        msg = ""
        try:
            verbs.pause(slug)
        except HandlerError as e:
            msg = e.message
        check("named, not a crash", "engine" in msg, msg)
        check("nothing was written", not trigger_state.get(slug).get("paused_reason"))

        # ── with the engine running, pause takes effect at once ──────────
        print("TriggerVerbs.pause takes effect through the running engine")
        eng = engine_mod.start(list_triggers=lambda: [dict(row)], tick_s=3600)
        try:
            check("an engine actually started", eng is not None)
            verbs.pause(slug, reason="paused from the attention panel")
            st = trigger_state.get(slug)
            check("paused_reason is set",
                  st.get("paused_reason") == "paused from the attention panel", st)
            rows = engine_mod.activity_view()["ext_activity"]["triggers"]
            check("activity_view reflects it immediately",
                  rows[0]["status"] == "paused", rows[0])
        finally:
            engine_mod.stop()
        trigger_state.clear(slug)
        trigger_state.update(slug, consecutive_errors=0)  # re-seed a clean record

        # ── the on_ext door (voice parity), and its writer-less path ──────
        print("on_ext trigger-pause reaches the same verb, no writer required")
        reg = Registry()
        ext_verbs.register(reg, writer=None)
        reply = ext_verbs.on_ext({"action": "trigger-pause", "slug": slug})
        check("it refuses when no engine is running, not because of the writer",
              reply.get("ok") is False and "engine" in reply.get("error", ""), reply)

        engine_mod.start(list_triggers=lambda: [dict(row)], tick_s=3600)
        try:
            reply = ext_verbs.on_ext({"action": "trigger-pause", "slug": slug,
                                      "reason": "paused by voice"})
            check("it succeeds with no writer registered", reply.get("ok") is True, reply)
            st = trigger_state.get(slug)
            check("the reason carried through",
                  st.get("paused_reason") == "paused by voice", st)
        finally:
            engine_mod.stop()

        reply = ext_verbs.on_ext({"action": "trigger-pause", "slug": ""})
        check("a blank slug refuses cleanly", reply.get("ok") is False, reply)

        # ── ext.runs / ext.run: the query pair RunHistory.tsx calls ───────
        print("ext.runs / ext.run: what the frontend actually reads")
        reg2 = Registry()
        runs.register(reg2)
        runs_reply = reg2.run_query("ext.runs", {"kind": "trigger", "slug": slug, "limit": 50})
        check("the earlier run comes back", len(runs_reply["runs"]) == 1, runs_reply)
        check("summarized with the outcome and condition result",
              runs_reply["runs"][0]["outcome"] == "spawned"
              and runs_reply["runs"][0]["condition_ok"] is True, runs_reply)

        run_reply = reg2.run_query(
            "ext.run", {"kind": "trigger", "slug": slug, "run_id": run_id})
        events = [e["event"] for e in run_reply["events"]]
        check("all three events, in order",
              events == ["run_started", "step_ok", "run_finished"], events)
        check("the finish event carries the ref RunHistory renders",
              run_reply["events"][-1]["ref"] == "task:abc123", run_reply["events"][-1])

        try:
            reg2.run_query(
                "ext.run",
                {"kind": "trigger", "slug": slug, "run_id": "no-such-run"})
            check("a missing run raises not_found", False, "it returned instead of raising")
        except HandlerError as e:
            check("a missing run raises not_found, never a body", e.code == "not_found", e.message)

    print()
    if FAILED:
        print(f"FAILED: {FAILED} check(s)")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 — surface the traceback, then the tally
        import traceback

        traceback.print_exc()
        print(f"\nFAILED: {FAILED} check(s), plus an uncaught exception above")
        sys.exit(1)
