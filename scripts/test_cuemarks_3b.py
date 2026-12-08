"""cuemarks (3B side): take, rebase, mark_times (htmlpad design §4.2, §4.3).

Run:  python scripts/test_cuemarks_3b.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import cuemarks as cm  # noqa: E402


class TakeTest(unittest.TestCase):
    def test_offsets_and_bad_ids(self):
        t = "Hi " + cm.sentinel("a") + "there" + cm.sentinel("Bad_Id") + " you" + cm.sentinel("z")
        self.assertEqual(cm.take(t), ("Hi there you", [(3, "a"), (12, "z")]))

    def test_tag_with_a_spaced_id_is_dropped_whole(self):
        # layer 2's take() only reads whitespace-free runs, so the tag path
        # drops a bad id before it becomes a sentinel
        t = cm.tags_to_sentinels("Hi <at>Bad Id</at>there <at>ok</at>you")
        self.assertEqual(cm.take(t), ("Hi there you", [(9, "ok")]))

    def test_stray_sentinel_removed(self):
        self.assertEqual(cm.take("a" + cm.SENTINEL_OPEN + "b"), ("ab", []))


class RebaseTest(unittest.TestCase):
    def test_gap_mark_goes_to_next_piece(self):
        g = "One. Two."
        self.assertEqual(cm.rebase(g, [(4, "x")], ["One.", "Two."]), [[], [(0, "x")]])

    def test_end_mark_stays_on_last(self):
        g = "One. Two."
        self.assertEqual(cm.rebase(g, [(9, "x")], ["One.", "Two."]), [[], [(4, "x")]])

    def test_lost_piece_keeps_marks_at_zero(self):
        out = cm.rebase("One. Two.", [(6, "x")], ["One.", "Nope"])
        self.assertEqual(out, [[], [(0, "x")]])


class MarkTimesTest(unittest.TestCase):
    CUES = [(0.0, 3), (0.3, 8), (0.9, 14), (1.2, 20)]

    def test_before_a_word_gets_its_cue(self):
        self.assertEqual(cm.mark_times(self.CUES, [(5, "a")]), [(0.3, "a")])
        self.assertEqual(cm.mark_times(self.CUES, [(0, "a")]), [(0.0, "a")])
        self.assertEqual(cm.mark_times(self.CUES, [(8, "a")]), [(0.9, "a")])

    def test_no_cues_every_mark_is_zero(self):
        self.assertEqual(cm.mark_times([], [(5, "a"), (9, "b")]), [(0.0, "a"), (0.0, "b")])
        self.assertEqual(cm.mark_times(None, [(1, "a")]), [(0.0, "a")])

    def test_trailing_mark_gets_last_cue(self):
        self.assertEqual(cm.mark_times(self.CUES, [(20, "a"), (99, "b")]),
                         [(1.2, "a"), (1.2, "b")])


if __name__ == "__main__":
    unittest.main()
