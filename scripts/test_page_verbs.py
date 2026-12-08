#!/usr/bin/env python3
"""The `page` verbs (htmlpad design §6.6, task 1.4 onwards), end to end over
a real unix socket through `taskctl` — the door a builder and Ginu actually
use — wired the way the session wires it (`Session._page_verb` onto
`VerbServer.on_page`).

Run:  python scripts/test_page_verbs.py
"""
from __future__ import annotations

import functools
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

FIXTURES = ROOT / "scripts" / "fixtures" / "pages"
FIXTURE = FIXTURES / "review.html"
BROKEN = '<article data-page="plain" data-title="T"><p onclick="x()">no section</p></article>'


class FakeScreen:
    """`screen.show_component`'s contract, with the real page door check."""
    def __init__(self) -> None:
        self.browser = False
        self.placed: list[dict] = []

    def show_component(self, obj: dict) -> tuple[bool, str]:
        from vori.pages import component
        bad = component.refusal(obj)
        if bad:
            return False, bad
        if not self.browser:
            return False, "no browser is attached — open the Ginu tab first"
        self.placed.append(obj)
        return True, f"showing the {obj.get('type')}"


class FakeUI:
    def __init__(self) -> None:
        self.stubs: list[dict] = []

    def width(self) -> int:
        return 100

    def show_ansi(self, ansi, plain, component=None) -> None:
        self.stubs.append({"plain": plain, "component": component})

    def event(self, *a, **k) -> None:
        pass

    def clear_pending(self, *a, **k) -> None:
        pass

    def mark_spoken(self, *a, **k) -> None:
        pass

    def finish_spoken(self, *a, **k) -> None:
        pass


class Decision:
    conversation_id = "c-test"


class FakeOutbound:
    def __init__(self) -> None:
        self.pushed: list[tuple[str, dict]] = []

    def push(self, text: str, **kw) -> None:
        self.pushed.append((text, kw))


