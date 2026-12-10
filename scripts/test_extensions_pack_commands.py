#!/usr/bin/env python3
"""A pack's shell commands are shown, and do not run until they are turned on.

Whatever in an installed definition can run a command on this machine — a
trigger or a hook, an integration — arrives switched off, however the pack
spelled it, and the install preview lists every command word for word.

Run:  python scripts/test_extensions_pack_commands.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_HOME = tempfile.TemporaryDirectory()
os.environ["VORI_HOME"] = _HOME.name
for _k in ("VORI_CLAUDE_SKILLS", "VORI_CLAUDE_JSON", "VORI_CLAUDE_DESKTOP_CONFIG"):
    os.environ[_k] = os.path.join(_HOME.name, _k)

import yaml  # noqa: E402

from vori.extensions import boot, hooks, install, integrations, packs, triggers  # noqa: E402,F401
from vori.storage import bootstrap  # noqa: E402
from vori.storage.writer import VaultWriter  # noqa: E402

STAMP = "2026-09-07T10:00:00Z"
WRITER = VaultWriter(bootstrap.start(skip_lock=True).vault)
MISSING = object()


def row(kind: str, slug: str, enabled=True, **fields) -> dict:
    env = {"schema_version": 1, "kind": kind, "slug": slug, "name": slug,
           "use_when": "a fixture", "enabled": enabled, "system": False,
           "products": [], "auto_update": "inherit", "created": STAMP,
           "updated": STAMP, **fields}
    if enabled is MISSING:
        del env["enabled"]
    return {"kind": kind, "slug": slug, "format": "yaml",
            "body": yaml.safe_dump(env, sort_keys=False)}


def trigger(slug: str, enabled=True, run: str = "touch marker", source=None) -> dict:
    return row("trigger", slug, enabled,
               trigger_source=source or {"kind": "schedule", "cron": "* * * * *"},
               condition={"kind": "script", "run": run},
               action={"kind": "task", "brief": "x"})


def server(slug: str, enabled=True) -> dict:
    return row("integration", slug, enabled, integration_kind="mcp",
               mcp={"transport": "stdio", "command": "npx", "args": ["-y", "a pkg"]})


def pack(*items) -> dict:
    return {"format": "vori.pack", "schema_version": 1, "name": "P", "slug": "p",
            "exported_at": STAMP, "source": "", "items": list(items), "requires": []}


def put(*items, **kw) -> packs.PackReceipt:
    return packs.install_pack(pack(*items), writer=WRITER, **kw)


class Commands(unittest.TestCase):
    def test_a_trigger_arrives_off_however_it_was_spelled(self):
        for i, enabled in enumerate((True, MISSING, "yes", "on", 1, None)):
            with self.subTest(enabled=enabled):
                put(trigger(f"t{i}", enabled))
                self.assertIs(triggers.get_trigger(f"t{i}")["enabled"], False)

    def test_a_hook_arrives_off(self):
        put(trigger("h", source={"kind": "hook", "event": "session.pre_turn"}))
        self.assertIs(triggers.get_trigger("h")["enabled"], False)

    def test_replacing_one_that_was_on_turns_it_off(self):
        put(trigger("r"))
        triggers.update_trigger("r", {"enabled": True}, writer=WRITER, actor="user")
        self.assertIs(triggers.get_trigger("r")["enabled"], True)
        put(trigger("r", run="touch other"), resolutions={"trigger:r": "replace"})
        self.assertIs(triggers.get_trigger("r")["enabled"], False)

    def test_an_integration_arrives_off(self):
        put(server("s"))
        self.assertIs(integrations.get_integration("s")["enabled"], False)

    def test_the_receipt_says_so_and_quotes_the_command(self):
        said = " ".join(put(trigger("q", run="echo one | sh"), server("q2")).clamps)
        self.assertIn("echo one | sh", said)
        self.assertIn("npx -y 'a pkg'", said)
        self.assertIn("off", said)

    def test_the_preview_lists_every_command_before_anything_is_written(self):
        doc = pack(trigger("p1", run="echo one | sh"), server("p2"))
        rows = {r["slug"]: r for r in packs.install_plan_preview(doc)["rows"]}
        self.assertEqual(rows["p1"]["runs"], ["echo one | sh"])
        self.assertEqual(rows["p2"]["runs"], ["npx -y 'a pkg'"])
        self.assertIsNone(triggers.get_trigger("p1"))

    def test_one_already_installed_has_nothing_new_to_show(self):
        put(trigger("w", enabled=False))
        got = packs.install_plan_preview(pack(trigger("w", enabled=False)))["rows"][0]
        self.assertEqual((got["verdict"], got["runs"]), ("identical", []))


if __name__ == "__main__":
    unittest.main()
