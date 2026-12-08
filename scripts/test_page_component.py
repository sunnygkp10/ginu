"""The `page` component's three renderers and its door check (htmlpad
design §1, §12, task 1.5).

Run:  python scripts/test_page_component.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori import components  # noqa: E402
from vori.pages import check, component, store  # noqa: E402

FIXTURE = ROOT / "scripts" / "fixtures" / "pages" / "review.html"


class PageComponent(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self.tmp.name
        frag = FIXTURE.read_text(encoding="utf-8")
        _, man = check.validate(frag)
        self.pid = store.save(frag, man)
        self.obj = component.resolve(self.pid)

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._old
        self.tmp.cleanup()

    def test_in_vocabulary_and_parses(self) -> None:
        self.assertIn("page", components.VOCABULARY)
        import json
        self.assertEqual(components.parse(json.dumps(self.obj))["page"], self.pid)

    def test_render_is_the_plain_form_in_a_panel(self) -> None:
        from rich.console import Console
        panel = components.render(self.obj)
        self.assertIsNotNone(panel)
        console = Console(width=100, record=True, color_system=None)
        console.print(panel)
        out = console.export_text()
        self.assertIn("Review: token refresh", out)
        self.assertIn("Unbounded retry", out)
        self.assertNotIn("<section", out)

    def test_to_plain(self) -> None:
        plain = components.to_plain(self.obj)
        self.assertTrue(plain.startswith("— Review: token refresh —\n# Review: token refresh"))
        self.assertIn("## Risks", plain)

    def test_mobile_refusal(self) -> None:
        self.assertIsNone(components.mobile_refusal(self.obj))
        for bad in ({**self.obj, "page": "p-00000000"}, {**self.obj, "page": "../x"},
                    {**self.obj, "version": 2}, {**self.obj, "version": "1"}):
            with self.subTest(bad=bad):
                why = components.mobile_refusal(bad)
                self.assertIsNotNone(why)
                self.assertIn("page", why)

    def test_resolve_unknown(self) -> None:
        with self.assertRaises(store.PageMissing):
            component.resolve("p-00000000")


if __name__ == "__main__":
    unittest.main()