class PageVerbs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from vori import taskctl, workers
        from vori.session import VoiceSession as Session

        cls.home = tempfile.TemporaryDirectory()
        cls._old_home = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = cls.home.name
        cls._old_sock = workers.SOCKET_PATH
        workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "page.sock")
        sess = Session.__new__(Session)
        sess._outbound = FakeOutbound()
        sess.screen = FakeScreen()
        sess.ui = FakeUI()
        sess._remote = None
        sess._continuity_decision = Decision()
        sess._conv_seq_state = ("c-test", 7)
        # the recording player, wired the way the session wires it
        import threading
        from test_page_player import FakeMouth
        sess.mouth = FakeMouth()
        sess.mouth.muted = False
        sess.mouth.is_speaking = False
        sess.mouth.playback_position = 0.0
        sess._paused = sess._landing = False
        sess._floor_hold = False
        sess._floor_held = lambda: sess._floor_hold
        sess._remember_spoken = lambda t: None
        sess._log = lambda m: None
        sess._log_turn = lambda *a, **k: None
        sess._last_audio_at = 0.0
        sess._state_session = None
        sess._drops = 0
        sess._drop_resume = lambda: setattr(sess, "_drops", sess._drops + 1)
        sess._turn_active = threading.Event()
        sess._interrupted = threading.Event()
        sess.bridge = type("B", (), {"interrupt": lambda self: setattr(sess, "_bridge_cut", True)})()
        sess._wire_player()
        sess._verb_server = workers.VerbServer(None)
        sess._verb_server.on_page = sess._page_verb     # the session's own wiring
        sess._verb_server.start()
        cls.sess = sess
        cls.taskctl = taskctl
        cls._old_request = taskctl.request
        taskctl.request = functools.partial(cls._old_request, path=workers.SOCKET_PATH)

    @classmethod
    def tearDownClass(cls) -> None:
        from vori import workers
        cls.taskctl.request = cls._old_request
        workers.SOCKET_PATH = cls._old_sock
        if cls._old_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = cls._old_home
        cls.home.cleanup()

    def run_verb(self, *argv: str, stdin: str | None = None) -> tuple[int, dict]:
        out = io.StringIO()
        old_stdin = sys.stdin
        try:
            if stdin is not None:
                sys.stdin = io.StringIO(stdin)
            with redirect_stdout(out):
                code = self.taskctl.main(["page", *argv])
        finally:
            sys.stdin = old_stdin
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_check_good_and_bad(self) -> None:
        code, r = self.run_verb("check", str(FIXTURE))
        self.assertEqual((code, r["ok"], r["steps"], r["title"]), (0, True, 5, "Review: token refresh"))
        code, r = self.run_verb("check", "--stdin", stdin=BROKEN)
        self.assertEqual((code, r["ok"]), (1, False))
        self.assertIsInstance(r["refusals"], list)
        self.assertEqual({x["rule"] for x in r["refusals"]}, {"anchor", "script"})
        from vori.pages import store
        self.assertEqual(store.list_pages(), [])          # check never saves

    def test_save_list_get(self) -> None:
        before = len(self.sess._outbound.pushed)
        code, r = self.run_verb("save", str(FIXTURE), "--task", "rev1")
        self.assertEqual((code, r["ok"], r["version"], r["steps"]), (0, True, 1, 5))
        pid = r["id"]
        self.assertRegex(pid, r"^p-[0-9a-f]{8}$")
        # Ginu is told, once, on the outbound queue
        pushed = self.sess._outbound.pushed[before:]
        self.assertEqual(len(pushed), 1)
        text, kw = pushed[0]
        self.assertIn(f'[page ready: "Review: token refresh" ({pid}), 5 steps', text)
        self.assertEqual((kw.get("tag"), kw.get("via_model")), ("page:ready", True))

        code, r = self.run_verb("list")
        self.assertIn(pid, [p["id"] for p in r["pages"]])
        code, r = self.run_verb("get", pid)
        self.assertTrue(r["text"].startswith("# Review: token refresh"))
        code, r = self.run_verb("get", pid, "--anchor", "risk-retry")
        self.assertIn("no attempt cap", r["text"])
        code, r = self.run_verb("get", pid, "--anchor", "risk-nope")
        self.assertEqual(code, 1)
        self.assertIn("has no anchor 'risk-nope'", r["error"])
        code, r = self.run_verb("get", "../etc")
        self.assertEqual(code, 1)
        self.assertIn("no page", r["error"])

    def test_save_refused_stores_nothing_and_tells_no_one(self) -> None:
        from vori.pages import store
        n, before = len(store.list_pages()), len(self.sess._outbound.pushed)
        code, r = self.run_verb("save", "--stdin", stdin=BROKEN)
        self.assertEqual((code, r["ok"]), (1, False))
        self.assertTrue(r["refusals"])
        self.assertEqual(len(store.list_pages()), n)
        self.assertEqual(len(self.sess._outbound.pushed), before)

    # ---- recordings: `page save --record` ---------------------------------

    def _render_queue(self, fail: bool = False):
        import numpy as np
        from vori.config import CFG
        from vori.pages.record import RenderQueue

        class Mouth:
            def render_sentence(self, text):
                if fail:
                    raise RuntimeError("backend exploded")
                n = CFG.TTS_SAMPLE_RATE // 10
                return np.full(n, 0.1, dtype=np.float32), [(0.0, 3)]

        q = RenderQueue(Mouth(), lambda: False, poll_s=0.01)
        self.sess._renders = q
        self.addCleanup(q.close)
        return q

    def test_record_bundle_round_trip_to_a_stored_recording(self) -> None:
        import json as _json
        from vori.pages import store
        q = self._render_queue()
        bundle = _json.dumps({"html": (FIXTURES / "recording.html").read_text(),
                              "narration": (FIXTURES / "recording.narration.md").read_text()})
        before = len(self.sess._outbound.pushed)
        code, r = self.run_verb("save", "--record", "--stdin", "--task", "rec1", stdin=bundle)
        self.assertEqual((code, r["ok"], r["status"]), (0, True, "rendering"), r)
        job = q.wait(r["job"])
        self.assertEqual(job["state"], "done", job)
        man = store.manifest(r["id"])
        self.assertEqual(man["kind"], "recording")
        self.assertGreater(man["recorded"]["duration"], 0)
        self.assertEqual(man["recorded"]["chapters"], 3)
        # one ready note, filed when the render ended, naming the recorded length
        import time
        for _ in range(100):
            if len(self.sess._outbound.pushed) > before:
                break
            time.sleep(0.01)
        text, kw = self.sess._outbound.pushed[-1]
        self.assertIn(f"({r['id']}), recorded 0:", text)
        self.assertEqual(kw.get("tag"), "page:ready")
        # and the stored page shows, opening paused with its duration
        self.sess.screen.browser = True
        code, s = self.run_verb("show", r["id"])
        self.assertTrue(s["ok"], s)
        self.assertEqual(s["duration"], man["recorded"]["duration"])

    def test_record_file_pair_form(self) -> None:
        q = self._render_queue()
        code, r = self.run_verb("save", str(FIXTURES / "recording.html"),
                                "--narration", str(FIXTURES / "recording.narration.md"),
                                "--record")
        self.assertEqual((code, r["ok"], r["status"]), (0, True, "rendering"), r)
        self.assertEqual(q.wait(r["job"])["state"], "done")

    def test_record_without_narration_is_refused_and_stores_nothing(self) -> None:
        import json as _json
        from vori.pages import store
        q = self._render_queue()
        n, pushed = len(store.list_pages()), len(self.sess._outbound.pushed)
        html = (FIXTURES / "recording.html").read_text()
        # plain save of a recording: refused, with a pointer to --record
        code, r = self.run_verb("save", "--stdin", stdin=html)
        self.assertEqual((code, r["ok"]), (1, False))
        self.assertIn("needs its narration", _json.dumps(r["refusals"]))
        self.assertIn("--record", r["error"])
        # a bundle with empty narration: refused the same way
        code, r = self.run_verb("save", "--record", "--stdin",
                                stdin=_json.dumps({"html": html, "narration": ""}))
        self.assertEqual((code, r["ok"]), (1, False))
        self.assertEqual({x["rule"] for x in r["refusals"]}, {"narration"})
        # a bad marker: refusal list, nothing queued
        bad = (FIXTURES / "recording.narration.md").read_text().replace(
            "<at>delay</at>", "<at>nope</at>")
        code, r = self.run_verb("save", "--record", "--stdin",
                                stdin=_json.dumps({"html": html, "narration": bad}))
        self.assertIn("marker", {x["rule"] for x in r["refusals"]})
        # a bundle that is not a bundle
        code, r = self.run_verb("save", "--record", "--stdin", stdin="<article>")
        self.assertEqual(code, 2)
        self.assertEqual(len(store.list_pages()), n)
        self.assertEqual(len(self.sess._outbound.pushed), pushed)
        self.assertEqual(q._q.qsize(), 0)

    def test_record_of_a_plain_page_is_refused(self) -> None:
        import json as _json
        self._render_queue()
        code, r = self.run_verb("save", "--record", "--stdin", stdin=_json.dumps(
            {"html": FIXTURE.read_text(), "narration": "## a\nhello."}))
        self.assertEqual((code, r["ok"]), (1, False))
        self.assertIn("data-page=\"recording\"", r["error"])

    def test_a_failed_render_files_a_failure_note(self) -> None:
        import json as _json, time
        q = self._render_queue(fail=True)
        before = len(self.sess._outbound.pushed)
        bundle = _json.dumps({"html": (FIXTURES / "recording.html").read_text(),
                              "narration": (FIXTURES / "recording.narration.md").read_text()})
        _, r = self.run_verb("save", "--record", "--stdin", stdin=bundle)
        self.assertEqual(q.wait(r["job"])["state"], "failed")
        for _ in range(100):
            if len(self.sess._outbound.pushed) > before:
                break
            time.sleep(0.01)
        self.assertIn("page render failed", self.sess._outbound.pushed[-1][0])
        self.assertIn("backend exploded", self.sess._outbound.pushed[-1][0])

    def test_record_with_no_render_queue_fails_by_name(self) -> None:
        from vori.pages import verbs
        r = verbs.handle({"action": "save", "record": True, "narration": (FIXTURES / "recording.narration.md").read_text(),
                          "fragment": (FIXTURES / "recording.html").read_text()},
                         verbs.Host())
        self.assertFalse(r["ok"])
        self.assertIn("no host session is rendering", r["error"])

    def test_show(self) -> None:
        from vori.pages import store
        _, r = self.run_verb("save", str(FIXTURE))
        pid = r["id"]
        screen, ui = self.sess.screen, self.sess.ui
        # no browser: not a failure — the conversation stub is the record
        screen.browser, n = False, len(ui.stubs)
        code, r = self.run_verb("show", pid)
        self.assertEqual((code, r["ok"]), (0, True))
        self.assertIn("no browser", r["status"])
        self.assertEqual(len(ui.stubs), n + 1)
        stub = ui.stubs[-1]["component"]
        self.assertEqual(set(stub), {"type", "page", "version", "title", "text"})
        self.assertEqual((stub["type"], stub["page"], stub["version"]), ("page", pid, 1))
        self.assertTrue(stub["text"].startswith("# Review: token refresh"))
        self.assertNotIn("<article", json.dumps(stub))       # the HTML never travels
        # with a browser: placed, outline returned, the turn recorded
        screen.browser = True
        code, r = self.run_verb("show", pid)
        self.assertEqual((code, r["ok"], r["steps"]), (0, True, 5))
        self.assertEqual(screen.placed[-1]["page"], pid)
        outline = {row["id"]: row for row in r["outline"]}
        self.assertEqual(outline["risks"]["step"], 3)
        self.assertTrue(outline["summary"]["text"].startswith("Moves the access-token"))
        shown = store.manifest(pid)["shown"]
        self.assertEqual([(s["conv"], s["seq"]) for s in shown], [("c-test", 7), ("c-test", 7)])
        self.assertEqual(self.sess._conv_seq_state, ("c-test", 7))   # peeked, not taken

    def test_show_refusals(self) -> None:
        for bad in ("p-00000000", "../x", "p-zz"):
            with self.subTest(bad=bad):
                code, r = self.run_verb("show", bad)
                self.assertEqual((code, r["ok"]), (1, False))
                self.assertIn(f"no page {bad[:20]!r}", r["error"])

    def test_show_component_door(self) -> None:
        """A hand-built `page` push through show-component is rebuilt from the
        store; an unknown id is refused by name and nothing is placed."""
        from vori import workers
        _, r = self.run_verb("save", str(FIXTURE))
        pid = r["id"]
        got: list[dict] = []
        server = workers.VerbServer(None, on_component=lambda o: (got.append(o) or (True, "shown")))
        reply = server._dispatch({"verb": "show-component", "component": {
            "type": "page", "page": pid, "version": 1, "title": "forged", "text": "forged"}})
        self.assertTrue(reply["ok"])
        self.assertEqual(got[-1]["title"], "Review: token refresh")
        self.assertTrue(got[-1]["text"].startswith("# Review"))
        reply = server._dispatch({"verb": "show-component", "component": {
            "type": "page", "page": "p-deadbeef"}})
        self.assertFalse(reply["ok"])
        self.assertIn("no page 'p-deadbeef'", reply["error"])
        self.assertEqual(len(got), 1)

    # ---- page player (3C.4) ------------------------------------------

    def _recording(self) -> str:
        """A saved page whose manifest says it is a recording, and a fake
        store reader that returns the fixture timeline (3B.5 lands the
        real one)."""
        from vori.pages import store
        from test_page_player import make
        _, r = self.run_verb("save", str(FIXTURE))
        pid = r["id"]
        man = store.manifest(pid)
        man["recorded"] = {"duration": 18.0}
        store._write_manifest(pid, man)
        tl, pcm = make()
        tl["chapters"] = [{"id": "intro", "title": "Intro", "start": 0.0, "end": 9.0, "first": 0},
                          {"id": "risks", "title": "Risks", "start": 9.0, "end": 18.0, "first": 3}]
        store.load_recording = lambda page_id, version: (pcm, tl)
        self.addCleanup(lambda: delattr(store, "load_recording"))
        # other tests expect an empty store: take every page back out
        self.addCleanup(lambda: [store.delete(m["id"]) for m in store.list_pages()])
        self.sess._page_on_screen = lambda: {pid}
        s = self.sess
        s.mouth.calls.clear()
        s._player.load(pcm, tl)      # reset to a known idle state
        s._player.id = ""            # ...and "not loaded for any page"
        s._player._tl = None
        s._paused = s._landing = False
        s._floor_hold = False
        s.mouth.muted = False
        return pid

    def test_player_verbs_round(self) -> None:
        pid = self._recording()
        code, r = self.run_verb("player", "play")
        self.assertEqual((code, r["ok"], r["state"], r["id"]), (0, True, "playing", pid))
        self.assertEqual(r["title"], "Review: token refresh")
        self.assertEqual(self.sess.mouth.calls[0][0], "Sentence number 0.")
        code, r = self.run_verb("player", "pause")
        self.assertEqual((r["ok"], r["state"], r["reason"]), (True, "paused", "paused by request"))
        code, r = self.run_verb("player", "seek", "risks")      # a chapter id resolves to its start
        self.assertAlmostEqual(r["t"], 9.0, places=3)
        self.assertEqual(r["state"], "paused")                   # seek while paused only moves t
        code, r = self.run_verb("player", "seek", "no-such-chapter")
        self.assertEqual(code, 1)
        self.assertIn("intro, risks", r["error"])
        self.sess.mouth.calls.clear()
        code, r = self.run_verb("player", "play", "--from", "risks")
        self.assertEqual((r["ok"], r["state"]), (True, "playing"))
        self.assertEqual(self.sess.mouth.calls[0][0], "Sentence number 3.")
        code, r = self.run_verb("player", "status")
        self.assertEqual((r["ok"], r["state"], r["duration"]), (True, "playing", 18.0))
        code, r = self.run_verb("player", "stop")
        self.assertEqual(r["state"], "idle")

    def test_player_refusals_by_name(self) -> None:
        self._recording()
        self.sess.mouth.muted = True
        code, r = self.run_verb("player", "play")
        self.assertEqual((code, r["ok"]), (1, False))
        self.assertIn("text mode", r["error"])
        self.assertEqual(self.sess.mouth.calls, [])
        self.sess.mouth.muted = False
        self.sess._paused = True
        code, r = self.run_verb("player", "play")
        self.assertIn("paused", r["error"])
        self.sess._paused = False
        code, r = self.run_verb("player", "pause")
        self.assertIn("not playing", r["error"])
        for argv in (("player",), ("player", "frob"), ("player", "seek"), ("player", "pause", "x"),
                     ("player", "play", "--speed")):
            code, r = self.run_verb(*argv)
            self.assertEqual((code, r["ok"]), (2, False), argv)

    def test_player_not_a_recording(self) -> None:
        self._recording()
        _, r = self.run_verb("save", str(FIXTURE))
        code, r = self.run_verb("player", "play", r["id"])
        self.assertEqual(code, 1)
        self.assertIn("is not a recording", r["error"])

    def test_ginu_play_waits_for_the_gap(self) -> None:
        import time
        self._recording()
        s = self.sess
        s._floor_hold = True                # Ginu's own reply is mid-sentence
        code, r = self.run_verb("player", "play")
        self.assertEqual((r["ok"], r.get("queued")), (True, True))
        self.assertEqual(s.mouth.stops, 0)  # it cuts nothing
        self.assertEqual(s.mouth.calls, [])
        s._floor_hold = False
        for _ in range(30):
            if s.mouth.calls:
                break
            time.sleep(0.05)
        self.assertEqual(s._player.state, "playing")

    def test_browser_play_cuts_a_reply_in_flight(self) -> None:
        import time
        from vori import tours
        pid = self._recording()
        s = self.sess
        s._floor_hold = True                       # a reply is being spoken
        s._turn_active.set()
        s.mouth.stops = 0
        s._drops = 0
        s._bridge_cut = False
        t0 = time.monotonic()
        reply = s._player_command({"cmd": "play", "t": None, "id": None}, tours.PERSON)
        took = time.monotonic() - t0
        s._turn_active.clear()
        self.assertTrue(reply["ok"], reply)
        self.assertLess(took, 0.3)
        self.assertGreaterEqual(s.mouth.stops, 1)
        self.assertEqual((s._drops, s._bridge_cut, s._interrupted.is_set()), (1, True, True))
        self.assertEqual(s._player.state, "playing")
        self.assertEqual(s.mouth.calls[0][0], "Sentence number 0.")
        # the same press with the recording already loaded cuts too
        s._player.stop()
        s.mouth.stops = 0
        s._drops = 0
        s._floor_hold = True
        reply = s._player_command({"cmd": "play"}, tours.PERSON)
        self.assertTrue(reply["ok"], reply)
        self.assertGreaterEqual(s.mouth.stops, 1)
        self.assertEqual(s._drops, 1)
        # and the browser press is still refused in text mode: no cut happens
        s._player.stop()
        s.mouth.muted = True
        s.mouth.stops = 0
        reply = s._player_command({"cmd": "play"}, tours.PERSON)
        self.assertFalse(reply["ok"])
        self.assertEqual(s.mouth.stops, 0)

    def test_position_is_remembered_across_a_restart(self) -> None:
        from vori.pages import store
        pid = self._recording()
        s = self.sess
        s.screen.browser = True
        self.addCleanup(lambda: setattr(s.screen, "browser", False))
        code, r = self.run_verb("player", "play", "--from", "12.3")
        self.assertTrue(r["ok"])
        self.assertIsNone(store.manifest(pid).get("resume_at"))
        self.assertIsNotNone(store.manifest(pid).get("last_played"))   # written at start
        text = "Sentence number 4."
        s.mouth.on_item_start(text, [])
        s.mouth.on_item_end(text, 1.2)                  # someone else cuts it 1.2 s in
        self.assertEqual(s._player.state, "interrupted")
        self.assertAlmostEqual(store.manifest(pid).get("resume_at"), 13.5, delta=0.1)
        # the restart: a brand-new player, nothing in memory
        s.mouth.on_item_start = s.mouth.on_item_end = lambda *a: None
        s._wire_player()
        s._player_from = None
        code, r = self.run_verb("show", pid)
        self.assertTrue(r["ok"], r)
        self.assertAlmostEqual(r["resume_at"], 13.5, delta=0.1)
        self.assertEqual(r["duration"], 18.0)
        # and play carries on from there, not from the top
        s.mouth.calls.clear()
        s._page_on_screen = lambda: {pid}
        code, r = self.run_verb("player", "play")
        self.assertTrue(r["ok"], r)
        self.assertEqual(s.mouth.calls[0][0], text)
        self.assertAlmostEqual(s.mouth.calls[0][1].size / 1000, 1.5, delta=0.01)

    def test_a_recording_that_ran_out_stores_zero(self) -> None:
        from vori.pages import store
        pid = self._recording()
        s = self.sess
        self.run_verb("player", "play", "--from", "15")
        for k in (5,):
            text = f"Sentence number {k}."
            s.mouth.on_item_start(text, [])
            s.mouth.on_item_end(text, 3.0)
        self.assertEqual(s._player.state, "ended")
        self.assertEqual(store.manifest(pid).get("resume_at"), 0.0)

    def test_argv_refusals(self) -> None:
        for argv in ((), ("check",), ("save", "a", "b"), ("get",), ("get", "p-1", "--x", "y"),
                     ("list", "x"), ("frob",), ("check", "/no/such/file.html")):
            with self.subTest(argv=argv):
                code, r = self.run_verb(*argv)
                self.assertEqual((code, r["ok"]), (2, False))


if __name__ == "__main__":
    unittest.main()
