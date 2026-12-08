#!/usr/bin/env python3
"""extensions/54 — `vori/extensions/settings_updates.py`: the Updates /
Schema / Modified-items settings sections (implementation task 54
`settingsupdates`; the extension decisions §5, §11-19).

Guards:
  - `auto_update` defaults off, `auto_migrate` defaults on, and each
    round-trips through `settings/settings.yaml` as one vault commit
  - the check-interval control edits `trigger:update-check` itself:
    "never" disables it (`enabled: False`) without touching its
    `trigger_source.interval_s`; a named preset re-enables it at that
    interval
  - `outstanding_migrations()` degrades to 0 without raising when task 53's
    module has not landed
  - `modified_items()` lists every `modified: true` row across kinds and
    nothing else
  - `modified_diff`/`revert_to_source` fetch a source, compare, and (for
    revert) write with one commit; an item with no addressable source
    (hand-authored, or `source.kind == "vori"`) refuses both, named

Run:  python scripts/test_extensions_settings_updates.py
"""
from __future__ import annotations

import os
import subprocess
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


def refused(fn, code: str | None = None) -> str:
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


STAMP = "2026-09-07T10:00:00Z"


def agent_text(slug: str, name: str, body: str, *, origin: str = "",
              source_kind: str = "file") -> str:
    lines = [
        "---",
        "schema_version: 1",
        "kind: agent",
        f"slug: {slug}",
        f"name: {name}",
        "use_when: a synthetic fixture",
        "enabled: true",
        "system: false",
        "products: []",
    ]
    if origin:
        if source_kind == "vori":
            lines += ["source:", "  kind: vori",
                      f"  origin_hash: {origin}", f"  installed_at: {STAMP}"]
        else:
            lines += ["source:", "  kind: file",
                      "  url: https://example.test/alpha.md",
                      f"  origin_hash: {origin}", f"  installed_at: {STAMP}"]
    lines += [
        "auto_update: 'inherit'",
        f"created: {STAMP}",
        f"updated: {STAMP}",
        "tier: standard",
        "mandate: code",
        "tools: []",
        "integrations: []",
        "skills: []",
        "output_surface: ''",
        "spoken: ''",
        "---",
        "",
        body,
        "",
    ]
    return "\n".join(lines)


