#!/usr/bin/env python3
"""extensions/39 — `ext trigger` verbs and the audit
(`vori/extensions/trigger_verbs.py`, `vori/extensions/audit.py`,
`vori/extensions/verbs.py`, Extensions design §2.12, §3.4, implementation
task 39 `triggerverbs`).

Guards, the task's own list first:
  - `ext trigger create|edit|delete|enable|disable` round-trip through
    `on_ext`, the same socket shape `_surface_action` already answers to
  - `on_ext` refuses a trigger write cleanly before a writer is registered
  - the audit surfaces a SYNTHETIC CROSS-AREA finding: a trigger naming a
    disabled agent — invisible to a trigger-only or an agent-only screen,
    visible the moment both areas' rows sit in the same pass
  - the audit surfaces a DISMISSED-WARNING item — a trigger whose cost
    warning was dismissed still shows up, `dismissed: true` and all,
    because that is the whole reason the audit exists (§2.12)
  - the flagship example from the design itself: a trigger firing an
    agent nothing else references, through an integration that has never
    probed ok
  - `--area` filters which areas the audit even looks at
  - THE POINT: the audit changes nothing — the vault tree, byte for byte,
    is identical before and after `ext audit` runs, whether called through
    `audit.run` directly or through the `on_ext` socket

Run:  python scripts/test_extensions_trigger_verbs.py
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def _seed_legacy_agent_condition_trigger(vault: Path, fields: dict) -> dict:
    """Write a trigger straight onto disk, bypassing `create_trigger`'s
    save-time validation — the only way an agent condition can reach the
    vault now that 3.2 refuses one at every save (`triggers.py`,
    `_validate_condition`). Stands in for a definition written before that
    refusal landed, which the audit must still be able to read and flag as
    costly (`_costly_schedule_findings`)."""
    from vori.extensions import envelope, triggers
    from vori.storage.schema import utcnow

    name = fields["name"]
    slug = envelope.new_slug(name, set())
    now = utcnow()
    env: dict = {
        "kind": triggers.KIND, "slug": slug, "name": name,
        "use_when": fields.get("use_when", ""), "enabled": True,
        "system": False, "products": [],
        "trigger_source": fields["trigger_source"],
        "condition": fields["condition"],
        "action": fields["action"],
        "schema_version": envelope.EXT_SCHEMA, "created": now, "updated": now,
    }
    if fields.get("dismissed_warnings") is not None:
        env["dismissed_warnings"] = fields["dismissed_warnings"]
    path = vault / "extensions" / "triggers" / f"{slug}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(envelope.render(env, "", "yaml"), encoding="utf-8")
    row = triggers.get_trigger(slug)
    assert row is not None
    return row


def _vault_snapshot(vault: Path) -> dict[str, str]:
    """Every file under the vault, relative path → content hash. What
    "writes nothing to the vault" is checked against — not just "no new
    file", but "not one existing byte moved either"."""
    out: dict[str, str] = {}
    for p in sorted(vault.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(vault))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import agents
        from vori.extensions import audit
        from vori.extensions import index as ext_index
        from vori.extensions import integration_probe
        from vori.extensions import integrations
        from vori.extensions import triggers
        # These fixtures file task-action triggers to test something else and
        # have no project vault; placement is covered by
        # test_trigger_placement_blocked.py.
        from vori.extensions import trigger_action as _ta
        _ta.placement_problem = lambda action: ("", "")
        from vori.extensions import verbs as ext_verbs
        from vori.state.registry import Registry
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        vault = report.vault.path

        # ── ext trigger *: on_ext refuses before a writer is registered ──
        print("on_ext refuses a trigger write before a writer is registered")
        reply = ext_verbs.on_ext({"action": "trigger-create",
                                  "fields": {"name": "Too Early"}})
        check("it fails cleanly", reply.get("ok") is False, reply)
        check("naming the reason", "writer" in reply.get("error", ""), reply)

        # ── wire it, the way vori/session.py does at boot ────────────────
        reg = Registry()
        ext_verbs.register(reg, writer=w)
        triggers.register()
        agents.register()
        integrations.register()
        check("triggers now advertises its five actions",
              ext_index._KINDS["trigger"].actions  # noqa: SLF001 — test-only peek
              == ("create", "edit", "delete", "enable", "disable"),
              ext_index._KINDS["trigger"].actions)

        SCHEDULE = {"kind": "schedule", "interval_s": 3600}

        # ── ext trigger create|edit|delete|enable|disable round-trip ─────
        print("\next trigger create|edit|delete|enable|disable, through on_ext")
        reply = ext_verbs.on_ext({"action": "trigger-create", "fields": {
            "name": "Roundtrip Check",
            "trigger_source": SCHEDULE,
            "action": {"kind": "task", "agent": "janitor", "brief": "check things"},
        }})
        check("create succeeds", reply.get("ok") is True, reply)
        slug = reply["item"]["slug"]
        check("slug derived", slug == "roundtrip-check", slug)

        reply = ext_verbs.on_ext({"action": "trigger-edit", "slug": slug,
                                  "patch": {"use_when": "checking things"}})
        check("edit succeeds", reply.get("ok") is True, reply)
        check("edit persisted", reply["item"]["use_when"] == "checking things")

        reply = ext_verbs.on_ext({"action": "trigger-disable", "slug": slug})
        check("disable succeeds", reply.get("ok") is True and reply["item"]["enabled"] is False, reply)

        reply = ext_verbs.on_ext({"action": "trigger-enable", "slug": slug})
        check("enable succeeds", reply.get("ok") is True and reply["item"]["enabled"] is True, reply)

        reply = ext_verbs.on_ext({"action": "trigger-delete", "slug": slug})
        check("delete succeeds", reply.get("ok") is True, reply)
        check("really gone", triggers.get_trigger(slug) is None)

        reply = ext_verbs.on_ext({"action": "trigger-edit", "slug": "no-such-trigger",
                                  "patch": {"use_when": "x"}})
        check("editing a missing trigger is a clean not_found",
              reply.get("ok") is False and reply.get("code") == "not_found", reply)

        # ── an empty audit is an honest empty audit ───────────────────────
        print("\nan audit over nothing finds nothing")
        empty = audit.run()
        check("no findings yet", empty["findings"] == [], empty["findings"])
        check("the label says so", "nothing" in empty["label"], empty["label"])

        # ── build the cross-area fixture ──────────────────────────────────
        print("\nbuilding a fixture that spans agents, integrations and triggers")
        helper = agents.create_agent({"name": "Helper Agent"}, writer=w, actor="test")
        watcher = agents.create_agent({"name": "Watcher Agent"}, writer=w, actor="test")
        old_bot = agents.create_agent({"name": "Old Bot", "enabled": False},
                                      writer=w, actor="test")
        flaky = integrations.create_integration(
            {"name": "Flaky API", "integration_kind": "command",
             "probe": {"run": "true"}, "repair": {"run": "true", "unattended": True}},
            writer=w, actor="test")

        # trigger #1: names a DISABLED agent — the synthetic cross-area
        # finding the task itself specifies.
        stale_trigger = triggers.create_trigger({
            "name": "Watch Old Bot",
            "trigger_source": SCHEDULE,
            "action": {"kind": "task", "agent": old_bot["slug"], "brief": "check it"},
        }, writer=w, actor="test")

        # trigger #2: fires `helper` (nothing else references it) through
        # `flaky` (never probed ok) — the design's own flagship example.
        flagship_trigger = triggers.create_trigger({
            "name": "Flagship Example",
            "trigger_source": SCHEDULE,
            "condition": {"kind": "integration", "integration": flaky["slug"]},
            "action": {"kind": "task", "agent": helper["slug"], "brief": "go"},
        }, writer=w, actor="test")

        # trigger #3: an agent-condition schedule under the cost threshold,
        # with the cost warning already dismissed once (TR-9) — the
        # dismissed-warning item. `create_trigger` now refuses an agent
        # condition outright (3.2, TR-7's narrowing to a cheap deterministic
        # check), so this is seeded straight onto disk, standing in for a
        # definition saved before that refusal landed — real data the audit
        # must still be able to see and flag. Uses `watcher`, not `helper`,
        # so it does not itself become a second referrer of `helper` and
        # mask the flagship trigger's "nothing else references it" finding
        # above.
        dismissed_trigger = _seed_legacy_agent_condition_trigger(vault, {
            "name": "Frequent Check",
            "trigger_source": {"kind": "schedule", "interval_s": 60},
            "condition": {"kind": "agent", "agent": watcher["slug"]},
            "action": {"kind": "task", "agent": watcher["slug"], "brief": "watch"},
            "dismissed_warnings": ["cost"],
        })

        check("flaky has never probed ok",
              integration_probe.status_of(flaky["slug"])["ever_ok"] is False)

        # ── snapshot the vault before the audit ever runs ────────────────
        before = _vault_snapshot(vault)

        # ── the audit, over every default area ────────────────────────────
        print("\next audit surfaces the cross-area findings")
        result = audit.run()
        findings = result["findings"]
        by_slug: dict[str, list[dict]] = {}
        for f in findings:
            by_slug.setdefault(f["slug"], []).append(f)

        stale = by_slug.get(stale_trigger["slug"], [])
        check("the disabled-agent reference is a stale finding",
              any(f["category"] == "stale" and "disabled" in f["message"]
                  and "Old Bot" in f["message"] for f in stale), stale)

        flagship = by_slug.get(flagship_trigger["slug"], [])
        check("the flagship trigger produced a finding", bool(flagship), flagship)
        check("it names the never-probed-ok integration",
              any("never probed ok" in f["message"] for f in flagship), flagship)
        check("it names the unreferenced agent",
              any("nothing else references" in f["message"] for f in flagship), flagship)

        dismissed = by_slug.get(dismissed_trigger["slug"], [])
        check("the dismissed-cost trigger produced a finding", bool(dismissed), dismissed)
        check("it is flagged dismissed",
              any(f["dismissed"] is True for f in dismissed), dismissed)
        check("it is categorised costly",
              any(f["category"] == "costly" for f in dismissed), dismissed)

        check("the label mentions a real count",
              str(len(findings)) in result["label"], result["label"])
        check("the component is a scratchpad-ready markdown object",
              result["component"]["type"] == "markdown"
              and "Old Bot" in result["component"]["text"], result["component"])

        # ── --area filters what the audit even looks at ──────────────────
        print("\n--area narrows the pass")
        agent_only = audit.run(["agent"])
        check("no trigger rows means no trigger-owned findings",
              not any(f["area"] == "trigger" for f in agent_only["findings"]),
              agent_only["findings"])

        # ── the on_ext socket answers the same way ────────────────────────
        print("\next audit through on_ext")
        reply = ext_verbs.on_ext({"action": "audit"})
        check("ok", reply.get("ok") is True, reply)
        check("same shape as calling audit.run directly",
              {f["slug"] for f in reply["findings"]} == set(by_slug), reply["findings"])

        reply = ext_verbs.on_ext({"action": "audit", "area": "trigger"})
        check("a single --area string is accepted",
              reply.get("ok") is True and reply["areas"] == ["trigger"], reply)

        reply = ext_verbs.on_ext({"action": "audit", "area": 5})
        check("a malformed --area is refused, not crashed",
              reply.get("ok") is False and reply.get("code") == "invalid", reply)

        # ── THE POINT: not one byte of the vault moved ───────────────────
        print("\nTHE POINT: the audit wrote nothing to the vault")
        after = _vault_snapshot(vault)
        check("same set of files", set(before) == set(after),
              (set(before) ^ set(after)))
        check("same bytes in every file", before == after,
              [k for k in before if before.get(k) != after.get(k)])
        check("at least the fixture files were actually there to protect",
              len(before) >= 5, before)

        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
