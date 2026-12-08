"""A recording's scene cut (vori/pages/scenes.py), its two HTTP assets and
the browser's `page.watch` (vori/pages/player.py `watch`).

The real part-one cut is resolved against the real part-one timeline: every
scene starts after the one before, every build lands inside its own scene,
and the cues sit on the words they name. Refusals are checked as hard as
the happy path: a phrase never said, scenes out of order, a build after its
scene ends, an unknown mark. The audio route answers byte ranges (a media
element seeks with them; Safari plays nothing without), and a re-record
re-resolves or drops the cut instead of leaving it timed to old audio.

Run:  python scripts/test_page_scenes.py   (also collects under pytest)
"""
from __future__ import annotations

import copy
import http.client
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from vori.pages import check, scenes, serve, store, timeline  # noqa: E402
from vori.pages.narration import Planned  # noqa: E402
from vori.pages.player import INTERRUPTED, PAUSED, PLAYING, RecordingPlayer, watch  # noqa: E402

FIX = ROOT / "scripts" / "fixtures" / "pages"
CUT = json.loads((FIX / "local-inference-1.cut.json").read_text(encoding="utf-8"))
TL = json.loads((FIX / "local-inference-1.timeline.json").read_text(encoding="utf-8"))


def sentence_holding(tl, t):
    for s in tl["sentences"]:
        if s["s0"] / tl["rate"] <= t < s["s1"] / tl["rate"]:
            return s
    return None


class PartOneCut(unittest.TestCase):
    def setUp(self) -> None:
        self.doc = scenes.resolve(CUT, TL)

    def test_one_scene_at_a_time_in_order(self) -> None:
        sc = self.doc["scenes"]
        self.assertGreaterEqual(len(sc), 25, "part one is cut into one idea per scene")
        self.assertEqual(sc[0]["t"], 0.0)
        for a, b in zip(sc, sc[1:]):
            self.assertLess(a["t"], b["t"])
            self.assertEqual(a["end"], b["t"], "scenes tile the recording: no gap, no overlap")
        self.assertEqual(sc[-1]["end"], TL["duration"])

    def test_every_build_lands_inside_its_scene(self) -> None:
        for s in self.doc["scenes"]:
            for part in s["parts"]:
                for t in scenes._times(part):
                    self.assertGreaterEqual(t, s["t"], s["id"])
                    self.assertLess(t, s["end"], s["id"])

    def test_cues_sit_on_the_words_they_name(self) -> None:
        # "A header of metadata" in the GGUF scene: the build fires at the
        # start of the word "A", inside the sentence that says it.
        gguf = next(s for s in self.doc["scenes"] if s["id"] == "file-gguf")
        header = gguf["parts"][0]["items"][0]
        sent = sentence_holding(TL, header["t"])
        self.assertIn("A header of metadata", sent["text"])
        # a mark cue is exactly the recording's own mark time
        marks = {c["id"]: c["t"] for c in TL["cues"]}
        qat = next(s for s in self.doc["scenes"] if s["id"] == "file-qat")
        self.assertEqual(qat["t"], marks["f-qat"])

    def test_the_browser_sample_is_this_cut(self) -> None:
        # vori-web's tests and dev screenshots play this exact document
        sample = ROOT / "vori-web" / "src" / "pages" / "video" / "localInference1.sample.json"
        self.assertEqual(json.loads(sample.read_text(encoding="utf-8")), self.doc,
                         "regenerate the sample from the cut: it has drifted")

    def test_chapters_and_captions_come_from_the_recording(self) -> None:
        self.assertEqual([c["id"] for c in self.doc["chapters"]],
                         [c["id"] for c in TL["chapters"]])
        caps = self.doc["captions"]
        self.assertEqual(len(caps), len(TL["sentences"]))
        s0 = TL["sentences"][3]
        self.assertEqual(caps[3]["text"], s0["text"])
        self.assertAlmostEqual(caps[3]["t0"], s0["s0"] / TL["rate"])
        self.assertAlmostEqual(caps[3]["cues"][0][0], s0["s0"] / TL["rate"] + s0["cues"][0][0], 3)


