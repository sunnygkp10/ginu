"""Timeline assembly (htmlpad design §14.2, task 3B.4), with a fake synth.

Run:  python scripts/test_page_timeline.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.pages import timeline as tlm  # noqa: E402
from vori.pages.narration import Planned  # noqa: E402

RATE = 1000     # small, so the fixtures stay tiny and the arithmetic exact


def synth(text):
    """2.0 s of audio per sentence, four words, a cue every 0.5 s."""
    n = 2 * RATE
    audio = np.full(n, 0.5, dtype=np.float32)
    cues = [(0.5 * k, 5 * (k + 1)) for k in range(4)]
    return audio, cues


def build():
    secs = [
        ("one", [Planned("aaaa bbbb cccc dddd", [(5, "m1")]), Planned("eeee ffff gggg hhhh", [])]),
        ("two", [Planned("iiii jjjj kkkk llll", [(19, "end")])]),
    ]
    return tlm.assemble(secs, synth, RATE, titles={"one": "One"}, meta={"voice": "v"})


class AssembleTest(unittest.TestCase):
    def test_lengths_add_up(self):
        pcm, tl = build()
        sents = tl["sentences"]
        self.assertEqual(sum(s["s1"] - s["s0"] for s in sents), len(pcm))
        self.assertEqual(tl["duration"], len(pcm) / RATE)
        self.assertEqual(sents[0]["s0"], 0)
        for a, b in zip(sents, sents[1:]):
            self.assertEqual(a["s1"], b["s0"])

    def test_pauses(self):
        _, tl = build()
        s = tl["sentences"]
        self.assertEqual([x["s1"] - x["s0"] - x["voiced"] for x in s], [350, 700, 700])

    def test_chapters_and_cues(self):
        pcm, tl = build()
        one, two = tl["chapters"]
        self.assertEqual((one["id"], one["title"], one["first"]), ("one", "One", 0))
        self.assertEqual(one["start"], 0.0)
        self.assertEqual(two["title"], "two")
        self.assertEqual(two["start"], one["end"])
        self.assertEqual(two["first"], 2)
        ids = [c["id"] for c in tl["cues"]]
        self.assertEqual(ids[0], "one")
        self.assertIn("m1", ids)
        self.assertEqual(tl["cues"][ids.index("two")]["t"], two["start"])
        self.assertEqual(tl["voice"], "v")
        self.assertEqual(tl["v"], 2)
        ts = [c["t"] for c in tl["cues"]]
        self.assertEqual(ts, sorted(ts))

    def test_marks_use_the_mouth_cue_rule(self):
        _, tl = build()
        self.assertEqual(tl["sentences"][0]["marks"], [[0.5, "m1"]])
        self.assertEqual(tl["sentences"][2]["marks"], [[1.5, "end"]])   # last cue

    def test_cue_at(self):
        _, tl = build()
        two = tl["chapters"][1]
        self.assertEqual(tlm.cue_at(tl, two["start"])["id"], "two")
        self.assertEqual(tlm.cue_at(tl, 0.0)["id"], "one")
        self.assertEqual(tlm.cue_at(tl, 0.6)["id"], "m1")
        self.assertIsNone(tlm.cue_at({"cues": [{"t": 1.0, "id": "x"}]}, 0.5))

    def test_sentence_at(self):
        _, tl = build()
        self.assertEqual(tlm.sentence_at(tl, 0.0), 0)
        self.assertEqual(tlm.sentence_at(tl, 2.35), 1)
        self.assertIsNone(tlm.sentence_at(tl, tl["duration"]))

    def test_slice_at_sentence_start_is_whole(self):
        pcm, tl = build()
        s = tl["sentences"][1]
        audio, cues, marks, i = tlm.slice_from(tl, pcm, s["s0"] / RATE)
        self.assertEqual(i, 1)
        self.assertEqual(len(audio), s["s1"] - s["s0"])
        self.assertEqual(cues, [list(c) for c in s["cues"]])
        self.assertEqual(audio[0], 0.5)         # no fade at a sentence start

    def test_slice_mid_sentence_shifts_and_fades(self):
        pcm, tl = build()
        s = tl["sentences"][0]
        audio, cues, marks, i = tlm.slice_from(tl, pcm, 1.0)
        self.assertEqual((i, len(audio)), (0, s["s1"] - 1000))
        self.assertEqual(cues, [[0.0, 15], [0.5, 20]])     # 1.0 -> 0, 1.5 -> .5
        self.assertTrue(all(c[0] >= 0 for c in cues))
        self.assertEqual(marks, [])                          # the 0.5 s mark is past
        self.assertEqual(audio[0], 0.0)
        self.assertEqual(audio[10], 0.5)

    def test_slice_keeps_a_mark_still_ahead(self):
        pcm, tl = build()
        _, _, marks, _ = tlm.slice_from(tl, pcm, 0.25)
        self.assertEqual(marks, [[0.25, "m1"]])

    def test_slice_past_end(self):
        pcm, tl = build()
        self.assertIsNone(tlm.slice_from(tl, pcm, tl["duration"] + 1))

    def test_empty(self):
        pcm, tl = tlm.assemble([("a", [])], synth, RATE)
        self.assertEqual((len(pcm), tl["sentences"], len(tl["chapters"])), (0, [], 1))


if __name__ == "__main__":
    unittest.main()
