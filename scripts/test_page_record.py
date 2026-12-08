"""The render job (htmlpad design §14.2, task 3B.6), with a fake mouth.

Run:  python scripts/test_page_record.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.pages import record, store  # noqa: E402

MAN = {"kind": "recording", "title": "T", "anchors": [], "steps": 1, "plain": ""}


class FakeMouth:
    def __init__(self, fail_on: str | None = None):
        self.calls: list[str] = []
        self.fail_on = fail_on
        self.busy_during_call = False
        self.busy = lambda: False

    def render_sentence(self, text):
        if self.busy():
            self.busy_during_call = True
        self.calls.append(text)
        if self.fail_on and self.fail_on in text:
            raise RuntimeError("backend exploded")
        n = CFG.TTS_SAMPLE_RATE // 10
        return np.full(n, 0.1, dtype=np.float32), [(0.0, 3), (0.05, 8)]


def narration(sentences: int) -> str:
    body = " ".join(f"Sentence number {k} is here." for k in range(sentences))
    return f"## one\n{body}\n\n## two\nThe closing line <at>x</at>arrives now.\n"


class RecordTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self.tmp.name
        self.pid = store.save("<article></article>", MAN)
        self.q = None

    def tearDown(self) -> None:
        if self.q:
            self.q.close()
        if self._old is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._old
        self.tmp.cleanup()

    def files(self):
        return sorted(p.name for p in (store.root() / self.pid).iterdir())

    def test_twenty_sentences_complete(self):
        m = FakeMouth()
        self.q = record.RenderQueue(m, lambda: False, poll_s=0.005)
        got = []
        n = self.q.submit(self.pid, 1, narration(19), on_done=got.append)
        s = self.q.wait(n)
        self.assertEqual(s["state"], "done", s)
        self.assertEqual(len(m.calls), 20)
        _, tl = store.load_recording(self.pid, 1)
        self.assertEqual(len(tl["sentences"]), 20)
        self.assertEqual([c["id"] for c in tl["chapters"]], ["one", "two"])
        self.assertEqual(got[0]["state"], "done")
        self.assertEqual(store.manifest(self.pid)["recorded"]["chapters"], 2)

    def test_nothing_renders_while_busy(self):
        m = FakeMouth()
        gate = threading.Event()
        m.busy = lambda: not gate.is_set()
        self.q = record.RenderQueue(m, m.busy, poll_s=0.005)
        n = self.q.submit(self.pid, 1, narration(2))
        time.sleep(0.15)
        self.assertEqual(m.calls, [])
        self.assertEqual(self.q.status(n)["state"], "running")
        gate.set()
        self.assertEqual(self.q.wait(n)["state"], "done")
        self.assertFalse(m.busy_during_call)

    def test_a_raising_sentence_fails_the_job_and_leaves_no_files(self):
        m = FakeMouth(fail_on="number 7 ")
        self.q = record.RenderQueue(m, lambda: False, poll_s=0.005)
        s = self.q.wait(self.q.submit(self.pid, 1, narration(19)))
        self.assertEqual(s["state"], "failed")
        self.assertIn("Sentence number 7 is here", s["reason"])
        self.assertEqual(self.files(), ["manifest.json", "v1.html"])

    def test_no_audio_fails_with_text(self):
        m = FakeMouth()
        m.render_sentence = lambda t: None
        self.q = record.RenderQueue(m, lambda: False, poll_s=0.005)
        s = self.q.wait(self.q.submit(self.pid, 1, narration(1)))
        self.assertEqual(s["state"], "failed")
        self.assertIn("no audio", s["reason"])

    def test_bad_narration_fails_and_the_queue_carries_on(self):
        m = FakeMouth()
        self.q = record.RenderQueue(m, lambda: False, poll_s=0.005)
        bad = self.q.submit(self.pid, 1, "## Bad Id\nhi.\n")
        good = self.q.submit(self.pid, 1, narration(1))
        self.assertEqual(self.q.wait(bad)["state"], "failed")
        self.assertIn("line 1", self.q.status(bad)["reason"])
        self.assertEqual(self.q.wait(good)["state"], "done")

    def test_one_job_at_a_time(self):
        m = FakeMouth()
        running = []
        orig = m.render_sentence

        def watch(t):
            running.append(threading.current_thread().name)
            return orig(t)
        m.render_sentence = watch
        self.q = record.RenderQueue(m, lambda: False, poll_s=0.005)
        a = self.q.submit(self.pid, 1, narration(2))
        b = self.q.submit(self.pid, 1, narration(2))
        self.q.wait(a), self.q.wait(b)
        self.assertEqual(set(running), {"page-render"})


if __name__ == "__main__":
    unittest.main()
