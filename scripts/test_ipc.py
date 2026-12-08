#!/usr/bin/env python3
"""winsock/1 — the verb/control transport seam (vori/ipc.py).

Two things this proves:

1. On posix, `listen()`/`connect()` round-trip a real request/reply over a
   real AF_UNIX socket — the exact JSON-lines shape `taskctl.request()` and
   `VerbServer._handle` speak — and the socket file lands with the address
   given, nothing more.
2. Forcing `is_windows()` to True on THIS (posix) machine exercises the
   Windows dispatch for real: a fake pipe pair (standing in for
   `multiprocessing.connection`'s AF_PIPE backend, which doesn't exist on
   posix) proves the naming/authkey/framing logic end to end, and then the
   REAL `multiprocessing.connection.Listener(family="AF_PIPE")` is called
   with nothing faked, to see it actually fail on this machine the way any
   accidental "which branch am I in" bug would be caught — proof the code
   truly takes the Windows path rather than silently staying on AF_UNIX.
None of this proves the real Windows named-pipe/authkey path works on an
actual Windows box.

Run:  .venv/bin/python scripts/test_ipc.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import ipc  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def serve_once(listener, reply_fn) -> None:
    conn = listener.accept()
    try:
        req = json.loads(conn.makefile("r").readline())
        conn.sendall((json.dumps(reply_fn(req)) + "\n").encode())
    finally:
        conn.close()


print("\n  posix: a real round trip over a real AF_UNIX socket\n")

sock_path = os.path.join(tempfile.mkdtemp(), "test.sock")
listener = ipc.listen(sock_path, backlog=4)
check("the address exists as a real socket file", os.path.exists(sock_path))

t = threading.Thread(target=serve_once, args=(
    listener, lambda req: {"ok": True, "echo": req.get("verb")}), daemon=True)
t.start()

conn = ipc.connect(sock_path, timeout=5)
conn.sendall((json.dumps({"verb": "ping"}) + "\n").encode())
reply = json.loads(conn.makefile("r").readline())
conn.close()
t.join(timeout=5)

check("the reply round-tripped", reply == {"ok": True, "echo": "ping"},
      detail=repr(reply))

listener.close()
ipc.unlink(sock_path)
check("unlink() removes the socket file", not os.path.exists(sock_path))

print("\n  posix: a stale socket file is replaced, not refused\n")

sock_path2 = os.path.join(tempfile.mkdtemp(), "stale.sock")
with open(sock_path2, "w") as f:
    f.write("not a socket")
listener2 = ipc.listen(sock_path2, backlog=4)
check("bind() succeeded over the stale file", os.path.exists(sock_path2))
listener2.close()
ipc.unlink(sock_path2)

print("\n  posix: connect() closes the socket on a failed connect\n")

nobody_home = os.path.join(tempfile.mkdtemp(), "nobody.sock")
try:
    ipc.connect(nobody_home, timeout=1)
    check("connecting to nothing raises", False, "no exception raised")
except OSError:
    check("connecting to nothing raises OSError", True)


print("\n  windows: forcing the dispatch on this (posix) machine\n")

real_is_windows = ipc.is_windows
ipc.is_windows = lambda: True  # noqa: E731 — the seam's own switch, forced


class FakePipeEnd:
    """Stands in for a `multiprocessing.connection.Connection`: the pair
    below is a real, connected `socket.socketpair()`, so `send_bytes`/
    `recv_bytes` really cross a real kernel boundary — only the AF_PIPE
    *transport* underneath `multiprocessing.connection` is faked, not the
    message-framing contract `_PipeConnection`/`_PipeFile` build on it."""

    def __init__(self, sock) -> None:
        self._sock = sock

    def send_bytes(self, data: bytes) -> None:
        self._sock.sendall(len(data).to_bytes(4, "big") + data)

    def recv_bytes(self) -> bytes:
        import socket as _s
        header = b""
        while len(header) < 4:
            chunk = self._sock.recv(4 - len(header))
            if not chunk:
                raise EOFError()
            header += chunk
        n = int.from_bytes(header, "big")
        buf = b""
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise EOFError()
            buf += chunk
        return buf

    def close(self) -> None:
        self._sock.close()

    def fileno(self) -> int:
        # `multiprocessing.connection.wait()` (used by `_PipeFile.readline()`
        # when a timeout is set) selects on this — the one place the fake
        # has to look like a real Connection rather than just carrying
        # bytes across a real socketpair.
        return self._sock.fileno()


class FakePipeListener:
    """One pending fake pipe per `Listener(...)` call — enough to prove
    `_PipeListener`/`_PipeConnection` build the right calls with the right
    authkey, not to model Windows' real multi-instance pipe backlog."""

    last_address = None
    last_authkey = None

    def __init__(self, address, family=None, authkey=None) -> None:
        FakePipeListener.last_address = address
        FakePipeListener.last_authkey = authkey
        import socket as _s
        self._server_end, self._client_end = _s.socketpair()
        self._accepted = False

    def accept(self):
        self._accepted = True
        return FakePipeEnd(self._server_end)

    def close(self) -> None:
        self._server_end.close()


