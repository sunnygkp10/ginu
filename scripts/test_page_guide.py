"""The page guide, the template and the prompt line (htmlpad design §6.7,
task 1.11).

Run:  python scripts/test_page_guide.py
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori import prompts, taskctl  # noqa: E402
from vori.pages import check, guide  # noqa: E402

LINE = re.compile(r"\n## Rich pages\n\n(.*?)\n\n## ", re.S)


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = taskctl.main(["page", *argv])
    return code, out.getvalue()


class Guide(unittest.TestCase):
    def test_two_halves_and_whole(self) -> None:
        self.assertEqual(list(guide.sections()), ["voice", "build"])
        self.assertIn("Never write HTML yourself", guide.guide("voice"))
        self.assertIn("page save", guide.guide("build"))
        whole = guide.guide()
        self.assertIn("## voice", whole)
        self.assertIn("## build", whole)

    def test_voice_half_is_about_300_words(self) -> None:
        n = len(guide.guide("voice").split())
        self.assertLess(n, 360)
        self.assertGreater(n, 200)

    def test_unknown_section_and_template_refused_by_name(self) -> None:
        for bad in ("nope", "../guide", "VOICE", ""):
            with self.subTest(bad=bad):
                code, out = run("guide", bad) if bad else (None, None)
                if bad:
                    reply = json.loads(out)
                    self.assertEqual((code, reply["ok"]), (1, False))
                    self.assertIn(f"no section {bad[:30]!r}", reply["error"])
        code, out = run("new", "../seed/guide.md", "-")
        reply = json.loads(out)
        self.assertEqual((code, reply["ok"]), (1, False))
        self.assertIn("no page template '../seed/guide.md'", reply["error"])

    def test_guide_prints_prose(self) -> None:
        code, out = run("guide", "build")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("You are building a page"))

    def test_new_then_check_passes(self) -> None:
        d = tempfile.mkdtemp()
        path = os.path.join(d, "x.html")
        code, out = run("new", "code-review", path)
        self.assertEqual((code, json.loads(out)["ok"]), (0, True))
        code, out = run("check", path)
        reply = json.loads(out)
        self.assertEqual((code, reply["ok"], reply["steps"]), (0, True, 5))
        # never overwrites
        code, out = run("new", "code-review", path)
        self.assertEqual(code, 1)

    def test_new_to_stdout_is_the_template(self) -> None:
        code, out = run("new", "code-review", "-")
        self.assertEqual(code, 0)
        self.assertEqual(check.check(out), [])

    def test_the_guide_names_only_real_kit_classes_and_tokens(self) -> None:
        kit = (ROOT / "vori-web" / "src" / "pages" / "kit.css").read_text(encoding="utf-8")
        build = guide.guide("build")
        for cls in set(re.findall(r"`(kit-[a-z-]+)", build)):
            self.assertIn(f".{cls}", kit, cls)
        from vori.extensions import design_tokens
        for tok in set(re.findall(r"--doc-[a-z-]+", build)):
            self.assertIn(tok, design_tokens.doc_color_vars(), tok)


class VoiceHalfLayer2(unittest.TestCase):
    """2.13: the voice half teaches the `<at>` marker, reading `page:` and
    `pointing:`, and resuming from the `page:` step (design 8.3, 8.4)."""

    def setUp(self) -> None:
        self.voice = " ".join(guide.guide("voice").split())

    def test_says_pointing_is_built(self) -> None:
        self.assertNotIn("not built yet", self.voice)
        self.assertIn("<at>risk-retry</at>", self.voice)
        self.assertIn("Markers are never spoken", self.voice)

    def test_marker_forms_are_the_ones_the_session_writes(self) -> None:
        # each form the guide quotes is a piece of what describe() emits,
        # so the guide cannot drift from the marker
        from vori.pages import live as page_live
        base = {"id": "p-1", "version": 1, "title": "T", "steps": 5}
        out = {
            "live": page_live.describe({**base, "at": "risks", "step": 2, "status": "live"}),
            "cut": page_live.describe({**base, "at": "risks", "step": 2, "status": "frozen"}),
            "idle": page_live.describe({**base, "at": None, "step": 0, "status": "idle"}),
            "done": page_live.describe({**base, "at": "end", "step": 5, "status": "done"}),
            "point": page_live.describe({**base, "at": "risks", "step": 2, "status": "live"},
                                        ("risk-retry", "Unbounded retry")),
        }
        self.assertIn("step 2 of 5 (risks)", out["live"])
        self.assertTrue(out["cut"].endswith("step 2 of 5 (risks), interrupted"), out["cut"])
        self.assertTrue(out["idle"].endswith("5 steps, not started"), out["idle"])
        self.assertTrue(out["done"].endswith("finished"), out["done"])
        self.assertIn(' · pointing: page › risk-retry "Unbounded retry"', out["point"])
        for quoted in ("step 2 of 5 (risks)", ", interrupted", "5 steps, not started",
                       "`finished`", 'pointing: page › <id> "<label>"'):
            self.assertIn(quoted, self.voice)

    def test_resume_is_from_the_page_step_without_asking(self) -> None:
        self.assertIn("carry on from the step in `page:`, not where they point or look", self.voice)
        self.assertIn("Don't ask", self.voice)
        self.assertIn("skip ahead, stop, or drop it", self.voice)


class PromptLine(unittest.TestCase):
    def test_prompt_grew_by_under_60_words(self) -> None:
        m = LINE.search(prompts.MODES)
        self.assertIsNotNone(m)
        added = "## Rich pages " + m.group(1)
        self.assertLess(len(added.split()), 60)
        self.assertEqual(prompts.MODES.count("page guide voice"), 1)
        self.assertIn("Never write\nHTML yourself", prompts.MODES)

    def test_the_command_in_the_line_runs(self) -> None:
        cmd = re.search(r"`(python -m vori\.taskctl page guide voice)`", prompts.MODES).group(1)
        r = subprocess.run([sys.executable, *cmd.split()[1:]], cwd=ROOT,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Never write HTML yourself", r.stdout)


if __name__ == "__main__":
    unittest.main()