def put(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def commits(vault: Path) -> int:
    out = subprocess.run(["git", "-C", str(vault), "rev-list", "--count", "HEAD"],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0)


def hash_of(text: str) -> str:
    from vori.extensions import envelope
    return envelope.body_hash(text)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import triggers as engine_mod
        from vori.extensions import agents as agents_area
        from vori.extensions import index as ext_index
        from vori.extensions import install
        from vori.extensions import settings_updates as su
        from vori.extensions import triggers as trigger_defs
        from vori.extensions import update_apply as ua
        from vori.extensions import update_check as uc
        from vori.storage import bootstrap
        from vori.storage import paths as storage_paths
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        vault = storage_paths.vault()
        w = VaultWriter(report.vault)
        agents_area.register()

        # ── the two switches ─────────────────────────────────────────────
        print("auto_update / auto_migrate defaults and round-trip")
        check("auto_update defaults off", su.auto_update_enabled() is False)
        check("auto_migrate defaults on", su.auto_migrate_enabled() is True)

        before = commits(vault)
        su.set_auto_update(True, writer=w, actor="test")
        check("auto_update now reads on", su.auto_update_enabled() is True)
        check("auto_migrate untouched by that write", su.auto_migrate_enabled() is True)
        check("one commit per switch write", commits(vault) == before + 1)

        su.set_auto_migrate(False, writer=w, actor="test")
        check("auto_migrate now reads off", su.auto_migrate_enabled() is False)
        check("auto_update untouched by that write", su.auto_update_enabled() is True)
        check("a second commit for the second write", commits(vault) == before + 2)

        # ── the check-interval control edits the trigger, not a new field ─
        print("\nthe check-interval control")
        uc.register()
        trigger_defs.register()

        settings = su.get_settings()
        check("the trigger is registered", settings["check_registered"] is True)
        check("enabled by default", settings["check_enabled"] is True)
        check("daily by default", settings["check_interval_s"] == 86400
              and settings["check_interval_preset"] == "daily", settings)

        su.set_check_interval("weekly", writer=w, actor="test")
        settings = su.get_settings()
        check("weekly sets 604800s and stays enabled",
              settings["check_interval_s"] == 604800 and settings["check_enabled"],
              settings)

        su.set_check_interval(None, writer=w, actor="test")
        trig = trigger_defs.get_trigger(uc.SLUG)
        settings = su.get_settings()
        check("'never' disables the trigger",
              trig["enabled"] is False and settings["check_enabled"] is False, trig)
        check("...without touching its interval",
              trig["trigger_source"]["interval_s"] == 604800, trig["trigger_source"])
        check("no next-check time while disabled", settings["next_check_at"] == 0.0)

        su.set_check_interval("daily", writer=w, actor="test")
        settings = su.get_settings()
        check("choosing a preset again re-enables it, at that interval",
              settings["check_enabled"] and settings["check_interval_s"] == 86400,
              settings)

        msg = refused(lambda: su.set_check_interval("fortnightly", writer=w))
        check("an unknown preset refuses rather than guessing",
              "fortnightly" in msg, msg)

        print("\ncheck now, with nothing registered that has a checkable source")
        result = su.check_now()
        check("no updates, nothing to fail on",
              result.get("outcome") == "started" and result.get("detail") == "no updates",
              result)

        print("\noutstanding_migrations degrades to 0 without task 53 landed")
        check("no migrate_apply module on this branch -> 0",
              su.outstanding_migrations() == 0)

        # ── modified items: one list, drawn from the one index ────────────
        print("\nmodified_items / modified_diff / revert_to_source")

        static_text = agent_text("static", "Static", "Static, hand-authored, no source.")
        put(vault, "extensions/agents/static.md", static_text)

        # vori-shipped (source.kind: vori, no url), then hand-edited — the
        # origin_hash was taken over the un-edited body, so it no longer
        # matches; there is still nothing to diff or revert *to*.
        teamwork_origin = hash_of(agent_text("teamwork", "Teamwork", "Teamwork, as shipped."))
        teamwork_text = agent_text("teamwork", "Teamwork", "Teamwork, hand-edited since shipping.",
                                   origin=teamwork_origin, source_kind="vori")
        put(vault, "extensions/agents/teamwork.md", teamwork_text)

        alpha_origin = hash_of(agent_text("alpha", "Alpha", "Alpha, as installed upstream."))
        alpha_text = agent_text("alpha", "Alpha", "Alpha, hand-edited locally.",
                                origin=alpha_origin)
        put(vault, "extensions/agents/alpha.md", alpha_text)

        subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(vault), "commit", "-m", "fixture"],
                       check=True, capture_output=True)

        rows = su.modified_items()
        modified_slugs = sorted(r["slug"] for r in rows)
        check("static (no source) is not modified: excluded",
              "static" not in modified_slugs, modified_slugs)
        check("alpha and teamwork (hash != origin_hash) both show as modified",
              modified_slugs == ["alpha", "teamwork"], modified_slugs)

        msg = refused(lambda: su.modified_diff("agent", "teamwork"), "unavailable")
        check("a vori-shipped item (no url) refuses to diff, named",
              "no addressable source" in msg, msg)
        msg = refused(lambda: su.revert_to_source("agent", "teamwork", writer=w), "unavailable")
        check("...and refuses to revert, for the same reason",
              "no addressable source" in msg, msg)

        upstream_text = agent_text("alpha", "Alpha", "Alpha, as installed upstream.")
        original_http_get = ua._http_get
        ua._http_get = lambda url, _t=upstream_text: _t
        try:
            diff = su.modified_diff("agent", "alpha")
            check("alpha's diff against its source is non-empty",
                  diff["identical"] is False and diff["diff"].strip() != "", diff)

            before = commits(vault)
            out = su.revert_to_source("agent", "alpha", writer=w, actor="test")
            check("revert reports it wrote something",
                  out["reverted"] is True and out["outcome"] in
                  (install.INSTALLED, install.REPLACED), out)
            check("one commit for the revert", commits(vault) == before + 1)
            check("the file on disk now matches upstream",
                  "Alpha, as installed upstream." in
                  (vault / "extensions/agents/alpha.md").read_text())

            row = ext_index.get("agent", "alpha")
            check("alpha now reads as unmodified", row is not None and row["modified"] is False,
                  row)

            again = su.revert_to_source("agent", "alpha", writer=w, actor="test")
            check("reverting an already-matching item is a no-op, said plainly",
                  again == {"reverted": False, "reason": "already matches its source"}, again)
        finally:
            ua._http_get = original_http_get

        msg = refused(lambda: su.modified_diff("agent", "does-not-exist"), "not_found")
        check("diffing a missing item is not_found", "does-not-exist" in msg, msg)

        engine_mod.unregister_system_trigger(uc.SLUG)

        print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all green'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
