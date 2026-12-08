#!/usr/bin/env python3
"""remote-web-ui task 7: the frame dialect, proven unaffected by the state one.

A Mac-side session for the OLD terminal client (vori-server packages/client)
on the current controller code with REMOTE_STATE_CLIENT off — everything a
real session wires for frame mode minus the voice loop: views over a line
buffer, a status line, the mute state, the text/control/gesture handlers.
Point it at a running vori-server (packages/server dev on :8080), open the
client at /r/<token>, and drive it by hand or with Playwright.
Recorded pass, against vori-server c3cdf6f (the version deployed
before device binding, because the old client sends no public key and the
new server refuses it with a schema 400 by design — see the project notes):
pair with the passcode → the connected screen paints the buffer at 162
columns, heading "vori · 1 of 1", the status line; a wheel scroll reaches
the Mac as a gesture and the frame moves; typed text reaches the Mac and the
line it appends comes back in the next frame; mic mute and unmute reach the
Mac as  and the button flips only on the Mac's mute_ack; the
duration counts down; the ⏻ control ends the session and the screen shows
disconnected. No code change was needed.

Usage:  uv run scripts/remote_frame_mode_driver.py <pairing.json>
        (writes the token and passcode there; touch <pairing>.stop to end)
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402
from vori.remote.views import RemoteViews  # noqa: E402
from vori.screen import LineBuffer  # noqa: E402

OUT = Path(sys.argv[1])
STOP = OUT.with_suffix(".stop")
LOG = OUT.with_suffix(".events.jsonl")

# Task 7 runs with the flag OFF, on purpose — set explicitly rather than
# asserted, now that REMOTE_STATE_CLIENT defaults on (see config.py). The
# old terminal client this drives speaks the frame dialect regardless of the
# Mac's default.
CFG.REMOTE_STATE_CLIENT = False

td = tempfile.mkdtemp()
secret_path = os.path.join(td, "remote-secret")
with open(secret_path, "w") as fh:
    fh.write("dev-secret-not-for-production")
os.chmod(secret_path, stat.S_IRUSR | stat.S_IWUSR)

tap = LineBuffer(2000)
for i in range(1, 41):
    tap.append(f"line {i:02d}: the migration plan, step {i}")

events: list[dict] = []


def log(what: str, **fields) -> None:
    events.append({"what": what, "t": time.time(), **fields})
    with open(LOG, "a") as fh:
        fh.write(json.dumps({"what": what, **fields}) + "\n")


muted = {"on": False}
controller = RemoteController(
    base_url="http://127.0.0.1:8080", secret_path=secret_path, offer_poll_s=0.3)
controller.debug = lambda line: log("debug", line=line)
controller.mute_state = lambda: muted["on"]
controller.views_factory = lambda: RemoteViews(
    tap, lambda: "vori listening", window_lines=12)
controller.panels_provider = lambda: []


def on_conn(peer) -> None:
    log("peer_connected", columns=peer.columns, capability=peer.capability,
        state_mode=peer.state_mode)
    peer.on("gesture", lambda m: (log("gesture", **{k: v for k, v in m.items() if k != "type"}),
                                  controller.handle_gesture(m)))
    peer.on("text", lambda m: log("text", text=m.get("text")))

    def control(m):
        log("control", **{k: v for k, v in m.items() if k != "type"})
        if m.get("kind") == "mic":
            muted["on"] = bool(m.get("muted"))
            peer.send({"type": "session", "kind": "mute_ack", "muted": muted["on"]})
    peer.on("control", control)


controller.on_peer_connected = on_conn
controller.on_peer_closed = lambda peer: log("peer_closed")

result = controller.open(600)
if not result.ok:
    OUT.write_text(json.dumps({"ok": False, "message": result.message}))
    sys.exit(1)
OUT.write_text(json.dumps({"ok": True, "token": result.pairing.token,
                           "passcode": result.pairing.passcode,
                           "url": result.pairing.url if hasattr(result.pairing, "url") else ""}))
log("opened")
while not STOP.exists():
    time.sleep(0.2)
    if events and events[-1]["what"] == "text" and events[-1].get("text") == "append a line":
        tap.append("a new line from the Mac, after the phone asked")
        controller.mark_display_dirty()
        events.append({"what": "appended"})
off = controller.off()
log("off", ok=off.ok, status=controller.status())
controller.stop()
