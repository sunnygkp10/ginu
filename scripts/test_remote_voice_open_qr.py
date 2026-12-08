#!/usr/bin/env python3
"""A voice-opened remote shows its QR and passcode in the scratchpad.

`python -m vori.taskctl remote open 12h` lands in `VoiceSession._remote_verb`.
That reply goes back into the model's turn, so it carries no credential; the
QR reaches the browser only as the `pairing` STREAM that `_state_level_loop`
pulls from `_status()` every tick. This drives that whole chain with real
parts (RemoteController, VoiceSession._remote_verb/_status/_state_level_loop,
Relay) and reads what a browser client would be sent.

Run:  uv run scripts/test_remote_voice_open_qr.py
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_remote_server import FakeServer  # noqa: E402

from vori.remote.controller import RemoteController  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.relay import Relay  # noqa: E402


def main() -> int:
    fails: list[str] = []
    secret = "voice-open-qr-secret"
    runtime.reset()
    relay = Relay(runtime.get())
    frames: list[dict] = []
    relay.attach(frames.append)

    with tempfile.TemporaryDirectory() as td, FakeServer(secret=secret).start() as srv:
        path = os.path.join(td, "remote-secret")
        with open(path, "w") as fh:
            fh.write(secret)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        remote = RemoteController(base_url=srv.base_url, secret_path=path)

        shutdown = threading.Event()
        sess = SimpleNamespace(_remote=remote, _state_relay=relay,
                               _shutdown=shutdown, _state_session=None)
        sess._level_payload = lambda st: {"activity": st.get("activity", "")}
        sess._audio_fact = lambda: {}
        sess._status = lambda: VoiceSession._status(sess)
        # `_status` reads far more of the session than the pairing; hand it
        # the same pairing read it makes and nothing else.
        def status():
            return {"activity": "listening", "detail": "",
                    "pairing": remote.pairing_display()}
        sess._status = status
        t = threading.Thread(target=VoiceSession._state_level_loop, args=(sess,),
                             daemon=True)
        t.start()

        ok, reply = VoiceSession._remote_verb(sess, "open", "12h")
        pairing = [f["payload"] for f in frames
                   if f.get("type") == "stream" and f.get("kind") == "pairing"]
        deadline = time.time() + 3
        while time.time() < deadline and not any(p.get("url") for p in pairing):
            time.sleep(0.05)
            pairing = [f["payload"] for f in frames
                       if f.get("type") == "stream" and f.get("kind") == "pairing"]
        shown = next((p for p in pairing if p.get("url")), None)
        if not ok:
            fails.append(f"remote open was refused: {reply!r}")
        if shown is None:
            fails.append("no pairing stream with a url reached the browser")
        else:
            if not (shown.get("passcode") or "").isdigit():
                fails.append(f"the passcode did not arrive: {shown!r}")
            if "/r/" not in shown["url"]:
                fails.append(f"the QR url is not a pairing url: {shown['url']!r}")
            if shown["passcode"] in reply or shown["url"].rsplit("/", 1)[-1] in reply:
                fails.append("the model-facing reply carries the credential")
        remote.off()
        shutdown.set()
        t.join(2)
        relay.stop()

    for f in fails:
        print(f"  ✗ {f}")
    if not fails:
        print("  ✓ a voice-opened remote puts the QR and passcode on the "
              "browser's pairing stream, and the model's reply stays clean")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
