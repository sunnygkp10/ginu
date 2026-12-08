"""Engine safety regressions; isolated settings, no real CLIs or vault writes."""
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vori import models, engine_automap, cli_discovery
from vori.session import VoiceSession


class EngineRepairs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "settings.yaml"
        self.path.write_text("{}")
        patcher = patch.object(models, "_settings_path", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def grounded(self, name="codex"):
        """Registry patch: `name` declared, but with no live bridge.

        Codex has one now, so the degrade rule needs a subject that does not.
        Driving these checks off a grounded adapter keeps them about the rule
        — a stored platform that cannot run falls back rather than raising —
        instead of about Codex's build status, which is what let them all go
        stale when the bridge landed.
        """
        return patch.dict(models.REGISTRY,
                          {name: replace(models.REGISTRY[name], live_bridge=False)})

    def test_codex_is_selectable_now_the_bridge_exists(self):
        with patch.object(engine_automap, "remap_async") as remap:
            ok, reason = VoiceSession._set_engine_platform(object(), "codex")
        self.assertTrue(ok, reason)
        self.assertEqual(models.read_engine_settings()["platform"], "codex")
        self.assertEqual(models.engine_status(),
                         {"platform": "codex", "fallback": None})
        self.assertIsNone(models.engine_slice_view()["platform_reasons"]["codex"])
        remap.assert_called()

    def test_missing_bridge_refuses_without_writes_or_mapping(self):
        before = self.path.read_bytes()
        with self.grounded(), patch.object(engine_automap, "remap_async") as remap:
            ok, reason = VoiceSession._set_engine_platform(object(), "codex")
            self.assertFalse(ok)
            self.assertIn("codex", reason)
            self.assertIn("bridge", reason)
            self.assertEqual(before, self.path.read_bytes())
            remap.assert_not_called()
            self.assertIn("bridge",
                          models.engine_slice_view()["platform_reasons"]["codex"])

    def test_previously_saved_codex_cannot_resolve_into_claude(self):
        models.write_engine_settings(platform="codex")
        with self.grounded():
            self.assertEqual(models.resolve(models.MAIN),
                             models.CLAUDE.roles[models.MAIN])
            self.assertIn("bridge", models.engine_status()["fallback"])
            self.assertEqual(models.engine_slice_view()["platform"], "claude")
            with patch.object(engine_automap, "_run") as run:
                result = engine_automap.remap(engine_automap.MANUAL)
            self.assertEqual(result["state"], "failed")
            run.assert_not_called()

    def test_legacy_boot_falls_back_with_claude_rows_without_writing(self):
        self.path.write_text(yaml.safe_dump({"engine": {"platform": "codex",
            "rows": {"light": {"alias": "legacy-claude-pin", "pinned": True}}}}))
        before = self.path.read_bytes()
        with self.grounded(), patch.object(models, "write_engine_settings",
                                           side_effect=AssertionError("boot wrote")):
            self.assertEqual(models.resolve(models.MAIN), "opus")
            self.assertEqual(models.for_worker("light"), "legacy-claude-pin")
            view = models.engine_slice_view()
            self.assertEqual(view["rows"]["light"]["alias"], "legacy-claude-pin")
            self.assertEqual(view["stored_platform"], "codex")
            self.assertIn("bridge", view["fallback"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_pins_and_mapping_metadata_are_platform_local(self):
        models.write_engine_settings(rows={"light": {"alias": "claude-pin", "pinned": True}},
                                     cli_version="claude-v", mapped_at=1)
        models.write_engine_settings(platform="codex")
        codex = models.read_engine_settings()
        self.assertIsNone(codex["rows"]["light"]["alias"])
        self.assertEqual(codex["cli_version"], "")
        models.write_engine_settings(rows={"standard": {"alias": "codex-pin", "pinned": True}})
        models.write_engine_settings(platform="claude")
        claude = models.read_engine_settings()
        self.assertEqual(claude["rows"]["light"]["alias"], "claude-pin")
        self.assertIsNone(claude["rows"]["standard"]["alias"])
        self.assertEqual(claude["cli_version"], "claude-v")
        self.assertEqual(models.read_engine_settings(for_platform="codex")["rows"]["standard"]["alias"], "codex-pin")

    def test_legacy_rows_migrate_to_claude_even_with_codex_selected(self):
        self.path.write_text(yaml.safe_dump({"unrelated": {"keep": True}, "engine": {
            "platform": "codex", "rows": {"deep": {"alias": "old-pin", "pinned": True}},
            "cli_version": "2.1.261", "mapped_at": 123,
        }}))
        before = self.path.read_bytes()
        self.assertIsNone(models.read_engine_settings()["rows"]["deep"]["alias"])
        self.assertEqual(self.path.read_bytes(), before)
        models.write_engine_settings(for_platform="codex", cli_version="0.154.0")
        data = yaml.safe_load(self.path.read_text())
        self.assertEqual(data["unrelated"], {"keep": True})
        self.assertNotIn("rows", data["engine"])
        legacy = data["engine"]["platforms"]["claude"]
        self.assertEqual(legacy["rows"]["deep"], {"alias": "old-pin", "pinned": True})
        self.assertEqual(legacy["mapped_at"], 123)

    def test_background_mapping_cannot_write_into_new_selection(self):
        models.write_engine_settings(platform="codex")
        models.write_engine_settings(for_platform="claude", rows={"light": {"alias": "auto-claude"}})
        self.assertEqual(models.read_engine_settings()["platform"], "codex")
        self.assertIsNone(models.read_engine_settings()["rows"]["light"]["alias"])

    def test_default_models_are_separate_from_pins(self):
        models.write_engine_settings(rows={"standard": {"alias": "user-model", "pinned": True}})
        rows = models.engine_slice_view()["rows"]
        self.assertEqual(rows["light"]["default_model"], "haiku")
        self.assertIsNone(rows["light"]["alias"])
        self.assertEqual(rows["standard"]["default_model"], "sonnet")
        self.assertEqual(rows["standard"]["alias"], "user-model")

    def test_single_model_limitation_is_exposed_without_changing_selection(self):
        view = models.engine_slice_view()
        # Neither shipped platform collapses to one model any more: Codex maps
        # every tier to its own, so there is no limitation left to report.
        self.assertIsNone(view["platform_models"]["codex"]["single_model"])
        self.assertIsNone(view["platform_models"]["claude"]["single_model"])
        self.assertEqual(view["platform_models"]["claude"]["apex"], "fable")
        self.assertEqual(view["platform_models"]["codex"]["apex"],
                         models.CODEX.tiers[models.APEX])
        # The reporting path still has to work for a CLI that genuinely does
        # declare one model everywhere, or the screen would show three
        # identical rows and explain nothing.
        one = replace(models.CODEX,
                      tiers={tier: "only-model" for tier in models.CODEX.tiers},
                      roles={role: "only-model" for role in models.CODEX.roles})
        with patch.dict(models.REGISTRY, {"codex": one}):
            self.assertEqual(
                models.engine_slice_view()["platform_models"]["codex"]["single_model"],
                "only-model")

    def test_seed_never_spawns_cli_processes(self):
        from vori.state import settingspen
        from unittest.mock import Mock
        cli_discovery.reset_for_tests()
        with patch.object(cli_discovery, "probe", side_effect=AssertionError("seed probed")), \
             patch.object(cli_discovery.subprocess, "run") as run:
            settingspen._seed(Mock())
        run.assert_not_called()
        self.assertIsNone(cli_discovery.snapshot()["claude"]["installed"])

    def test_refresh_returns_while_probe_is_blocked_and_coalesces_requests(self):
        cli_discovery.reset_for_tests()
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()

        def slow_probe(**kwargs):
            entered.set()
            release.wait(5)

        def publish():
            if not cli_discovery.refresh_state()["running"]:
                finished.set()

        with patch.object(cli_discovery, "probe", side_effect=slow_probe) as probe, \
             patch.object(cli_discovery, "_publish", side_effect=publish):
            try:
                self.assertTrue(cli_discovery.refresh_async()[0])
                self.assertTrue(entered.wait(2))
                self.assertTrue(cli_discovery.refresh_state()["running"])
                self.assertFalse(cli_discovery.refresh_async()[0])
                probe.assert_called_once_with(force=True)
            finally:
                release.set()
                self.assertTrue(finished.wait(2))
        self.assertFalse(cli_discovery.refresh_state()["running"])

    def test_empty_version_output_is_unknown(self):
        # The version args come from the CLI table now (onboarding design
        # §8.1) rather than being hard-coded inside `_version`, so they are
        # passed in — a CLI that spells it `-v` is a row, not a branch.
        with patch.object(cli_discovery, "_run", return_value=(0, "")):
            self.assertEqual(cli_discovery._version("unused", ("--version",)), "")


if __name__ == "__main__":
    unittest.main()
