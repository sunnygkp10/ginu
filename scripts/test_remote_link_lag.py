"""The phone's playout lag rides its link report to the Mac (htmlpad §4.5, task 2.6).

The phone sends `{type: "link", pair, conceal?, j?}` once a second; the
state server hands `j` to the peer's sender, where the session reads it to
place a cut where it was heard (§8.1).

    python scripts/test_remote_link_lag.py      (also collects under pytest)
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime, schema, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402


class Sender:
    def __init__(self) -> None:
        self.links: list = []
        self.conceals: list = []
        self.lags: list = []

    def set_link(self, pair):
        self.links.append(pair)

    def note_conceal(self, c):
        self.conceals.append(c)

    def note_playout_lag(self, j):
        self.lags.append(j)

    def __getattr__(self, name):
        return lambda *a, **k: None


class Phone:
    is_remote = True
    scopable = True

    def __init__(self) -> None:
        self.sender = Sender()

    def send_frame(self, f, tier=None):
        pass


def test_link_report_hands_j_to_the_sender():
    runtime.reset()
    rt = runtime.get()
    for n in schema.SLICES:
        rt.claim(n)
    with tempfile.TemporaryDirectory() as web:
        open(os.path.join(web, "index.html"), "w").write("<title>v</title>")
        srv = StateServer(rt, Relay(rt), port=0, web_root=web)
        srv._complain = lambda m: None
        c = Phone()

        def say(h, **m):
            return srv.handle_message(c, ws.TEXT, json.dumps(m).encode(), h)

        h = say(None, type="have", versions={}, proto=4, view={"surface": "home"})
        say(h, type="link", pair="direct", conceal=0.01, j=0.083)
        say(h, type="link", pair="direct")                  # an old phone: no j
        say(h, type="link", pair="direct", j="soon")        # not a number
        say(h, type="link", pair="direct", j=True)          # not a number either
    runtime.reset()
    assert c.sender.lags == [0.083], c.sender.lags
    assert c.sender.links == ["direct"] * 4 and c.sender.conceals == [0.01]


def main() -> int:
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception:
                import traceback
                traceback.print_exc()
                print(f"  ✗ {name}")
                fails += 1
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
