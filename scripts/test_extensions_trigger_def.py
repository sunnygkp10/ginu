#!/usr/bin/env python3
"""extensions/33 — the Triggers area module, definition half
(`vori/extensions/triggers.py`, Extensions design §3.4, implementation
task 33 `triggerdef`).

Guards, the spec's own list first:
  - CRUD round-trips: create, read back, list, update, delete
  - the six runtime-state fields (`last_fired_at`, `next_due_at`,
    `consecutive_errors`, `current_interval_s`, `last_seen_commit`,
    `paused_reason`) never appear in the written vault file — checked one
    field at a time, both when handed to create and to update, and by
    reading the raw bytes on disk rather than trusting the returned row
  - the references scanner (`scan_references`, task 14's
    `register_referrer` contract) reports a trigger that names a given
    agent slug, and nothing when asked about an unrelated one

Run:  python scripts/test_extensions_trigger_def.py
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


def refused(fn, code: str | None = None) -> str:
    """Run `fn`, returning the `HandlerError` message, or '' if it did not
    raise one. `code`, when given, is checked too."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


SCHEDULE_FIELDS = {
    "name": "Nightly digest",
    "use_when": "runs once a night to summarise what happened",
    "trigger_source": {"kind": "schedule", "interval_s": 300, "catch_up": True},
    "action": {"kind": "task", "agent": "janitor", "brief": "write the nightly digest"},
}

