"""Pages in conversation history (htmlpad design §10.3, task 1.9).

A turn on which a page was shown carries that page's stub payload in
`conversation.history`; once the page is deleted (pruned) the row reads as
it did without it, and turns that showed nothing never carry anything.

Run:  python scripts/test_page_history.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FIXTURE = ROOT / "scripts" / "fixtures" / "pages" / "review.html"


class PageHistory(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="vori-page-history-")
        self._old = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self.tmp
        from vori.pages import check, store
        from vori.storage import sessions as session_log
        self.conv = "c-pagehist"
        for seq, (who, text) in enumerate([("user", "review the token change"),
                                            ("vori", "Here is the review."),
                                            ("user", "thanks"), ("vori", "Sure.")]):
            session_log.record_turn(who, text, session="s", conv=self.conv, seq=seq)
        frag = FIXTURE.read_text(encoding="utf-8")
        _, man = check.validate(frag)
        self.pid = store.save(frag, man)
        store.note_shown(self.pid, self.conv, 1)
        store.note_shown(self.pid, "c-other", 1)          # another conversation

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._old
        shutil.rmtree(self.tmp, True)

    def history(self) -> dict:
        from vori import conversation_query
        from vori.state.registry import Registry
        reg = Registry()
        conversation_query.register(reg, current_conv=lambda: self.conv)
        return reg.run_query("conversation.history", {})

    def test_shown_turn_carries_the_stub(self) -> None:
        rows = {r["seq"]: r for r in self.history()["turns"]}
        self.assertEqual(sorted(rows), [0, 1, 2, 3])
        comps = rows[1].get("components")
        self.assertEqual(len(comps), 1)
        self.assertEqual(set(comps[0]), {"type", "page", "version", "title", "text"})
        self.assertEqual((comps[0]["type"], comps[0]["page"]), ("page", self.pid))
        self.assertTrue(comps[0]["text"].startswith("# Review: token refresh"))
        for seq in (0, 2, 3):
            self.assertNotIn("components", rows[seq])

    def test_deleted_page_leaves_the_row_plain(self) -> None:
        from vori.pages import store
        self.assertTrue(store.delete(self.pid))
        for row in self.history()["turns"]:
            self.assertNotIn("components", row)

    def test_shown_twice_on_one_turn_is_one_stub(self) -> None:
        from vori.pages import store
        store.note_shown(self.pid, self.conv, 1)
        rows = {r["seq"]: r for r in self.history()["turns"]}
        self.assertEqual(len(rows[1]["components"]), 1)


if __name__ == "__main__":
    unittest.main()
