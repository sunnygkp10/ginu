"""The page kit's base stylesheet obeys the rules it imposes (htmlpad task 1.8).

`vori-web/src/pages/kit.css` (exported by `kitCss.ts`) is injected into every page ahead of the
builder's own style. If the kit itself needed a colour, a size or a face
the validator would refuse from a builder, pages and the kit would not be
one system — so the kit's CSS is run through the same page validator.

Run:  python scripts/test_page_kit_css.py
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori.pages import check  # noqa: E402

KIT = ROOT / "vori-web" / "src" / "pages" / "kit.css"


def kit_css() -> str:
    return KIT.read_text(encoding="utf-8")


def as_page(css: str) -> str:
    return (f'<article data-page="plain" data-title="Kit"><style>{css}</style>'
            f'<section id="a" data-label="A"><h2>A</h2></section></article>')


class KitCss(unittest.TestCase):
    def test_kit_passes_the_page_validator(self) -> None:
        css = kit_css()
        self.assertGreater(len(css), 2000)
        self.assertEqual([(r.rule, r.message) for r in check.check(as_page(css))], [])

    def test_kit_names_only_document_tokens_for_colour(self) -> None:
        css = kit_css()
        colours = set(re.findall(r"var\((--[\w-]+)\)", css))
        # --dur-*/--ease-*: the highlight's fade (task 2.8) — motion tokens
        # the frame's preamble resolves, never a colour.
        for name in colours:
            self.assertRegex(name, r"^--(doc|font|fs|space|radius|dur|ease)-")

    def test_the_check_would_catch_an_off_token_kit(self) -> None:
        bad = kit_css().replace("color: var(--doc-ink);", "color: var(--fg);", 1)
        self.assertIn("colour", {r.rule for r in check.check(as_page(bad))})

    def test_layout_classes_exist(self) -> None:
        css = kit_css()
        for cls in ("kit-card", "kit-code", "kit-risk-high", "kit-risk-medium", "kit-risk-low",
                    "kit-before-after", "kit-figure", "kit-callout"):
            self.assertIn(f".{cls}", css)
        self.assertIn("counter-increment: kit-section", css)
        self.assertIn("@media (max-width: 560px)", css)


if __name__ == "__main__":
    unittest.main()
