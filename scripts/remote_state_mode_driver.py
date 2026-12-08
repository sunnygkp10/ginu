#!/usr/bin/env python3
"""remote-web-ui tasks 10–11: a Mac-side session for the REAL vori-web app.

The state-dialect twin of remote_frame_mode_driver.py: REMOTE_STATE_CLIENT
on, a real StateServer over the fixture slices with one act and one query
registered, wired into the controller the way the session wires it. Point
it at a running vori-server (packages/server dev on :8080), open vori-web's
dev server at /r/<token>, pair, and the app that loads is talking to this
process over the peer connection — ws://localhost is never involved.

Usage:  uv run scripts/remote_state_mode_driver.py <pairing.json>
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

CFG.STATE_STORE = True
CFG.REMOTE_STATE_CLIENT = True

from vori.remote.controller import RemoteController  # noqa: E402
from vori.state import fixtures, runtime, schema  # noqa: E402
from vori.state.registry import Registry  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

OUT = Path(sys.argv[1])
STOP = OUT.with_suffix(".stop")
LOG = OUT.with_suffix(".events.jsonl")


def log(what: str, **fields) -> None:
    with open(LOG, "a") as fh:
        fh.write(json.dumps({"what": what, **fields}) + "\n")


td = tempfile.mkdtemp()
secret_path = os.path.join(td, "remote-secret")
with open(secret_path, "w") as fh:
    fh.write("dev-secret-not-for-production")
os.chmod(secret_path, stat.S_IRUSR | stat.S_IWUSR)

runtime.reset()
rt = runtime.get()
writers = {name: rt.claim(name) for name in schema.SLICES}
for name, make in fixtures.ALL.items():
    data = schema.to_json(make())
    data.pop("schema_version", None)
    writers[name].update(lambda d, _data=data: d.update(_data))
srv = StateServer(rt, Relay(rt), port=0)


def mic_mute(p):
    on = bool(p.get("on"))
    writers["session"].update(
        lambda d: d.update(mic_attention="text" if on else "voice",
                           activity="muted" if on else "listening"),
        kind="session_changed")
    log("act", act="mic_mute", on=on)
    return True, "named-only" if on else "listening"


srv.register_act("mic_mute", mic_mute)
srv.register_act("say", lambda p: (log("act", act="say", text=p.get("text")), (True, "heard"))[1])
reg = Registry()
reg.query("work.list")(lambda _p: {"products": [], "projects": [], "active": ""})
srv.attach_registry(reg)
srv.register_client_gone(lambda client: log("client_gone"))

controller = RemoteController(
    base_url="http://127.0.0.1:8080", secret_path=secret_path, offer_poll_s=0.3)
controller.debug = lambda line: log("debug", line=line)
controller.state_server = srv
controller.on_peer_connected = lambda peer: log("peer_connected", state_mode=peer.state_mode)
controller.on_peer_closed = lambda peer: log("peer_closed")

result = controller.open(900)
if not result.ok:
    OUT.write_text(json.dumps({"ok": False, "message": result.message}))
    sys.exit(1)
OUT.write_text(json.dumps({"ok": True, "token": result.pairing.token,
                           "passcode": result.pairing.passcode,
                           "state_port": srv.port}))
log("opened", state_port=srv.port)
while not STOP.exists():
    time.sleep(0.2)
off = controller.off()
log("off", ok=off.ok, status=controller.status())
controller.stop()
