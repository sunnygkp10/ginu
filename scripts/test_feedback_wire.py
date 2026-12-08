#!/usr/bin/env python3
"""The feedback door, tested from the socket in: a bug report sent as the web
client frames it must reach the outbound POST to /api/feedback.
`test_feedback.py` calls `FeedbackActs.submit` directly and never saw the bug
(the form's `type` param overwrote the frame's own `type`, and the server
dropped the frame without a word). This drives a real WebSocket. The network is
mocked: nothing here reaches the real API.

Run:  python scripts/test_feedback_wire.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import feedback  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402
from test_state_server import TestClient  # noqa: E402


def wait_for(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


class FeedbackWireTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._prior_home = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self._tmp.name
        mock.patch.object(
            feedback, "_credentials",
            return_value=({}, {"report_key": "r_abcdefghijklmnopqrstuv"}),
        ).start()
        runtime.reset()
        self.complaints: list[str] = []
        self.transport = mock.Mock(return_value={"status": "received"})
        self.acts = feedback.FeedbackActs(session_id="s", transport=self.transport)
        self.srv = StateServer(runtime.get(), Relay(runtime.get()), port=0,
                               web_root=self._tmp.name,
                               complain=self.complaints.append)
        self.acts.register(self.srv)
        self.client = TestClient(self.srv.port)
        self.client.send({"type": "have", "versions": {}})
        self.assertEqual(self.client.recv()["type"], "hello")

    def tearDown(self) -> None:
        self.client.close()
        self.acts.stop_for_tests()
        mock.patch.stopall()
        if self._prior_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._prior_home
        self._tmp.cleanup()

    def test_bug_report_frame_reaches_the_feedback_post(self) -> None:
        # exactly the frame connection.ts act() builds for the form's params
        self.client.send({
            "type": "act", "act": "feedback_submit", "rid": "r-1",
            "kind": "bug", "title": "Mic dropped", "text": "It just stopped.",
            "include_log": False,
        })
        ack = self.client.recv()
        self.assertEqual(ack["type"], "ack")
        self.assertTrue(ack["ok"], ack)
        self.assertEqual(ack["rid"], "r-1")
        self.assertTrue(ack["data"]["reference"])
        self.assertTrue(wait_for(lambda: self.transport.called),
                        "the report never reached the outbound POST")
        url, body = self.transport.call_args.args[:2]
        self.assertEqual(url, feedback._FEEDBACK_URL)
        self.assertTrue(url.endswith("/api/feedback"))
        self.assertEqual(body["type"], "bug")
        self.assertEqual(body["title"], "Mic dropped")
        self.assertEqual(body["text"], "It just stopped.")
        self.assertEqual(body["report_key"], "r_abcdefghijklmnopqrstuv")

    def test_a_dropped_frame_is_logged_not_silent(self) -> None:
        # the old client's shape: `type` clobbered by the form's own field
        self.client.send({"type": "bug", "act": "feedback_submit",
                          "rid": "r-2", "title": "t", "text": "x"})
        self.client.send({"type": "ping", "t": 1})   # round trip = processed
        self.assertEqual(self.client.recv()["type"], "pong")
        self.assertTrue(
            any("'bug'" in m and "feedback_submit" in m for m in self.complaints),
            self.complaints)
        self.assertFalse(self.transport.called)


if __name__ == "__main__":
    unittest.main()
