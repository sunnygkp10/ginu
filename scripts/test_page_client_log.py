"""Page frame events reach the Mac's log from any client (htmlpad §7.3, task 2.10).

A desk browser's `clientlog` used to be dropped whole (only a phone has a
peer to report on); the three page frame events are kept from either, with
only their own fields, capped.

    python scripts/test_page_client_log.py      (also collects under pytest)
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
from vori.storage import audio_events  # noqa: E402


class Desk:
    is_remote = False

    def send_frame(self, f, tier=None):
        pass


def test_page_events_are_kept_from_the_desk_with_only_their_fields():
    rows = []
    real = audio_events.record
    audio_events.record = lambda ev, **f: rows.append((ev, f)) or True
    runtime.reset()
    rt = runtime.get()
    for n in schema.SLICES:
        rt.claim(n)
    try:
        with tempfile.TemporaryDirectory() as web:
            open(os.path.join(web, "index.html"), "w").write("<title>v</title>")
            srv = StateServer(rt, Relay(rt), port=0, web_root=web)
            srv._complain = lambda m: None
            c = Desk()
            h = srv.handle_message(c, ws.TEXT, json.dumps(
                {"type": "have", "versions": {}, "proto": 4}).encode(), None)
            srv.handle_message(c, ws.TEXT, json.dumps({"type": "clientlog", "events": [
                {"kind": "page_frame_dead", "page": "p-1", "after_ms": 3250, "extra": "x"},
                {"kind": "page_cue_miss", "page": "p-1", "id": "nowhere"},
                {"kind": "page_kit_error", "page": "p-1", "message": "y" * 900},
                {"kind": "phone_audio_sample", "x": 1},          # a phone's kind: not from a desk
                {"kind": "page_cue_miss", "page": True, "id": {"html": 1}},
                {"kind": "page_kit_silent", "page": "p-1", "after_ms": 4000, "x": 1},
            ]}).encode(), h)
    finally:
        audio_events.record = real
        runtime.reset()
    assert rows[0] == ("page_frame_dead", {"page": "p-1", "after_ms": 3250})
    assert rows[1] == ("page_cue_miss", {"page": "p-1", "id": "nowhere"})
    assert rows[2] == ("page_kit_error", {"page": "p-1", "message": "y" * 200})
    assert rows[3] == ("page_cue_miss", {})
    assert rows[4] == ("page_kit_silent", {"page": "p-1", "after_ms": 4000})
    assert len(rows) == 5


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