FILE_CHANGE_FIELDS = {
    "name": "Repo watcher",
    "use_when": "notices when the content repo moves",
    "trigger_source": {"kind": "file_change", "target": "/tmp/some-repo", "poll_s": 60},
    "condition": {"kind": "script", "run": "true"},
    "action": {"kind": "call", "verb": "ext skill check", "args": {}},
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import envelope
        from vori.extensions import index as ext_index
        from vori.extensions import trigger_state
        from vori.extensions import triggers
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        vault = report.vault.path

        # ── CRUD round-trips ─────────────────────────────────────────────
        print("a schedule trigger: create, read back, list")
        row = triggers.create_trigger(dict(SCHEDULE_FIELDS), writer=w, actor="test")
        check("create returns the row", row["name"] == "Nightly digest", row)
        check("slug derived from name", row["slug"] == "nightly-digest", row["slug"])
        check("kind is trigger — the area", row["kind"] == "trigger")
        check("source persisted", row["trigger_source"] == SCHEDULE_FIELDS["trigger_source"], row["trigger_source"])
        check("action persisted", row["action"] == SCHEDULE_FIELDS["action"], row["action"])
        check("condition defaults to None", row["condition"] is None)
        check("mode defaults to watching", row["mode"] == "watching")

        fetched = triggers.get_trigger("nightly-digest")
        row_no_warnings = {k: v for k, v in row.items() if k != "warnings"}
        check("get agrees with create", fetched == row_no_warnings, (fetched, row_no_warnings))
        check("list includes it",
              "nightly-digest" in [r["slug"] for r in triggers.list_triggers()])

        print("\na file_change trigger with a condition: create, update, delete")
        fc = triggers.create_trigger(dict(FILE_CHANGE_FIELDS), writer=w, actor="test")
        check("created", fc["slug"] == "repo-watcher", fc["slug"])
        check("condition persisted", fc["condition"] == FILE_CHANGE_FIELDS["condition"])

        updated = triggers.update_trigger(
            "repo-watcher", {"trigger_source": {**fc["trigger_source"], "poll_s": 120}, "enabled": False},
            writer=w, actor="test")
        check("update changed poll_s", updated["trigger_source"]["poll_s"] == 120, updated["trigger_source"])
        check("update changed enabled", updated["enabled"] is False)
        check("update left the condition alone",
              updated["condition"] == FILE_CHANGE_FIELDS["condition"])

        msg = refused(lambda: triggers.update_trigger(
            "repo-watcher", {"slug": "renamed"}, writer=w, actor="test"), "invalid")
        check("slug cannot be changed", msg != "" and "slug" in msg, msg)

        triggers.delete_trigger("repo-watcher", writer=w, actor="test")
        check("delete removed it", triggers.get_trigger("repo-watcher") is None)
        check("…and it is off the list too",
              "repo-watcher" not in [r["slug"] for r in triggers.list_triggers()])

        # ── validation: trigger_source/condition/action shape ────────────
        print("\nvalidation refuses malformed trigger_source, condition and action")
        msg = refused(lambda: triggers.create_trigger(
            {"name": "No source", "action": SCHEDULE_FIELDS["action"]},
            writer=w, actor="test"), "invalid")
        check("a missing trigger_source is refused", msg != "" and "trigger_source" in msg, msg)

        msg = refused(lambda: triggers.create_trigger(
            {"name": "Bad source kind",
             "trigger_source": {"kind": "webhook"}, "action": SCHEDULE_FIELDS["action"]},
            writer=w, actor="test"), "invalid")
        check("an unknown trigger_source.kind is refused ('webhook' is not TR-4's four)",
              msg != "" and "trigger_source.kind" in msg, msg)

        msg = refused(lambda: triggers.create_trigger(
            {"name": "No interval",
             "trigger_source": {"kind": "schedule"}, "action": SCHEDULE_FIELDS["action"]},
            writer=w, actor="test"), "invalid")
        check("a schedule with no interval_s is refused",
              msg != "" and "interval_s" in msg, msg)

        msg = refused(lambda: triggers.create_trigger(
            {"name": "No action", "trigger_source": SCHEDULE_FIELDS["trigger_source"]},
            writer=w, actor="test"), "invalid")
        check("a missing action is refused", msg != "" and "action" in msg, msg)

        msg = refused(lambda: triggers.create_trigger(
            {"name": "Shell call", "trigger_source": SCHEDULE_FIELDS["trigger_source"],
             "action": {"kind": "call", "verb": "rm -rf /"}},
            writer=w, actor="test"), "invalid")
        check("a call action naming a shell command is refused (TR-14)",
              msg != "" and "action.verb" in msg, msg)
        check("the refusal says a call is never a shell command",
              "never a shell command" in msg, msg)

        print("\na condition asking for a model judgement is refused at save (TR-7, task 3.2)")
        msg = refused(lambda: triggers.create_trigger(
            {"name": "Agent Condition", "trigger_source": SCHEDULE_FIELDS["trigger_source"],
             "condition": {"kind": "agent", "agent": "janitor"},
             "action": SCHEDULE_FIELDS["action"]},
            writer=w, actor="test"), "invalid")
        check("create refuses condition.kind: agent", msg != "" and "condition.kind" in msg, msg)
        check("the refusal names it a model judgement, not a cheap check",
              "model judgement" in msg, msg)
        check("the refusal points at the fix: put the agent in the action",
              "action" in msg, msg)
        check("nothing was written for the refused trigger",
              triggers.get_trigger("agent-condition") is None)

        msg = refused(lambda: triggers.update_trigger(
            "nightly-digest", {"condition": {"kind": "agent", "agent": "janitor"}},
            writer=w, actor="test"), "invalid")
        check("update refuses condition.kind: agent too — save-time means every save",
              msg != "" and "condition.kind" in msg and "model judgement" in msg, msg)
        check("nightly-digest is unchanged by the refused update",
              triggers.get_trigger("nightly-digest")["condition"] is None)

        print("\nan unknown agent/integration/workflow reference warns, never refuses")
        warned = triggers.create_trigger(
            {"name": "Names nobody yet", "trigger_source": SCHEDULE_FIELDS["trigger_source"],
             "action": {"kind": "task", "agent": "no-such-agent", "brief": "do a thing"}},
            writer=w, actor="test")
        check("it was created anyway", warned["slug"] == "names-nobody-yet")
        check("a warning was returned",
              any("no-such-agent" in x for x in warned["warnings"]), warned["warnings"])
        triggers.delete_trigger("names-nobody-yet", writer=w, actor="test")

        # ── runtime state never appears in the written vault file ───────
        print("\nTHE POINT: runtime-state fields never reach the vault file")
        for field, value in [
            ("last_fired_at", "2026-09-07T00:00:00Z"),
            ("next_due_at", "2026-09-07T00:05:00Z"),
            ("consecutive_errors", 3),
            ("current_interval_s", 3600),
            ("last_seen_commit", "abc123"),
            ("paused_reason", "too many errors"),
        ]:
            msg = refused(lambda field=field, value=value: triggers.create_trigger(
                {**SCHEDULE_FIELDS, "name": f"Smuggle {field}", field: value},
                writer=w, actor="test"), "invalid")
            check(f"create refuses {field}", msg != "" and field in msg, msg)
            check(f"…and nothing was written for it",
                  triggers.get_trigger(envelope.slugify(f"Smuggle {field}")) is None)

            msg = refused(lambda field=field, value=value: triggers.update_trigger(
                "nightly-digest", {field: value}, writer=w, actor="test"), "invalid")
            check(f"update refuses {field}", msg != "" and field in msg, msg)

        clean = triggers.create_trigger(
            {**SCHEDULE_FIELDS, "name": "Clean one"}, writer=w, actor="test")
        on_disk = (vault / "extensions" / "triggers" / "clean-one.yaml").read_text()
        for field in trigger_state.RUNTIME_FIELDS:
            check(f"{field} is not on the returned row", field not in clean,
                  clean.keys())
            check(f"{field} is not in the bytes written to the vault file",
                  field not in on_disk, on_disk)

        print("\ntrigger_state.py keeps runtime state out of the vault entirely")
        rec = trigger_state.update("clean-one", next_due_at="2026-09-08T00:00:00Z",
                                   consecutive_errors=0)
        check("triggers.json recorded it", rec["next_due_at"] == "2026-09-08T00:00:00Z", rec)
        check("the vault file is unchanged", (
            vault / "extensions" / "triggers" / "clean-one.yaml").read_text() == on_disk)
        check("the trigger definition still reads clean",
              "next_due_at" not in triggers.get_trigger("clean-one"))

        try:
            trigger_state.update("clean-one", made_up_field=1)
            check("an unknown runtime field is rejected", False)
        except ValueError as e:
            check("an unknown runtime field is rejected", "made_up_field" in str(e), str(e))

        triggers.delete_trigger("clean-one", writer=w, actor="test")
        check("delete clears the runtime record too",
              trigger_state.get("clean-one") == {}, trigger_state.get("clean-one"))

        # ── registration with task 5's index, under [standing watches] ──
        print("\nregisters with the shared index under [standing watches]")
        triggers.register()
        block = ext_index.extensions_mode()
        check("the trigger shows up under the watch section",
              "[standing watches" in block and "Nightly digest" in block, block)
        counts = ext_index.counts()
        check("counts include the trigger kind",
              counts.get("trigger", 0) >= 1, counts)

        # ── references scanner (task 14's register_referrer contract) ───
        print("\nscan_references reports a trigger naming an agent slug")
        hit = triggers.scan_references("agent", "janitor")
        check("nightly-digest names janitor in its action",
              "trigger:nightly-digest" in hit, hit)
        miss = triggers.scan_references("agent", "some-other-agent")
        check("an unrelated agent slug reports nothing", miss == [], miss)
        empty = triggers.scan_references("integration", "janitor")
        check("the same slug under the wrong kind reports nothing", empty == [], empty)

        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
