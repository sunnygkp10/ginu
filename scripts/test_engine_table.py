#!/usr/bin/env python3
"""extensions/1.1 `enginestore` — `vori/models.py`'s engine table: a
registry of adapters keyed by platform id, and the persisted `engine:` key
in the vault's `settings/settings.yaml` (design.md §7).

Guards:
  - an empty/absent `engine:` key — every vault today — resolves
    `models.resolve`/`for_worker`/`reports_usage`/`known_spec` identically
    to the frozen-literal behaviour this replaces (the property that makes
    the change safe to land)
  - a stored override for one tier changes only that tier — the other two
    tiers, and role-default resolution that doesn't route through a tier,
    are untouched
  - a pinned row survives a write that would otherwise replace it (AG-14);
    `overwrite_pinned=True` is the one way to change it anyway
  - an unknown platform id falls back to `claude` and says so
    (`engine_status()`) rather than raising

Run:  python scripts/test_engine_table.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Deterministic baseline: no role override from whatever shell this runs in.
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


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import models
        from vori.storage import bootstrap

        print("\n  no vault at all: still resolves, never raises\n")
        check("resolve(MAIN) with nothing on disk", models.resolve(models.MAIN), "opus")
        check("for_worker('light') with nothing on disk", models.for_worker("light"), "haiku")

        report = bootstrap.start(skip_lock=True)
        vault = report.vault.path
        settings_file = vault / "settings" / "settings.yaml"
        # The skeleton declares its defaults rather than shipping `{}`
        # (ON-29, onboarding design §10.1). `engine.platform` is among
        # them, so the check is no longer "no engine key" but "the engine
        # key says exactly what defaults.py says it says".
        import yaml as _yaml

        from vori.storage import defaults
        check("skeleton settings.yaml is the declared defaults",
              _yaml.safe_load(settings_file.read_text()), defaults.merged({}))

        print("\n  empty engine key: byte-identical to the old frozen literal\n")
        empty = models.read_engine_settings()
        check("platform defaults to claude", empty["platform"], "claude")
        check("all four rows (conversation + three tiers) empty and unpinned",
              empty["rows"], {
                  "conversation": {"alias": None, "pinned": False, "effort": None},
                  "light": {"alias": None, "pinned": False, "effort": None},
                  "standard": {"alias": None, "pinned": False, "effort": None},
                  "deep": {"alias": None, "pinned": False, "effort": None},
              })
        check("cli_version defaults empty", empty["cli_version"], "")
        check("mapped_at defaults None", empty["mapped_at"], None)

        check("resolve(MAIN) == opus", models.resolve(models.MAIN), "opus")
        check("resolve(WORKER) == sonnet", models.resolve(models.WORKER), "sonnet")
        check("resolve(SUMMARY) == haiku", models.resolve(models.SUMMARY), "haiku")
        check("for_worker('') == worker default", models.for_worker(""), "sonnet")
        check("for_worker('light') == haiku", models.for_worker("light"), "haiku")
        check("for_worker('standard') == sonnet", models.for_worker("standard"), "sonnet")
        check("for_worker('deep') == opus", models.for_worker("deep"), "opus")
        check("for_worker('fable') passes through an adapter alias",
              models.for_worker("fable"), "fable")
        check("reports_usage() is True", models.reports_usage(), True)
        check("known_spec('light') is True", models.known_spec("light"), True)
        check("known_spec('made-up') is False", models.known_spec("made-up"), False)
        check("models.ADAPTER is the unmodified CLAUDE adapter",
              models.ADAPTER is models.CLAUDE, True)
        status = models.engine_status()
        check("engine_status: platform claude, no fallback",
              (status["platform"], status["fallback"]), ("claude", None))

        print("\n  an override for one tier changes only that tier\n")
        models.write_engine_settings(
            rows={"standard": {"alias": "custom-standard", "pinned": True}})
        check("standard now resolves to the override",
              models.for_worker("standard"), "custom-standard")
        check("light is untouched", models.for_worker("light"), "haiku")
        check("deep is untouched", models.for_worker("deep"), "opus")
        check("known_spec sees the overridden alias as a tier match",
              models.known_spec("standard"), True)
        check("role-default resolve(WORKER) is unaffected — a different axis "
              "(role vs. tier) per the adapter's own `roles` declaration",
              models.resolve(models.WORKER), "sonnet")
        stored = models.read_engine_settings()
        check("the override round-trips as pinned",
              stored["rows"]["standard"], {"alias": "custom-standard", "pinned": True, "effort": None})
        check("the other two rows are still empty",
              (stored["rows"]["light"], stored["rows"]["deep"]),
              ({"alias": None, "pinned": False, "effort": None}, {"alias": None, "pinned": False, "effort": None}))

        print("\n  a pinned row survives a write that would otherwise replace it\n")
        models.write_engine_settings(
            rows={"standard": {"alias": "auto-mapped-standard", "pinned": False}})
        check("the pinned row is untouched by a plain write",
              models.read_engine_settings()["rows"]["standard"],
              {"alias": "custom-standard", "pinned": True, "effort": None})
        check("...and resolution still reflects the pin",
              models.for_worker("standard"), "custom-standard")

        models.write_engine_settings(
            rows={"standard": {"alias": "auto-mapped-standard", "pinned": False}},
            overwrite_pinned=True)
        check("overwrite_pinned=True is the one way to change it anyway",
              models.read_engine_settings()["rows"]["standard"],
              {"alias": "auto-mapped-standard", "pinned": False, "effort": None})

        print("\n  an unrelated top-level settings key survives an engine write\n")
        import yaml
        data = yaml.safe_load(settings_file.read_text()) or {}
        data["extensions"] = {"auto_update": True}
        settings_file.write_text(yaml.safe_dump(data, sort_keys=False))
        models.write_engine_settings(cli_version="1.2.3")
        after = yaml.safe_load(settings_file.read_text())
        # The user's own value is what must survive. The rest of the
        # extensions block arrives because every settings reader now goes
        # through defaults.merged() (§10.1) — the same bytes migration
        # 0002 writes, so an engine write persisting them changes nothing
        # about behaviour.
        check("the user's extensions value survives an engine-only write",
              after.get("extensions", {}).get("auto_update"), True)
        check("...and the rest of the block is the declared default",
              {k: v for k, v in after.get("extensions", {}).items()
               if k != "auto_update"},
              {k: v for k, v in defaults.SETTINGS_DEFAULTS["extensions"].items()
               if k != "auto_update"})
        check("cli_version landed", after["engine"]["platforms"]["claude"]["cli_version"], "1.2.3")

        print("\n  an unknown platform id falls back to claude, and says so\n")
        models.write_engine_settings(platform="codex-cli")
        status = models.engine_status()
        check("falls back to claude", status["platform"], "claude")
        check("names the unknown platform rather than swallowing it",
              "codex-cli" in (status["fallback"] or ""), True)
        check("resolve still works rather than raising",
              models.resolve(models.MAIN), "opus")
        check("for_worker still honours the surviving tier override",
              models.for_worker("standard"), "auto-mapped-standard")
        check("ADAPTER (module __getattr__) reflects the fallback, not a raise",
              models.ADAPTER.name, "claude")

        print()
        failed = _results.count(False)
        total = len(_results)
        print(f"{total - failed}/{total} passed")
        return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