class Refusals(unittest.TestCase):
    def cut(self):
        return copy.deepcopy(CUT)

    def refused(self, cut, fragment):
        with self.assertRaises(scenes.SceneCutError) as e:
            scenes.resolve(cut, TL)
        self.assertIn(fragment, str(e.exception))

    def test_a_phrase_never_said(self) -> None:
        c = self.cut()
        c["scenes"][3]["at"] = {"say": "a sentence nobody recorded"}
        self.refused(c, "never says")

    def test_scenes_out_of_order(self) -> None:
        c = self.cut()
        c["scenes"][5], c["scenes"][6] = c["scenes"][6], c["scenes"][5]   # both mark-cued
        self.refused(c, "not after the scene before it")

    def test_a_build_after_its_scene_ends(self) -> None:
        c = self.cut()
        c["scenes"][0]["parts"][1]["at"] = {"say": "the tests that ran"}
        self.refused(c, "after the scene ends")

    def test_unknown_mark_and_kind(self) -> None:
        c = self.cut()
        c["scenes"][5]["at"] = {"mark": "no-such-mark"}
        self.refused(c, "no mark")
        c = self.cut()
        c["scenes"][1]["parts"][0]["kind"] = "carousel"
        self.refused(c, "kind is one of")

    def test_a_later_scene_without_a_cue(self) -> None:
        c = self.cut()
        del c["scenes"][2]["at"]
        self.refused(c, "needs a cue")


def _synth(text):
    n = len(text) * 10
    words, cues, chars = text.split(" "), [], 0
    for k, w in enumerate(words):
        chars += len(w) + (1 if k < len(words) - 1 else 0)
        cues.append((k * 0.1, chars))
    return np.full(n, 0.1, dtype=np.float32), cues


SMALL_CUT = {"scenes": [
    {"id": "one", "headline": "First", "parts": [
        {"kind": "points", "items": [{"label": "b", "at": {"say": "bbbb"}}]}]},
    {"id": "two", "headline": "Second", "at": {"say": "iiii"}, "parts": []},
]}


class StoreAndRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self.tmp.name
        frag = (FIX / "review.html").read_text(encoding="utf-8")
        _, man = check.validate(frag)
        self.pid = store.save(frag, man)
        self.record("aaaa bbbb cccc dddd")

    def record(self, first):
        secs = [("one", [Planned(first, [])]), ("two", [Planned("iiii jjjj kkkk", [])])]
        pcm, tl = timeline.assemble(secs, _synth, 1000)
        store.save_recording(self.pid, 1, pcm, 1000, tl, "narration")

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._old
        self.tmp.cleanup()

    def test_save_writes_doc_and_manifest(self) -> None:
        doc = store.save_scenes(self.pid, None, SMALL_CUT)
        self.assertEqual([s["id"] for s in doc["scenes"]], ["one", "two"])
        self.assertEqual(store.manifest(self.pid)["scenes"], {"version": 1, "count": 2})
        on_disk = json.loads(store.scenes_file(self.pid, 1).read_text(encoding="utf-8"))
        self.assertEqual(on_disk, doc)

    def test_the_page_component_says_it_has_a_cut(self) -> None:
        from vori.pages import component
        self.assertNotIn("scenes", component.resolve(self.pid))
        store.save_scenes(self.pid, None, SMALL_CUT)
        self.assertIs(component.resolve(self.pid)["scenes"], True)

    def test_refused_cut_writes_nothing(self) -> None:
        bad = copy.deepcopy(SMALL_CUT)
        bad["scenes"][1]["at"] = {"say": "zzzz"}
        with self.assertRaises(scenes.SceneCutError):
            store.save_scenes(self.pid, None, bad)
        self.assertNotIn("scenes", store.manifest(self.pid))
        with self.assertRaises(store.PageMissing):
            store.scenes_file(self.pid, 1)

    def test_rerecord_reresolves_or_drops(self) -> None:
        store.save_scenes(self.pid, None, SMALL_CUT)
        before = store.scenes_file(self.pid, 1).read_text(encoding="utf-8")
        self.record("aaaa aaaa bbbb cccc dddd")      # longer first sentence
        after = store.scenes_file(self.pid, 1).read_text(encoding="utf-8")
        self.assertNotEqual(before, after, "re-timed against the new audio")
        self.record("aaaa cccc dddd")                # "bbbb" no longer said
        self.assertNotIn("scenes", store.manifest(self.pid))
        with self.assertRaises(store.PageMissing):
            store.scenes_file(self.pid, 1)

    def test_byte_range_parsing(self) -> None:
        self.assertIsNone(serve.byte_range(None, 100))
        self.assertEqual(serve.byte_range("bytes=0-", 100), (0, 99))
        self.assertEqual(serve.byte_range("bytes=10-19", 100), (10, 19))
        self.assertEqual(serve.byte_range("bytes=90-500", 100), (90, 99))
        self.assertEqual(serve.byte_range("bytes=-10", 100), (90, 99))
        for bad in ("bytes=100-", "bytes=5-2", "bytes=-", "items=0-1", "bytes=0-1,4-5"):
            self.assertEqual(serve.byte_range(bad, 100), "bad", bad)

    def test_routes(self) -> None:
        from vori.config import CFG
        from vori.state import runtime
        from vori.state.relay import Relay
        from vori.state.server import StateServer
        CFG.STATE_STORE = True
        runtime.reset()
        rt = runtime.get()
        web = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, web, True)
        Path(web, "index.html").write_text("<title>v</title>")
        srv = StateServer(rt, Relay(rt), port=0, web_root=web)
        self.addCleanup(srv.stop)

        def get(path, headers=None, host=None):
            c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            c.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", host or f"127.0.0.1:{srv.port}")
            for k, v in (headers or {}).items():
                c.putheader(k, v)
            c.endheaders()
            r = c.getresponse()
            body = r.read()
            c.close()
            return r.status, dict(r.getheaders()), body

        self.assertEqual(get(f"/page/{self.pid}/1/scenes")[0], 404, "no cut yet")
        store.save_scenes(self.pid, None, SMALL_CUT)
        status, hdr, body = get(f"/page/{self.pid}/1/scenes")
        self.assertEqual(status, 200)
        self.assertEqual(hdr["Content-Type"], "application/json")
        self.assertEqual(json.loads(body)["scenes"][1]["id"], "two")

        flac = store.audio_file(self.pid, 1).read_bytes()
        status, hdr, body = get(f"/page/{self.pid}/1/audio")
        self.assertEqual((status, body), (200, flac))
        self.assertEqual(hdr["Accept-Ranges"], "bytes")
        self.assertEqual(hdr["Content-Type"], "audio/flac")
        status, hdr, body = get(f"/page/{self.pid}/1/audio", {"Range": "bytes=4-9"})
        self.assertEqual((status, body), (206, flac[4:10]))
        self.assertEqual(hdr["Content-Range"], f"bytes 4-9/{len(flac)}")
        self.assertEqual(get(f"/page/{self.pid}/1/audio", {"Range": f"bytes={len(flac)}-"})[0], 416)

        for path in (f"/page/{self.pid}/2/audio", f"/page/{self.pid}/1/cut",
                     f"/page/{self.pid}/1/timeline", f"/page/{self.pid}/1/audio/",
                     f"/page/{self.pid}/1/../manifest.json", "/page/p-00000000/1/audio"):
            self.assertIn(get(path)[0], (403, 404), path)
        self.assertEqual(get(f"/page/{self.pid}/1/audio", host="evil.example")[0], 403)
        # the page itself is still served as before
        self.assertEqual(get(f"/page/{self.pid}/1")[0], 200)


