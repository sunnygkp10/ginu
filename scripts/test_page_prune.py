"""Page cleanup (htmlpad design §10.5, task 1.10), on a fake clock.

Run:  python scripts/test_page_prune.py
"""
from __future__ import annotations

import os
import sys
import time
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori.pages import store, verbs  # noqa: E402

DAY = 24 * 3600
NOW = time.time()          # the save verb prunes on the real clock
MAN = {"kind": "plain", "title": "T", "anchors": [{"id": "a", "label": "A", "step": 1}],
       "steps": 1, "plain": "# T\n"}
FRAG = '<article data-page="plain" data-title="T"><section id="a" data-label="A"><h2>A</h2></section></article>'


class Prune(unittest.TestCase):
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

    def aged(self, days: float) -> str:
        return store.save(FRAG, MAN, now=NOW - days * DAY)

    def test_age_window(self) -> None:
        old, young = self.aged(31), self.aged(29)
        self.assertEqual(store.prune(now=NOW), [old])
        self.assertEqual([m["id"] for m in store.list_pages()], [young])

    def test_on_screen_page_stays_whatever_its_age(self) -> None:
        ancient, old = self.aged(400), self.aged(31)
        self.assertEqual(store.prune({ancient}, now=NOW), [old])
        self.assertEqual([m["id"] for m in store.list_pages()], [ancient])

    def test_showing_does_not_reset_the_clock(self) -> None:
        old = self.aged(31)
        store.note_shown(old, "c", 1, now=NOW)
        self.assertEqual(store.prune(now=NOW), [old])

    def test_count_cap_oldest_first(self) -> None:
        ids = [self.aged(10 - i * 0.01) for i in range(5)]   # ids[0] oldest
        old_cap = store.MAX_PAGES
        store.MAX_PAGES = 3
        try:
            removed = store.prune({ids[0]}, now=NOW)
        finally:
            store.MAX_PAGES = old_cap
        self.assertEqual(removed, ids[1:3])

    def test_byte_cap(self) -> None:
        ids = [self.aged(5 - i) for i in range(3)]
        each = sum(p.stat().st_size for p in (store.root() / ids[0]).iterdir())
        old_cap = store.MAX_BYTES
        store.MAX_BYTES = each * 2
        try:
            self.assertEqual(store.prune(now=NOW), [ids[0]])
        finally:
            store.MAX_BYTES = old_cap

    def test_save_prunes_and_keeps_screen_and_itself(self) -> None:
        old_on_screen, old = self.aged(90), self.aged(31)
        host = verbs.Host(on_screen=lambda: {old_on_screen})
        r = verbs.handle({"action": "save", "fragment": FRAG}, host)
        self.assertTrue(r["ok"])
        left = {m["id"] for m in store.list_pages()}
        self.assertEqual(left, {old_on_screen, r["id"]})
        self.assertNotIn(old, left)


if __name__ == "__main__":
    unittest.main()
