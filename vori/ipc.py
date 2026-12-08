"""The verb/control transport seam.

Every JSON-line request the shell verb (`vori.taskctl`), the out-of-process
night watcher (`vori.nightwatch`), and the e2e harness (`scripts/e2e_ext.py`)
send to the session's `VerbServer` (`vori.workers`) goes through `listen()`/
`connect()` here instead of touching `socket.AF_UNIX` by hand. One seam, so
Windows — which has no AF_UNIX — gets exactly one place to differ.

Stdlib only, no vori-internal imports: `vori.nightwatch` deliberately stays
off the rest of the dependency graph (see its `socket_path()`), and this
module has to stay safe to import from there.

posix (darwin, linux): unchanged. `listen()` and `connect()` return the same
kind of `socket.socket` the call sites used to build by hand — same address,
same permissions, same framing (`sendall(json + "\\n")`,
`makefile("r").readline()`), byte for byte. The only wrapping is
`.accept()` returning the connection alone instead of the `(conn, addr)`
tuple, so the loop in `VerbServer._serve` doesn't need to know which
platform it's on.

Windows (`os.name == "nt"`): there is no filesystem socket, so the address
string (still `~/.vori/run/session.sock`, per `vori.workers.SOCKET_PATH`)
is turned into a named pipe (`\\\\.\\pipe\\vori-<user>-<hash>`) via the
stdlib's `multiprocessing.connection`, which already speaks length-framed
messages over named pipes and does a challenge-response handshake keyed by
`authkey` — that handshake, not the pipe name, is what actually restricts
the pipe to the user who started the session (the name alone doesn't stop
another local account from trying to connect). The key is a random token,
written once per `listen()` next to where the posix socket file would have
sat (`<path>.key`), readable only by the owner; `connect()` reads it back.
This has never run on a real Windows box
for exactly what was, and wasn't, exercised.
"""
from __future__ import annotations

import getpass
import multiprocessing.connection as mpconn
import os
import re
import secrets
import socket as _socket
import stat
import time
from hashlib import sha256
from pathlib import Path


def is_windows() -> bool:
    return os.name == "nt"


# -- posix: the real AF_UNIX socket, just relocated behind the seam -------


def _posix_listen(path: str, backlog: int) -> "_PosixListener":
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    sock.bind(path)
    sock.listen(backlog)
    return _PosixListener(sock)


def _posix_connect(path: str, timeout: float | None) -> _socket.socket:
    sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
    except Exception:
        sock.close()
        raise
    return sock


class _PosixListener:
    """Wraps the bound socket only to normalise `.accept()` — everything
    else (`.close()`) is the bare socket method, unchanged."""

    def __init__(self, sock: _socket.socket) -> None:
        self._sock = sock

    def accept(self) -> _socket.socket:
        conn, _addr = self._sock.accept()
        return conn

    def close(self) -> None:
        self._sock.close()


# -- windows: a named pipe via multiprocessing.connection ------------------


def _pipe_name(path: str) -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    user = re.sub(r"[^A-Za-z0-9_.-]", "_", user)
    digest = sha256(os.path.abspath(path).encode()).hexdigest()[:16]
    return rf"\\.\pipe\vori-{user}-{digest}"


def _token_path(path: str) -> Path:
    return Path(path).with_name(Path(path).name + ".key")