class FakeMouth:
    cut_overrun_s = 0.0

    def __init__(self):
        self.on_item_start = lambda *a: None
        self.on_item_end = lambda *a: None

    def say_rendered(self, *a, **k):
        pass

    def stop(self):
        pass


def loaded_player():
    m = FakeMouth()
    p = RecordingPlayer(m, {"gate": lambda: ""})
    tl = {"rate": 1000, "duration": 6.0, "sentences": [
        {"i": i, "s0": i * 3000, "s1": (i + 1) * 3000, "text": f"S{i}.", "cues": [], "marks": []}
        for i in range(2)]}
    p.load(np.zeros(6000, dtype=np.float32), tl, id="p-00000001")
    return p


class Watch(unittest.TestCase):
    def test_browser_play_pauses_the_mac_and_files_echo(self) -> None:
        p = loaded_player()
        p.play(0.0)
        self.assertEqual(p.state, PLAYING)
        heard, touched = [], []
        out = watch(p, {"playing": True, "say": "A model is a function."},
                    remember=heard.append, touch=lambda: touched.append(1))
        self.assertEqual(out, {"ok": True, "paused": True})
        self.assertEqual(p.state, PAUSED)
        self.assertEqual(heard, ["A model is a function."])
        self.assertEqual(touched, [1])

    def test_an_interrupted_recording_does_not_carry_on_over_the_browser(self) -> None:
        p = loaded_player()
        p.defer(1.0)
        self.assertEqual(p.state, INTERRUPTED)
        watch(p, {"playing": True})
        self.assertEqual(p.state, PAUSED)

    def test_paused_report_changes_nothing_and_never_starts(self) -> None:
        p = loaded_player()
        heard = []
        watch(p, {"playing": False, "say": "words"}, remember=heard.append)
        self.assertEqual(heard, [], "a paused browser is not making sound")
        self.assertNotEqual(p.state, PLAYING)


if __name__ == "__main__":
    unittest.main()
