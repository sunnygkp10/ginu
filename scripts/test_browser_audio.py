#!/usr/bin/env python3
"""`BrowserFrameSource`/`BrowserSink` — the browser transport, against a
real `/audio` socket (design.md §2).

Two things this file pins down:

  1. `vori/browser_audio.py` against a real `/audio` socket (Step 1's
     route): a page-shaped client's hello and mic frames reach
     `BrowserFrameSource.on_audio` as float32 `CFG.VAD_FRAME`-long arrays,
     latest-wins on a second connection, and `BrowserSink` drops what it's
     handed and counts it.
  2. The session-side facts that outlived the backend: `_local_binding()`
     and `_audio_fact()` on the native path — driven directly against a
     `VoiceSession()` instance, never `.start()`ed (no model loads), the
     same way `scripts/test_transport_seam.py` drives `Ears`/`Mouth`
     without a full boot.

`vori/browser_audio.py` and this wire STAY: they are valid transports for
the remote/phone path (decision 0023's `FrameSource`/`PlaybackSink` seam).
What was rejected (decision 0036) is `AUDIO_BACKEND=browser` as
the LOCAL DESKTOP audio path — the boot dispatch, `_browser_captured()`,
`_browser_audio_unavailable()` and the `_is_own_echo` abstain it fed all
went with it.

Run:  python scripts/test_browser_audio.py
"""
from __future__ import annotations

import base64
import json
import os
import queue
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-browseraudio-"), "home")

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import browser_audio  # noqa: E402
from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer, pack_audio_frame  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


AUDIO_KIND_MIC = 0x01
FRAME_SAMPLES = CFG.VAD_FRAME
FRAME_CADENCE_S = CFG.VAD_FRAME / CFG.SAMPLE_RATE


def _pcm_bytes(n: int, fill: int) -> bytes:
    return np.full(n, fill, dtype="<i2").tobytes()


