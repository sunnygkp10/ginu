#!/usr/bin/env python3
"""Pause takes effect at once (pressing Pause while Ginu spoke did not stop the
voice, and the button spun before anything happened).

Two halves of one promise:

  §1  The mouth is cut first. `_set_paused` cut the speaker only AFTER the
      state-store write for the pause slice, so anything slow in that write
      (the store, its subscribers) kept the voice running. Speech playing +
      pause -> the sink is flushed before the slice write is even reached.
  §2  The click is acknowledged without waiting on anything queued ahead of
      it. The page's acts/queries ran on the connection's one reader thread,
      so a slow query in flight left the pause frame unread in the socket
      and the button on its spinner. A pause act sent behind a 1.5 s handler
      is acked well inside that.

Run:  python scripts/test_pause_immediate.py
"""
from __future__ import annotations

import base64
import json
import os
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-pauseimm-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")

import numpy as np                                                 # noqa: E402

from vori import pause, ui                                         # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.mouth import Mouth                                       # noqa: E402
from vori.session import VoiceSession                              # noqa: E402
from vori.state import runtime, ws                                 # noqa: E402
from vori.state.relay import Relay                                 # noqa: E402
from vori.state.server import StateServer                          # noqa: E402

CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.DIAGNOSTICS = False

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


class Sink:
    def __init__(self) -> None:
        self.flushed_at: float | None = None

    def play(self, audio) -> None:
        pass

    def flush(self) -> None:
        if self.flushed_at is None:
            self.flushed_at = time.monotonic()


def section1() -> None:
    print("\n\033[1m1. speech playing + pause: the mouth is cut before the slice write\033[0m")
    pause.clear()
    pause.clear_reports_paused()
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.VOICE, announce=False, door="test")
    sess._log = lambda *a, **k: None
    sink = Sink()
    mouth = Mouth(sink=sink)
    sess.mouth = mouth
    item = np.ones(int(CFG.TTS_SAMPLE_RATE * 6), dtype=np.float32) * 0.1
    mouth._audio_q.put(item)
    mouth._audio_q.put(None)
    loop = threading.Thread(target=mouth._play_loop_aec, daemon=True)
    loop.start()
    time.sleep(0.3)

    # The state store (and whatever subscribes to it) is slow right now.
    sess._state_machine_pause_sync = lambda: time.sleep(0.6)
    t0 = time.monotonic()
    th = threading.Thread(target=lambda: sess._set_paused(True, "ui-pause"),
                          daemon=True)
    th.start()
    time.sleep(0.25)
    cut = sink.flushed_at is not None
    check("playback flushed within a quarter second, ahead of the slow slice write",
          cut, f"flushed_at={'never' if sink.flushed_at is None else round(sink.flushed_at - t0, 3)}")
    th.join(3.0)
    loop.join(2.0)
    check("the conversation is marked paused", sess._paused is True)
    check("and the mouth is no longer playing", not loop.is_alive())
    pause.clear()


def section2() -> None:
    print("\n\033[1m2. the pause click is acked without waiting on a slow handler ahead of it\033[0m")
    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)
    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        srv._complain = lambda m: None
        started = threading.Event()

        def slow(p):
            started.set()
            time.sleep(1.5)
            return True, "slow done"

        srv.register_act("slowone", slow)
        srv.register_act("pause", lambda p: (True, "paused", {"paused": True}))

        sock = socket.create_connection(("127.0.0.1", srv.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\nOrigin: http://127.0.0.1:{srv.port}\r\n"
                      f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        rfile = sock.makefile("rb")
        rfile.readline()
        while rfile.readline() not in (b"\r\n", b""):
            pass
        frames = ws.FrameReader(rfile).messages()
        sock.sendall(ws.encode_text(json.dumps(
            {"type": "act", "act": "slowone", "rid": "r-slow"}), mask=True))
        started.wait(2.0)
        t0 = time.monotonic()
        sock.sendall(ws.encode_text(json.dumps(
            {"type": "act", "act": "pause", "on": True, "rid": "r-pause"}), mask=True))
        got_at = None
        sock.settimeout(8)
        for _opcode, payload in frames:
            msg = json.loads(payload.decode())
            if msg.get("type") == "ack" and msg.get("rid") == "r-pause":
                got_at = time.monotonic() - t0
                break
        check("pause acked inside 0.5 s while a 1.5 s handler is still running",
              got_at is not None and got_at < 0.5,
              f"acked after {got_at}")
        sock.close()
        srv.stop()


section1()
section2()
print(f"\n  {'all passed' if not FAILS else str(len(FAILS)) + ' FAILED'}\n")
sys.exit(1 if FAILS else 0)
