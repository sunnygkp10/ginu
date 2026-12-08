"""The page store (htmlpad design §10, task 1.1).

Pins the three things the store exists for: a page round-trips exactly,
no id or version a caller sends can name a path outside the store, and
every save mints its own id.

Run:  python scripts/test_pages_store.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from unittest import mock  # noqa: E402

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.pages import store  # noqa: E402

MAN = {"kind": "plain", "title": "T", "anchors": [{"id": "a", "label": "A", "step": 1}],
       "steps": 1, "plain": "## A\n", "id": "p-forged00", "shown": ["forged"]}


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self.tmp.name

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._old
        self.tmp.cleanup()

    def test_round_trip(self) -> None:
        frag = '<article data-page="plain" data-title="T">é ✓</article>'
        pid = store.save(frag, MAN, task="rev", now=100.0)
        self.assertRegex(pid, r"^p-[0-9a-f]{8}$")
        self.assertEqual(store.load(pid), frag)
        self.assertEqual(store.load(pid, 1), frag)
        man = store.manifest(pid)
        self.assertEqual(man["id"], pid)          # not the forged one
        self.assertEqual(man["shown"], [])        # not the forged one
        self.assertEqual((man["version"], man["created"], man["task"]), (1, 100.0, "rev"))
        self.assertEqual(man["bytes"], len(frag.encode("utf-8")))
        self.assertEqual(man["anchors"], MAN["anchors"])
        self.assertEqual([m["id"] for m in store.list_pages()], [pid])
        store.note_shown(pid, "c-1", 14, now=200.0)
        self.assertEqual(store.manifest(pid)["shown"], [{"conv": "c-1", "seq": 14, "at": 200.0}])

    def test_traversal_ids_refused(self) -> None:
        # a real file outside the store that a traversal would reach
        outside = Path(self.tmp.name) / "x"
        outside.mkdir()
        (outside / "manifest.json").write_text('{"id": "../x"}')
        (outside / "v1.html").write_text("secret")
        pid = store.save("<article></article>", MAN)
        for bad in ("../x", "p-zzzz", "p-zzzzzzzz", f"{pid}/../{pid}", "pages/" + pid,
                    pid + "/v1.html", "/etc", "", None, 7, pid.upper()):
            with self.subTest(bad=bad):
                with self.assertRaises(store.PageMissing):
                    store.manifest(bad)
                with self.assertRaises(store.PageMissing):
                    store.load(bad, 1)
                with self.assertRaises(store.PageMissing):
                    store.note_shown(bad, "c", 1)
                self.assertFalse(store.delete(bad))
        for bad_version in (0, -1, 1000, "1", "../v1", True, 1.0):
            with self.subTest(version=bad_version):
                with self.assertRaises(store.PageMissing):
                    store.load(pid, bad_version)
        with self.assertRaises(store.PageMissing):
            store.load(pid, 2)                    # well-formed, never saved

    def test_two_saves_two_ids(self) -> None:
        a = store.save("<article>a</article>", MAN)
        b = store.save("<article>a</article>", MAN)
        self.assertNotEqual(a, b)
        self.assertEqual(len(store.list_pages()), 2)

    def test_delete(self) -> None:
        pid = store.save("<article></article>", MAN)
        self.assertTrue(store.delete(pid))
        self.assertFalse(store.delete(pid))
        with self.assertRaises(store.PageMissing):
            store.manifest(pid)

    def test_writes_leave_no_partials(self) -> None:
        pid = store.save("<article></article>", MAN)
        store.note_shown(pid, "c", 1)
        names = sorted(p.name for p in (store.root() / pid).iterdir())
        self.assertEqual(names, ["manifest.json", "v1.html"])


RATE = 24000


def _recording(seconds: float = 10.0):
    n = int(RATE * seconds)
    pcm = (np.random.default_rng(1).uniform(-0.8, 0.8, n)).astype(np.float32)
    tl = {"v": 2, "rate": RATE, "duration": n / RATE, "voice": "af_heart", "speed": 1.2,
          "chapters": [{"id": "a", "title": "A", "start": 0.0, "end": n / RATE, "first": 0}],
          "sentences": [{"i": 0, "s0": 0, "s1": n, "voiced": n, "chapter": "a",
                         "text": "x", "cues": [], "marks": []}], "cues": []}
    return pcm, tl


class RecordingFilesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self.tmp.name
        self.pid = store.save("<article></article>", MAN)

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._old
        self.tmp.cleanup()

    def test_round_trip(self) -> None:
        pcm, tl = _recording()
        rec = store.save_recording(self.pid, 1, pcm, RATE, tl, "## a\nhello\n")
        back, tl2 = store.load_recording(self.pid, 1)
        self.assertEqual(len(back), len(pcm))
        self.assertLess(float(np.max(np.abs(back - pcm))), 2.0 / 32768)
        self.assertEqual(back.dtype, np.float32)
        self.assertEqual(tl2, tl)
        man = store.manifest(self.pid)
        self.assertEqual(man["recorded"], rec)
        self.assertEqual((rec["duration"], rec["chapters"], rec["voice"], rec["speed"]),
                         (10.0, 1, "af_heart", 1.2))
        self.assertEqual(rec["bytes"], (store.root() / self.pid / "audio.v1.flac").stat().st_size)
        names = sorted(p.name for p in (store.root() / self.pid).iterdir())
        self.assertEqual(names, ["audio.v1.flac", "manifest.json", "narration.v1.md",
                                 "timeline.v1.json", "v1.html"])

    def test_truncated_file_refused_by_name(self) -> None:
        pcm, tl = _recording(3.0)
        store.save_recording(self.pid, 1, pcm, RATE, tl, "n")
        f = store.root() / self.pid / "audio.v1.flac"
        f.write_bytes(f.read_bytes()[: f.stat().st_size // 2])
        with self.assertRaises(store.RecordingCorrupt) as c:
            store.load_recording(self.pid, 1)
        self.assertIn("audio.v1.flac", str(c.exception))

    def test_length_mismatch_refused_on_save_leaving_nothing(self) -> None:
        pcm, tl = _recording(2.0)
        with self.assertRaises(store.RecordingRefused):
            store.save_recording(self.pid, 1, pcm[:-5], RATE, tl, "n")
        self.assertEqual(sorted(p.name for p in (store.root() / self.pid).iterdir()),
                         ["manifest.json", "v1.html"])
        self.assertNotIn("recorded", store.manifest(self.pid))

    def test_incognito_writes_nothing(self) -> None:
        pcm, tl = _recording(1.0)
        with mock.patch.object(CFG, "INCOGNITO", True):
            with self.assertRaises(store.RecordingRefused):
                store.save_recording(self.pid, 1, pcm, RATE, tl, "n")
        self.assertEqual(sorted(p.name for p in (store.root() / self.pid).iterdir()),
                         ["manifest.json", "v1.html"])

    def test_traversal_and_missing_refused(self) -> None:
        pcm, tl = _recording(1.0)
        for bad in ("../x", "p-../../x", "", None):
            with self.assertRaises(store.PageMissing):
                store.save_recording(bad, 1, pcm, RATE, tl, "n")
            with self.assertRaises(store.PageMissing):
                store.load_recording(bad, 1)
        for v in (0, 2, "1", True, 1000):
            with self.assertRaises(store.PageMissing):
                store.save_recording(self.pid, v, pcm, RATE, tl, "n")
        with self.assertRaises(store.PageMissing):
            store.load_recording(self.pid, 1)       # never recorded


if __name__ == "__main__":
    unittest.main()