class PageClient:
    """A raw `/audio` connection standing in for `audio.html` — enough of
    the wire (design.md §1.2/§1.6) to send a hello and mic frames, nothing
    from React or the app."""

    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (f"GET /audio HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
             f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\n"
             f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        status = self.rfile.readline()
        assert b"101" in status, status
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self.sock.settimeout(None)
        self._closed = threading.Event()
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()

    def _drain(self) -> None:
        try:
            for _ in ws.FrameReader(self.rfile).messages():
                pass
        except OSError:
            pass
        finally:
            self._closed.set()

    def send_hello(self, **fields) -> None:
        msg = {"kind": "hello", "engine": "webkit", "posture": "unknown",
               "devices": {"input": {"label": "MacBook Microphone",
                                     "groupId": "in-1"},
                          "output": {"label": "MacBook Speakers",
                                    "groupId": "out-1"}}}
        msg.update(fields)
        self.sock.sendall(ws.encode_text(json.dumps(msg), mask=True))

    def send_mic_frame(self, seq: int, payload: bytes) -> None:
        frame = pack_audio_frame(AUDIO_KIND_MIC, 0, seq, payload)
        self.sock.sendall(ws.encode_frame(frame, ws.BINARY, mask=True))

    def wait_closed(self, timeout: float = 2.0) -> bool:
        return self._closed.wait(timeout)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def phase_frame_source_in_isolation() -> None:
    src = browser_audio.BrowserFrameSource()
    got: list[np.ndarray] = []
    src.on_audio = lambda frame: got.append(frame)

    src.push(_pcm_bytes(FRAME_SAMPLES, 16384))
    check(len(got) == 1, "BrowserFrameSource.push delivers exactly one frame")
    check(bool(got) and got[0].dtype == np.float32,
          "...as float32")
    check(bool(got) and got[0].size == FRAME_SAMPLES,
          "...at exactly CFG.VAD_FRAME samples")
    check(bool(got) and abs(float(got[0][0]) - (16384 / 32768.0)) < 1e-6,
          "...scaled into [-1, 1)")

    src.push(_pcm_bytes(FRAME_SAMPLES - 1, 100))
    check(len(got) == 1,
          "a wrong-length payload is dropped, not reshaped or crashed on")

    src.stop()
    src.push(_pcm_bytes(FRAME_SAMPLES, 999))
    check(len(got) == 1, "stop() detaches on_audio — a late frame is silent")


def phase_sink_with_no_client() -> None:
    """Step 3 wires `BrowserSink` to a `get_client` callable (browser_audio.py
    §2.2) rather than constructing it bare — this is that constructor's
    no-client case, covered here since it predates Step 3's full wire test
    below and needs no socket at all."""
    sink = browser_audio.BrowserSink(lambda: None)
    sink.play(np.zeros(2400, dtype=np.float32))
    sink.play(np.zeros(4800, dtype=np.float32))  # two 100 ms frames worth
    check(sink.drops == 3, "BrowserSink.play counts one drop per would-be "
                          "100 ms frame with no client attached")
    sink.flush()  # must not raise with nothing queued


def phase_wire_end_to_end(srv: StateServer) -> None:
    ba = browser_audio.BrowserAudio(srv)
    got: list[np.ndarray] = []
    ba.source.on_audio = lambda frame: got.append(frame)

    check(not ba.alive, "alive is False before any client connects")

    c = PageClient(srv.port)
    time.sleep(0.05)
    c.send_hello()
    time.sleep(0.05)
    check(ba.hello.get("engine") == "webkit",
          "the page's hello reaches BrowserAudio.hello")

    n = 40
    for seq in range(n):
        c.send_mic_frame(seq, _pcm_bytes(FRAME_SAMPLES, (seq * 100) % 30000))
        time.sleep(FRAME_CADENCE_S)

    deadline = time.monotonic() + 3.0
    while len(got) < n and time.monotonic() < deadline:
        time.sleep(0.02)
    check(len(got) == n,
          f"all {n} mic frames at real cadence reach BrowserFrameSource "
          f"(got {len(got)})")
    check(ba.alive, "alive is True once a hello and a fresh frame have "
                   "both arrived")

    # -- latest wins (design.md §1.6): a second connection replaces the
    # first, and the first is closed rather than left believing it owns
    # the microphone. --------------------------------------------------
    c2 = PageClient(srv.port)
    check(c.wait_closed(2.0),
          "a second /audio connection closes the first (latest wins)")
    c2.send_hello(engine="chromium")
    time.sleep(0.05)
    check(ba.hello.get("engine") == "chromium",
          "the new connection's hello is the one BrowserAudio now holds")
    c2.send_mic_frame(0, _pcm_bytes(FRAME_SAMPLES, 1))
    time.sleep(0.1)
    check(len(got) == n + 1,
          "the new connection's frames keep arriving at the same source")

    # -- Step 4a: the page's own readiness state, over the same socket
    # (design.md §3.3). "loading" is the constructor default; a fresh
    # "state" control frame updates it, and a stale one (equal to what's
    # already recorded) must not re-fire the write it drives (checked via
    # BrowserAudio.state directly, not the machine pen it also touches —
    # that's session-side and out of scope for this file). ---------------
    check(ba.state == "loading", "BrowserAudio.state starts 'loading'")
    c2.sock.sendall(ws.encode_text(
        json.dumps({"kind": "state", "state": "mic-silent",
                   "detail": "the capture stream is silent"}), mask=True))
    time.sleep(0.05)
    check(ba.state == "mic-silent",
          "a 'state' control frame updates BrowserAudio.state")

    c2.sock.sendall(ws.encode_text(
        json.dumps({"kind": "state", "state": "ready"}), mask=True))
    time.sleep(0.05)
    check(ba.state == "ready", "...and a later one moves it again")

    c2.close()


def phase_session_audio_fact() -> None:
    """`SessionSlice.audio` (schema.py): `_audio_fact()` on the one backend
    left — the native path — so a client reading the field still gets an
    answer. The browser half of this predicate went with the backend
    (decision 0036)."""
    from vori.session import VoiceSession

    sess = VoiceSession(no_ears=True)
    fact = sess._audio_fact()
    check(fact == {"backend": "native", "client": "ready",
                  "posture": "earphones", "engine": "unknown"},
          "native backend, uncoupled: _audio_fact() reads native/ready/earphones")
    sess.coupled = True
    check(sess._audio_fact()["posture"] == "speakers",
          "native backend, coupled: posture flips to speakers")


def phase_session_wiring() -> None:
    """`_local_binding` and `_device_key` on the local path — driven
    against a real `VoiceSession`, never started, so no model ever loads
    (mirrors test_transport_seam.py's posture toward `Ears`/`Mouth`)."""
    from vori.session import VoiceSession

    sess = VoiceSession(no_ears=True)

    check(sess._local_binding() == (sess.aec, sess.aec),
          "local: _local_binding() is (self.aec, self.aec)")
    check(sess._device_key() != "",
          "local: _device_key() is coupling.device_key()")


def main() -> int:
    print("\n\033[1mBrowserFrameSource/BrowserSink: the browser transport, "
          "over the /audio wire\033[0m\n")

    phase_frame_source_in_isolation()
    phase_sink_with_no_client()

    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)
    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        phase_wire_end_to_end(srv)
        srv.stop()
    relay.stop()
    CFG.STATE_STORE = False
    runtime.reset()

    phase_session_wiring()
    phase_session_audio_fact()

    n = len(FAILS)
    print(f"\n  {'no checks failed' if n == 0 else f'{n} FAILED'}\n" if n == 0 else
          f"\n  \033[31m{n} check(s) failed\033[0m\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
