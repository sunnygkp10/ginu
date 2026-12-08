"""A minimal RFC 6455 WebSocket layer — stdlib only, localhost-grade.

Deliberately not a dependency: the repo's lean-deps rule, plus the
practical trap that an `uv sync` from another branch prunes undeclared
packages (the en-core-web-sm lesson). The server speaks to exactly one
kind of peer — a browser on this machine or the phone's data-channel
bridge — so the subset is small: text frames, ping/pong, close,
client-masked input, server-unmasked output, continuation reassembly.

Framing only; sockets and HTTP live in server.py.
"""

from __future__ import annotations

import base64
import hashlib
import os
import struct

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

TEXT, BINARY, CLOSE, PING, PONG, CONTINUATION = 0x1, 0x2, 0x8, 0x9, 0xA, 0x0


def accept_key(client_key: str) -> str:
    digest = hashlib.sha1((client_key + GUID).encode()).digest()
    return base64.b64encode(digest).decode()


def encode_frame(payload: bytes, opcode: int = TEXT, mask: bool = False) -> bytes:
    """A single unfragmented frame. Servers send unmasked; clients (the
    tests) set mask=True as the RFC requires of them."""
    head = bytearray([0x80 | opcode])
    n = len(payload)
    mask_bit = 0x80 if mask else 0x00
    if n < 126:
        head.append(mask_bit | n)
    elif n < 65536:
        head.append(mask_bit | 126)
        head += struct.pack(">H", n)
    else:
        head.append(mask_bit | 127)
        head += struct.pack(">Q", n)
    if mask:
        key = os.urandom(4)
        head += key
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(head) + payload


def encode_text(text: str, mask: bool = False) -> bytes:
    return encode_frame(text.encode(), TEXT, mask)


def encode_close(code: int = 1000) -> bytes:
    return encode_frame(struct.pack(">H", code), CLOSE)


class FrameReader:
    """Feed it a readable file-like (socket.makefile('rb')); iterate
    messages. Yields (opcode, bytes) for TEXT/BINARY (continuations
    already assembled); handles PING internally via the `pong` callback;
    returns on CLOSE or EOF."""

    def __init__(self, rfile, pong=None, max_message: int = 4 * 1024 * 1024):
        self._r = rfile
        self._pong = pong
        self._max = max_message

    def _exact(self, n: int) -> bytes | None:
        buf = b""
        while len(buf) < n:
            chunk = self._r.read(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def _frame(self):
        head = self._exact(2)
        if head is None:
            return None
        fin = bool(head[0] & 0x80)
        opcode = head[0] & 0x0F
        masked = bool(head[1] & 0x80)
        n = head[1] & 0x7F
        if n == 126:
            ext = self._exact(2)
            if ext is None:
                return None
            n = struct.unpack(">H", ext)[0]
        elif n == 127:
            ext = self._exact(8)
            if ext is None:
                return None
            n = struct.unpack(">Q", ext)[0]
        if n > self._max:
            return None
        key = b""
        if masked:
            key = self._exact(4)
            if key is None:
                return None
        payload = self._exact(n) if n else b""
        if payload is None:
            return None
        if masked and key:
            payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload

    def messages(self):
        assembling: bytearray | None = None
        assembling_op = TEXT
        while True:
            f = self._frame()
            if f is None:
                return
            fin, opcode, payload = f
            if opcode == CLOSE:
                return
            if opcode == PING:
                if self._pong is not None:
                    try:
                        self._pong(payload)
                    except Exception:
                        return
                continue
            if opcode == PONG:
                continue
            if opcode in (TEXT, BINARY):
                if fin:
                    yield opcode, payload
                else:
                    assembling = bytearray(payload)
                    assembling_op = opcode
            elif opcode == CONTINUATION and assembling is not None:
                assembling += payload
                if len(assembling) > self._max:
                    return
                if fin:
                    yield assembling_op, bytes(assembling)
                    assembling = None