def _write_user_only(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


class _PipeListener:
    def __init__(self, path: str, backlog: int = 8) -> None:
        self._token_path = _token_path(path)
        authkey = secrets.token_bytes(32)
        _write_user_only(self._token_path, authkey)
        self._listener = mpconn.Listener(_pipe_name(path), family="AF_PIPE",
                                          authkey=authkey)

    def accept(self) -> "_PipeConnection":
        try:
            conn = self._listener.accept()
        except Exception as e:  # normalise to what _serve() already expects
            raise OSError(str(e)) from e
        return _PipeConnection(conn)

    def close(self) -> None:
        try:
            self._listener.close()
        finally:
            try:
                self._token_path.unlink()
            except FileNotFoundError:
                pass


class _PipeFile:
    def __init__(self, conn, timeout: float | None) -> None:
        self._conn = conn
        self._timeout = timeout

    def readline(self) -> bytes:
        if self._timeout is not None:
            if not mpconn.wait([self._conn], timeout=self._timeout):
                raise TimeoutError("pipe read timed out")
        try:
            return self._conn.recv_bytes()
        except EOFError:
            return b""


class _PipeConnection:
    """Adapts a `multiprocessing.connection.Connection` to the slice of the
    socket API the call sites use: `sendall`, `makefile("r").readline()`,
    `close`. One `send_bytes`/`recv_bytes` call carries exactly one JSON
    line — the pipe is already message-framed, so there is no partial-read
    loop to get wrong the way there would be over a raw byte stream."""

    def __init__(self, conn, timeout: float | None = None) -> None:
        self._conn = conn
        self._timeout = timeout

    def sendall(self, data: bytes) -> None:
        self._conn.send_bytes(data)

    def makefile(self, mode: str = "r") -> _PipeFile:
        return _PipeFile(self._conn, self._timeout)

    def close(self) -> None:
        self._conn.close()

    @classmethod
    def connect(cls, path: str, timeout: float | None) -> "_PipeConnection":
        authkey = _token_path(path).read_bytes()
        deadline = None if timeout is None else time.monotonic() + timeout
        delay = 0.02
        while True:
            try:
                conn = mpconn.Client(_pipe_name(path), family="AF_PIPE",
                                      authkey=authkey)
                return cls(conn, timeout)
            except OSError:
                if deadline is not None and time.monotonic() >= deadline:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 0.25)


# -- the seam ----------------------------------------------------------------


def listen(path: str, backlog: int = 8):
    """Bind and listen at `path`. Returns something with `.accept()` (one
    connection, not a tuple) and `.close()`. posix: the real AF_UNIX socket
    file, same permissions and framing as always. windows: a named pipe
    derived from `path`, plus the per-run auth token file `connect()` needs
    to read."""
    if is_windows():
        return _PipeListener(path, backlog)
    return _posix_listen(path, backlog)


def connect(path: str, timeout: float | None = None):
    """Connect to `path`. Returns something with `.sendall(bytes)`,
    `.makefile("r").readline()`, `.close()` — the same three calls every
    caller already made against a raw socket."""
    if is_windows():
        return _PipeConnection.connect(path, timeout)
    return _posix_connect(path, timeout)


def peer_pid(conn) -> int:
    """The pid of the process on the other end of an accepted connection,
    as the kernel reports it — never anything the peer sent. `0` when it
    cannot be read, which callers must treat as "unknown", never as "safe"
    (workflow redesign plan §5.3, G1).

    darwin: `getsockopt(SOL_LOCAL, LOCAL_PEERPID)` (both constants are
    literals here: Python's `socket` module does not export them).
    linux: `SO_PEERCRED`, whose first int is the pid.
    windows: `GetNamedPipeClientProcessId` on the pipe's handle. Written
    blind — this module has never run on a real Windows box — and fenced so
    any failure is `0`, i.e. the caller is treated as a lane."""
    try:
        if is_windows():
            from .platform.windows import pipe_peer
            return pipe_peer.client_pid(conn)
        import sys
        if sys.platform == "darwin":
            sol_local, local_peerpid = 0, 0x002
            return int(conn.getsockopt(sol_local, local_peerpid))
        if sys.platform.startswith("linux"):
            import struct
            raw = conn.getsockopt(_socket.SOL_SOCKET, _socket.SO_PEERCRED,
                                  struct.calcsize("3i"))
            return int(struct.unpack("3i", raw)[0])
    except Exception:
        return 0
    return 0


def unlink(path: str) -> None:
    """Best-effort cleanup after `stop()`. posix: remove the socket file.
    windows: nothing to unlink — `listen()`'s `.close()` already dropped the
    pipe and its token file."""
    if is_windows():
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