def fake_client(address, family=None, authkey=None):
    check("the client asked for the same pipe name the listener bound",
          address == FakePipeListener.last_address, detail=address)
    check("the client presented the listener's own authkey",
          authkey == FakePipeListener.last_authkey)
    return FakePipeEnd(FakePipeListener.last_listener._client_end)


real_listener_cls = ipc.mpconn.Listener
real_client_fn = ipc.mpconn.Client


def _tracking_listener(address, family=None, authkey=None):
    inst = FakePipeListener(address, family=family, authkey=authkey)
    FakePipeListener.last_listener = inst
    return inst


ipc.mpconn.Listener = _tracking_listener
ipc.mpconn.Client = fake_client

try:
    win_sock_path = os.path.join(tempfile.mkdtemp(), "session.sock")
    win_listener = ipc.listen(win_sock_path, backlog=4)
    check("listen() dispatched to the pipe listener, not AF_UNIX",
          isinstance(win_listener, ipc._PipeListener))
    check("a real socket file was NOT created for the pipe path",
          not os.path.exists(win_sock_path))

    token_file = ipc._token_path(win_sock_path)
    check("the authkey landed in a user-only token file",
          token_file.exists())

    win_conn = ipc.connect(win_sock_path, timeout=5)
    check("connect() dispatched to the pipe connection, not AF_UNIX",
          isinstance(win_conn, ipc._PipeConnection))

    win_conn.sendall((json.dumps({"verb": "ping"}) + "\n").encode())
    server_conn = win_listener.accept()
    req = json.loads(server_conn.makefile("r").readline())
    server_conn.sendall((json.dumps({"ok": True, "echo": req["verb"]}) +
                         "\n").encode())
    win_reply = json.loads(win_conn.makefile("r").readline())
    check("a full request/reply round-tripped over the fake pipe",
          win_reply == {"ok": True, "echo": "ping"}, detail=repr(win_reply))

    win_conn.close()
    server_conn.close()
    win_listener.close()
    check("close() drops the token file too", not token_file.exists())
finally:
    ipc.mpconn.Listener = real_listener_cls
    ipc.mpconn.Client = real_client_fn

print("\n  windows: break it for real — no fakes, see the actual failure\n")

try:
    real_pipe_path = os.path.join(tempfile.mkdtemp(), "real.sock")
    ipc.listen(real_pipe_path)
    check("a real AF_PIPE listener on posix should not succeed", False,
          "listen() returned instead of raising")
except ValueError as e:
    # multiprocessing.connection's own guard: "Family AF_PIPE is not
    # recognized" on any platform that isn't win32. Seeing exactly this
    # confirms the seam really called into the Windows branch — a bug that
    # accidentally kept it on AF_UNIX would have succeeded instead.
    check("...and it fails with multiprocessing's own AF_PIPE guard",
          "AF_PIPE" in str(e), detail=str(e))

ipc.is_windows = real_is_windows
check("restoring is_windows() brings back the real posix path",
      ipc.is_windows() is False)

restored_path = os.path.join(tempfile.mkdtemp(), "restored.sock")
restored_listener = ipc.listen(restored_path)
check("...and listen() is a real AF_UNIX socket again",
      isinstance(restored_listener, ipc._PosixListener) and
      os.path.exists(restored_path))
restored_listener.close()
ipc.unlink(restored_path)


passed = sum(_results)
total = len(_results)
print(f"\n  {passed}/{total} passed\n")
sys.exit(0 if passed == total else 1)
