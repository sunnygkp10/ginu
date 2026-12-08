#!/usr/bin/env python3
"""browser-audio step 1 — the `/audio` WebSocket path.

design.md §1.1: a second socket, on the same `StateServer`, for exactly one
reason — the state-snapshot socket's queue is one bounded queue behind one
writer thread, and a several-hundred-KB `hello` sitting in it holds up
everything queued behind it (`research.md` §1). Audio gets its own
connection, its own thread, its own queue, so nothing on `/ws` can ever get
in front of it.

This file is that finding turned into a regression test, which is the whole
point of this step: infrastructure with no behavioural surface yet (nothing
in a real session reads or writes `/audio`), so the only thing worth pinning
down is the wire contract itself — delivery, ordering, the flush-epoch
discard rule (design.md §1.3), and the head-of-line independence claim,
driven at the cadence the design actually specifies: one frame every 32 ms
up, 100 ms frames down.

    python scripts/test_audio_socket.py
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

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import (  # noqa: E402
    AUDIO_KIND_MIC, AUDIO_KIND_SPEECH, StateServer, pack_audio_frame,
    unpack_audio_frame,
)

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


UP_FRAME_SAMPLES = CFG.VAD_FRAME          # 512 @ 16 kHz — design.md §1.2
UP_CADENCE_S = CFG.VAD_FRAME / CFG.SAMPLE_RATE   # 32 ms
DOWN_FRAME_SAMPLES = 2_400                # 100 ms @ 24 kHz — design.md §1.2
DOWN_CADENCE_S = 0.1

# The head-of-line phase's own competing payload (phase 4) — sized here
# rather than borrowed from whatever the real `/ws` hello happens to weigh,
# so the claim it tests stays meaningful regardless of how that protocol
# shrinks or grows.
JUNK_ACT = "test.junk"
JUNK_PAYLOAD_SIZE = 400_000


def _samples(n: int, fill: int) -> bytes:
    return np.full(n, fill, dtype="<i2").tobytes()


class AudioTestClient:
    """A raw `/audio` connection standing in for the browser page — a plain
    WebSocket client with no session, no React, nothing but the wire.

    Reading runs on its own thread, feeding a plain queue, rather than a
    per-call socket timeout on a shared generator: `messages()` is a
    generator, and a socket-level timeout firing *inside* it propagates out
    and permanently closes it (a generator doesn't survive an exception
    escaping mid-frame), which would silently drop every frame after the
    first stall. A `select()` on the raw socket has the same problem from a
    different angle — `makefile()`'s `BufferedReader` can pull an entire
    burst of already-arrived frames into its own buffer in one read, after
    which the raw socket is empty and `select()` wrongly reports nothing
    left, even though whole frames are still sitting there ready to parse.
    One thread blocking on `next()` forever sidesteps both."""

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
        self._messages: "queue.SimpleQueue" = queue.SimpleQueue()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            for opcode, payload in ws.FrameReader(self.rfile).messages():
                if opcode == ws.BINARY:
                    parsed = unpack_audio_frame(payload)
                    if parsed is not None:
                        self._messages.put(("binary", parsed))
                elif opcode == ws.TEXT:
                    try:
                        self._messages.put(("text", json.loads(payload.decode())))
                    except Exception:
                        pass
        except OSError:
            pass

    def send_binary(self, kind: int, epoch: int, seq: int, payload: bytes) -> None:
        frame = pack_audio_frame(kind, epoch, seq, payload)
        self.sock.sendall(ws.encode_frame(frame, ws.BINARY, mask=True))

    def send_text(self, msg: dict) -> None:
        self.sock.sendall(ws.encode_text(json.dumps(msg), mask=True))

    def recv(self, timeout: float = 5.0):
        """One decoded message: `("binary", (kind, epoch, seq, payload))`,
        `("text", dict)`, or `None` on timeout/close."""
        try:
            return self._messages.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class WsClient:
    """A raw `/ws` connection — just enough of the wire protocol to drive
    two different kinds of competing traffic:

    `fetch_junk()` calls a test-only act (`register_act`, wired in `main`)
    whose reply is a payload of a size THIS TEST names — the deliberately
    large competing message the head-of-line claim is tested against. It
    does not depend on the state-sync protocol's own judgment about what
    is worth inlining, so it stays valid however that protocol evolves.

    `fetch_hello()` drives the real `have`/`hello` handshake. Since the
    state-sync rewrite (T1-T12) it is no longer the several-hundred-KB
    payload this step was originally written against — the protocol now
    inlines only what's small and sends the rest as `follows` + parts
    behind it — so it is used here only to pin that shrinkage down as a
    separate, honestly-named fact, not as the head-of-line load."""

    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
             f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\n"
             f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        status = self.rfile.readline()
        assert b"101" in status, status
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self._iter = ws.FrameReader(self.rfile, max_message=64 * 1024 * 1024).messages()

    def _request(self, msg: dict) -> bytes:
        self.sock.sendall(ws.encode_text(json.dumps(msg), mask=True))
        self.sock.settimeout(10)
        opcode, payload = next(self._iter)
        assert opcode == ws.TEXT
        return payload

    def fetch_junk(self) -> bytes:
        return self._request({"type": "act", "act": JUNK_ACT})

    def fetch_hello(self) -> bytes:
        return self._request({"type": "have", "versions": {}})

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def wait_for_audio_client(srv: StateServer, timeout: float = 2.0):
    """Register the hook the next `/audio` connection will fire, and hand
    back the server-side `_AudioClient` once it does — the same seam
    `BrowserAudio` will use from step 2 on."""
    slot: dict = {}
    seen = threading.Event()

    def on_new_client(client) -> None:
        slot["client"] = client
        seen.set()

    srv.register_audio_client(on_new_client)
    return slot, seen


# -- phase 1: up direction, real cadence, delivery + ordering ----------------

def phase_up_delivery_and_ordering(srv: StateServer) -> None:
    n = 60
    received: "queue.SimpleQueue" = queue.SimpleQueue()

    def on_new_client(client) -> None:
        client.on_binary = lambda kind, epoch, seq, payload: received.put(
            (kind, epoch, seq, bytes(payload)))

    srv.register_audio_client(on_new_client)
    c = AudioTestClient(srv.port)
    time.sleep(0.05)  # let the handler attach before the first frame lands

    sent = []
    for seq in range(n):
        payload = _samples(UP_FRAME_SAMPLES, seq % 30_000)
        sent.append(payload)
        c.send_binary(AUDIO_KIND_MIC, 0, seq, payload)
        time.sleep(UP_CADENCE_S)

    got = []
    deadline = time.monotonic() + 3.0
    while len(got) < n and time.monotonic() < deadline:
        try:
            got.append(received.get(timeout=0.2))
        except queue.Empty:
            pass

    check(len(got) == n, f"up: all {n} frames sent at 32 ms cadence arrive "
                         f"(got {len(got)})")
    check(all(g[0] == AUDIO_KIND_MIC for g in got),
          "up: every frame keeps its kind byte")
    check([g[2] for g in got] == list(range(n)),
          "up: sequence numbers arrive in order, unaltered")
    check(len(got) == n and all(g[3] == sent[i] for i, g in enumerate(got)),
          "up: payload bytes round-trip exactly (delivery)")
    c.close()


# -- phase 2: down direction, real cadence, delivery + ordering --------------

def phase_down_delivery_and_ordering(srv: StateServer) -> None:
    m = 20
    slot, seen = wait_for_audio_client(srv)
    c = AudioTestClient(srv.port)
    check(seen.wait(2.0), "down: the server sees the /audio connection")
    server_client = slot["client"]

    sent = []

    def pump() -> None:
        for seq in range(m):
            payload = _samples(DOWN_FRAME_SAMPLES, seq)
            sent.append(payload)
            server_client.send_audio(AUDIO_KIND_SPEECH, 0, seq, payload)
            time.sleep(DOWN_CADENCE_S)

    t = threading.Thread(target=pump, daemon=True)
    t.start()

    got = []
    deadline = time.monotonic() + m * DOWN_CADENCE_S + 3.0
    while len(got) < m and time.monotonic() < deadline:
        msg = c.recv(timeout=1.0)
        if msg is not None and msg[0] == "binary":
            got.append(msg[1])
    t.join(timeout=2.0)

    check(len(got) == m, f"down: all {m} frames at 100 ms cadence arrive "
                         f"(got {len(got)})")
    check([g[2] for g in got] == list(range(m)),
          "down: sequence numbers arrive in order")
    check(len(got) == m and all(g[3] == sent[i] for i, g in enumerate(got)),
          "down: payload bytes round-trip exactly (delivery)")
    c.close()


# -- phase 3: the flush-epoch discard rule (design.md §1.3) ------------------

def phase_flush_epoch_discard(srv: StateServer) -> None:
    slot, seen = wait_for_audio_client(srv)
    c = AudioTestClient(srv.port)
    check(seen.wait(2.0), "flush: the server sees the /audio connection")
    server_client = slot["client"]

    stale, fresh = 40, 5
    # A burst, not paced — queued back-to-back so most are still sitting in
    # the writer's queue, unsent, when flush() runs right behind them.
    for seq in range(stale):
        server_client.send_audio(AUDIO_KIND_SPEECH, 0, seq,
                                 _samples(DOWN_FRAME_SAMPLES, seq))
    server_client.flush(1)
    for seq in range(fresh):
        server_client.send_audio(AUDIO_KIND_SPEECH, 1, seq,
                                 _samples(DOWN_FRAME_SAMPLES, 1000 + seq))

    msgs = []
    deadline = time.monotonic() + 2.0
    epoch1_seen = 0
    while time.monotonic() < deadline and epoch1_seen < fresh:
        msg = c.recv(timeout=0.3)
        if msg is None:
            continue        # an idle 0.3 s poll, not end-of-stream
        msgs.append(msg)
        if msg[0] == "binary" and msg[1][1] == 1:
            epoch1_seen += 1

    flush_idx = next((i for i, m in enumerate(msgs)
                      if m[0] == "text" and m[1].get("kind") == "flush"), None)
    check(flush_idx is not None, "flush: the flush control reaches the page")
    check(flush_idx is not None and msgs[flush_idx][1].get("epoch") == 1,
          "flush: the control carries the new epoch")
    flush_idx = flush_idx if flush_idx is not None else len(msgs)

    before = [m[1] for m in msgs[:flush_idx] if m[0] == "binary"]
    after = [m[1] for m in msgs[flush_idx + 1:] if m[0] == "binary"]

    # The one-frame race design.md §1.3 accepts as the loopback floor: the
    # writer thread may already have pulled a single stale frame off the
    # queue before flush() could clear it. Anything more means the purge
    # isn't happening.
    check(len(before) <= 1,
          f"flush: queued stale frames are purged, not delivered "
          f"({len(before)} of {stale} slipped through)")
    check(all(b[1] == 0 for b in before),
          "flush: anything that does slip through still carries the old epoch")
    check(len(after) == fresh and all(a[1] == 1 for a in after),
          f"flush: every frame after the flush marker carries the new epoch "
          f"(got {len(after)}/{fresh})")
    check([a[2] for a in after] == list(range(fresh)),
          "flush: the new epoch's frames keep their own ordering")
    c.close()


# -- phase 4: head-of-line — a giant /ws message must not move /audio timing -

def phase_head_of_line(srv: StateServer, w_sess) -> None:
    junk = "x" * 400_000
    w_sess.update(lambda d: d.update(junk=junk))
    srv.register_act(JUNK_ACT,
                      lambda params: (True, "", {"blob": "x" * JUNK_PAYLOAD_SIZE}))

    up_arrivals: "queue.SimpleQueue" = queue.SimpleQueue()
    slot, seen = wait_for_audio_client(srv)

    c = AudioTestClient(srv.port)
    assert seen.wait(2.0), "server never saw the /audio connection"
    server_client = slot["client"]
    server_client.on_binary = lambda kind, epoch, seq, payload: \
        up_arrivals.put(time.monotonic())

    down_arrivals: list[float] = []
    stop_reader = threading.Event()

    def reader() -> None:
        while not stop_reader.is_set():
            msg = c.recv(timeout=0.2)
            if msg is not None and msg[0] == "binary":
                down_arrivals.append(time.monotonic())

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()

    def run_window(hello_load: bool, n_up: int, n_down: int):
        while not up_arrivals.empty():
            up_arrivals.get_nowait()
        down_arrivals.clear()

        stop_load = threading.Event()
        junk_sizes: list[int] = []
        real_hello_sizes: list[int] = []

        def hammer() -> None:
            # A fresh connection roughly as often as a real reconnect might
            # fire one — not an unthrottled connection storm, which would
            # measure thread-churn overhead instead of the claim design.md
            # §1.1 actually makes. Each one both fetches the deliberately
            # large, test-controlled competing message (the actual
            # head-of-line load) and drives a real hello (recorded
            # separately, purely to keep §1's "shrank, not broken" finding
            # pinned down).
            while not stop_load.is_set():
                try:
                    hc = WsClient(srv.port)
                    junk_sizes.append(len(hc.fetch_junk()))
                    real_hello_sizes.append(len(hc.fetch_hello()))
                    hc.close()
                except OSError:
                    return
                time.sleep(0.1)

        load_thread = None
        if hello_load:
            load_thread = threading.Thread(target=hammer, daemon=True)
            load_thread.start()

        def up_pump():
            for seq in range(n_up):
                c.send_binary(AUDIO_KIND_MIC, 0, seq,
                             _samples(UP_FRAME_SAMPLES, seq % 30_000))
                time.sleep(UP_CADENCE_S)

        def down_pump():
            for seq in range(n_down):
                server_client.send_audio(AUDIO_KIND_SPEECH, 0, seq,
                                         _samples(DOWN_FRAME_SAMPLES, seq))
                time.sleep(DOWN_CADENCE_S)

        up_thread = threading.Thread(target=up_pump, daemon=True)
        down_thread = threading.Thread(target=down_pump, daemon=True)
        up_thread.start()
        down_thread.start()

        up_thread.join(timeout=n_up * UP_CADENCE_S + 3.0)
        down_thread.join(timeout=n_down * DOWN_CADENCE_S + 3.0)
        time.sleep(0.3)  # drain trailing arrivals
        if load_thread is not None:
            stop_load.set()
            load_thread.join(timeout=3.0)

        up_ts = []
        while True:
            try:
                up_ts.append(up_arrivals.get_nowait())
            except queue.Empty:
                break
        down_ts = list(down_arrivals)
        return up_ts, down_ts, junk_sizes, real_hello_sizes

    n = 20
    base_up, base_down, _, _ = run_window(hello_load=False, n_up=n, n_down=n)
    load_up, load_down, junk_sizes, real_hello_sizes = \
        run_window(hello_load=True, n_up=n, n_down=n)

    def deltas(ts: list[float]) -> list[float]:
        return [b - a for a, b in zip(ts, ts[1:])]

    base_up_d, load_up_d = deltas(base_up), deltas(load_up)
    base_down_d, load_down_d = deltas(base_down), deltas(load_down)

    check(len(junk_sizes) > 0 and min(junk_sizes) > 200_000,
          f"head-of-line: the /ws competing message is genuinely several "
          f"hundred KB, by construction ({min(junk_sizes) if junk_sizes else 0} "
          f"bytes)")
    # The state-sync rewrite (T1-T12) made the real hello incremental: only
    # slices small enough to inline ride in it, everything else follows as
    # named parts behind it. `w_sess` above holds a several-hundred-KB
    # slice, so a hello that still stayed small here is the direct evidence
    # that shrinkage — not breakage — is what turned the old version of this
    # guard red.
    check(len(real_hello_sizes) > 0 and max(real_hello_sizes) < 50_000,
          f"head-of-line: the real /ws hello now stays small on its own "
          f"merits — the incremental protocol, not this test's competing "
          f"load — even with a several-hundred-KB slice in the store "
          f"(max {max(real_hello_sizes) if real_hello_sizes else 0} bytes)")
    check(len(base_up_d) >= n - 3 and len(load_up_d) >= n - 3,
          "head-of-line: both up windows delivered enough frames to compare")
    check(len(base_down_d) >= n - 3 and len(load_down_d) >= n - 3,
          "head-of-line: both down windows delivered enough frames to compare")

    up_bound = max(base_up_d, default=UP_CADENCE_S) + 0.15
    down_bound = max(base_down_d, default=DOWN_CADENCE_S) + 0.15
    check(max(load_up_d, default=0.0) <= up_bound,
          f"head-of-line: /audio up timing is unmoved by the /ws load "
          f"(max gap {max(load_up_d, default=0.0)*1000:.1f} ms vs "
          f"baseline {max(base_up_d, default=0.0)*1000:.1f} ms)")
    check(max(load_down_d, default=0.0) <= down_bound,
          f"head-of-line: /audio down timing is unmoved by the /ws load "
          f"(max gap {max(load_down_d, default=0.0)*1000:.1f} ms vs "
          f"baseline {max(base_down_d, default=0.0)*1000:.1f} ms)")

    stop_reader.set()
    reader_thread.join(timeout=2.0)
    c.close()


def main() -> int:
    print("\n\033[1mthe /audio socket (browser-audio step 1)\033[0m\n")
    runtime.reset()
    rt = runtime.get()
    w_sess = rt.claim("session")
    relay = Relay(rt)

    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)

        phase_up_delivery_and_ordering(srv)
        phase_down_delivery_and_ordering(srv)
        phase_flush_epoch_discard(srv)
        phase_head_of_line(srv, w_sess)

        srv.stop()

    relay.stop()
    CFG.STATE_STORE = False
    runtime.reset()

    n = len(FAILS)
    total_checks_msg = "no /audio checks failed" if n == 0 else f"{n} FAILED"
    print(f"\n  {total_checks_msg}\n" if n == 0 else
          f"\n  \033[31m{n} check(s) failed\033[0m\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
