"""Narration parser (htmlpad design §14.2, task 3B.1).

Run:  python scripts/test_page_narration.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori.pages import narration  # noqa: E402

FIX = ROOT / "scripts" / "fixtures" / "pages" / "recording.narration.md"


class ParseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.secs = {s.id: s for s in narration.parse(FIX.read_text())}

    def test_sections_in_order_and_preamble_dropped(self):
        self.assertEqual(list(self.secs), ["summary", "hunk-1", "closing"])
        self.assertNotIn("title", self.secs["summary"].text)

    def test_one_marker_offset(self):
        s = self.secs["summary"]
        self.assertEqual(len(s.marks), 1)
        off, ident = s.marks[0]
        self.assertEqual(ident, "risks")
        self.assertTrue(s.text[off:].startswith("The main risk"))
        self.assertNotIn("<at>", s.text)

    def test_marker_at_zero(self):
        got = narration.parse("## a\n<at>x</at>Hello there.\n")[0]
        self.assertEqual(got.marks, [(0, "x")])
        self.assertEqual(got.text, "Hello there.")

    def test_several_markers(self):
        s = self.secs["hunk-1"]
        self.assertEqual([i for _, i in s.marks], ["hunk-1", "delay", "cap", "wrap"])
        offs = [o for o, _ in s.marks]
        self.assertEqual(offs, sorted(offs))
        self.assertTrue(s.text[offs[1]:].startswith(" between"))

    def test_marker_at_very_end(self):
        s = self.secs["closing"]
        self.assertEqual(s.marks, [(len(s.text), "end")])
        self.assertEqual(s.text, "Nothing else to say.")

    def test_empty_section(self):
        s = narration.parse("## a\nhi.\n\n## silent\n")[1]
        self.assertEqual((s.text, s.marks), ("", []))

    def test_other_heading_level_is_prose(self):
        s = self.secs["hunk-1"]
        self.assertIn("### A deeper heading is prose", s.text)
        self.assertEqual(len(self.secs), 3)
        self.assertEqual(narration.parse("# t\n### x\n## a\nHi.")[0].id, "a")

    def test_malformed_section_id_reports_line(self):
        with self.assertRaises(narration.NarrationError) as c:
            narration.parse("## ok\nfine.\n\n## Bad Id\nmore.\n")
        self.assertEqual(c.exception.problems[0][0], 4)

    def test_malformed_marker_id_reports_line(self):
        with self.assertRaises(narration.NarrationError) as c:
            narration.parse("## ok\nfine.\nthen <at>Bad_ID</at> here.\n")
        self.assertEqual([n for n, _ in c.exception.problems], [3])

    def test_unclosed_marker_reports_line(self):
        with self.assertRaises(narration.NarrationError) as c:
            narration.parse("## ok\nfine <at>x here.\n")
        self.assertEqual(c.exception.problems[0][0], 2)

    def test_duplicate_section(self):
        with self.assertRaises(narration.NarrationError):
            narration.parse("## a\nx\n## a\ny\n")

    def test_forged_sentinel_is_not_a_marker(self):
        got = narration.parse("## a\nhi evil there.")[0]
        self.assertEqual(got.marks, [])


class PlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.secs = narration.parse(FIX.read_text())

    @staticmethod
    def _ws(s: str) -> str:
        return " ".join(s.split())

    def test_join_is_clean_text_and_marks_land_once(self):
        from vori.speech_filter import speakable
        for sec in self.secs:
            planned = narration.plan(sec)
            self.assertEqual(self._ws(" ".join(p.text for p in planned)),
                             self._ws(speakable(sec.text)), sec.id)
            got = [i for p in planned for _, i in p.marks]
            self.assertEqual(sorted(got), sorted(i for _, i in sec.marks), sec.id)
            for p in planned:
                for off, _ in p.marks:
                    self.assertTrue(0 <= off <= len(p.text))

    def test_marks_keep_their_word(self):
        sec = next(s for s in self.secs if s.id == "hunk-1")
        word = {}
        for off, ident in sec.marks:
            word[ident] = sec.text[off:].split()[:1]
        for p in narration.plan(sec):
            for off, ident in p.marks:
                if ident == "wrap":
                    continue
                self.assertEqual(p.text[off:].split()[:1], word[ident], ident)

    def test_marker_between_sentences_goes_to_the_next(self):
        sec = narration.parse("## a\nOne is here. <at>x</at>Two follows now.")[0]
        planned = narration.plan(sec)
        self.assertEqual([p.text for p in planned], ["One is here.", "Two follows now."])
        self.assertEqual(planned[1].marks, [(0, "x")])

    def test_trailing_marker_stays_on_last_sentence(self):
        sec = narration.parse("## a\nOne is here. Two follows.<at>x</at>")[0]
        planned = narration.plan(sec)
        self.assertEqual(planned[-1].marks, [(len(planned[-1].text), "x")])

    def test_long_sentence_becomes_three(self):
        clause = "this clause goes on for a while, "
        text = (clause * 12).strip().rstrip(",") + "."
        self.assertGreaterEqual(len(text), 390)
        sec = narration.Section("a", text, [(len(clause) * 6, "mid")])
        planned = narration.plan(sec)
        self.assertEqual(len(planned), 3)
        self.assertTrue(all(len(p.text) <= 160 for p in planned))
        self.assertEqual(self._ws(" ".join(p.text for p in planned)), self._ws(text))
        self.assertEqual(sum(len(p.marks) for p in planned), 1)

    def test_no_break_at_all_still_splits(self):
        sec = narration.Section("a", "x" * 400, [])
        self.assertTrue(all(len(p.text) <= 160 for p in narration.plan(sec)))

    def test_empty_section_plans_nothing(self):
        self.assertEqual(narration.plan(narration.Section("a", "", [])), [])


if __name__ == "__main__":
    unittest.main()
