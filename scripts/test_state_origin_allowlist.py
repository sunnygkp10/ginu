#!/usr/bin/env python3
"""The Origin/Host allowlist on the state server (design.md §8, T1) —
over a real socket, the way the design's own test line asks for.

Before this landed, `/ws`, `/audio`, `/attach` and `/lease-check` upgraded
or answered ANY Origin and ANY Host (`server.py:803-846`, `720-759` at
`cb18a723`): any web page open in the browser could open the socket and
drive vori. This file pins the fix down route by route, plus the
`frame-ancestors` CSP on static responses and the dev-origin flag.

Every check below is a real HTTP/WS request to a real `StateServer` on an
ephemeral port — never a call into `_origin_host_allowed` directly — so a
mistake in header parsing or route wiring shows up the same way a live
extension or a live attacker would hit it.

Run:  python scripts/test_state_origin_allowlist.py
"""
from __future__ import annotations

import base64
import os
import socket
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import ORIGIN_GATED_ROUTES, StateServer  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def _ws_handshake(port: int, path: str = "/ws", *, origin: str | None = None,
                   host: str | None = None) -> int:
    """A raw upgrade request with exactly the headers given — Origin/Host
    omitted from the call means omitted from the wire, never defaulted —
    and the status code the server answered with. Leaves the socket open
    on a 101 (drained by the caller or just dropped; nothing here reads
    frames), closed on anything else."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    host_line = host if host is not None else f"127.0.0.1:{port}"
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host_line}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    rfile = sock.makefile("rb")
    status_line = rfile.readline()
    code = int(status_line.split(b" ")[1])
    while rfile.readline() not in (b"\r\n", b""):
        pass
    sock.close()
    return code


def _raw_request(port: int, method: str, path: str, *, origin: str | None = None,
                  host: str | None = None) -> tuple[int, dict[str, str]]:
    """A plain (non-upgrade) HTTP request with exactly the headers given.
    Returns the status code and the response headers, lower-cased keys."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    host_line = host if host is not None else f"127.0.0.1:{port}"
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host_line}",
             "Connection: close", "Content-Length: 0"]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    rfile = sock.makefile("rb")
    status_line = rfile.readline()
    code = int(status_line.split(b" ")[1])
    headers: dict[str, str] = {}
    while True:
        line = rfile.readline()
        if line in (b"\r\n", b""):
            break
        name, _, value = line.decode().partition(":")
        headers[name.strip().lower()] = value.strip()
    sock.close()
    return code, headers


def main() -> int:
    print("\n\033[1mthe Origin/Host allowlist (design.md §8, T1)\033[0m\n")

    check(ORIGIN_GATED_ROUTES == frozenset({"/ws", "/audio", "/attach", "/lease-check",
                                       "/subagent-check", "/local-audio",
                                       "/ide-detach"}),
          "the gated-route set names exactly today's seven doors "
          "(mutation: drop or rename an entry)")

    rt = runtime.Runtime()
    relay = Relay(rt)
    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        port = srv.port
        was_dev = CFG.STATE_ALLOW_DEV_ORIGIN
        CFG.STATE_ALLOW_DEV_ORIGIN = False
        try:
            # -- /ws: the six scenarios the design's test line names -------

            code = _ws_handshake(port, "/ws", origin="https://evil.example")
            check(code == 403,
                  "/ws: an evil Origin is refused with 403 "
                  "(mutation: drop the Origin check in _origin_host_allowed "
                  "or the ORIGIN_GATED_ROUTES membership test for /ws)")

            code = _ws_handshake(port, "/ws", origin=None)
            check(code == 101,
                  "/ws: no Origin header (a non-browser local process — the "
                  "extension host, vm, tests) upgrades "
                  "(mutation: treat a missing Origin as denied instead of "
                  "allowed)")

            code = _ws_handshake(port, "/ws", origin="tauri://localhost")
            check(code == 101,
                  "/ws: the desktop app's own Origin, tauri://localhost, "
                  "upgrades (mutation: drop tauri://localhost from "
                  "_allowed_origins)")

            code = _ws_handshake(port, "/ws", origin="http://tauri.localhost")
            check(code == 101,
                  "/ws: the Windows desktop app's Origin, "
                  "http://tauri.localhost (WebView2 default), upgrades "
                  "(mutation: drop http://tauri.localhost from "
                  "_allowed_origins)")

            for evil in ("http://evil.localhost",
                         "http://tauri.localhost.evil.com"):
                code = _ws_handshake(port, "/ws", origin=evil)
                check(code == 403,
                      f"/ws: look-alike Origin {evil} is still refused "
                      "(mutation: match tauri.localhost by suffix/prefix)")

            code = _ws_handshake(port, "/ws", origin=None, host="evil.example")
            check(code == 403,
                  "/ws: a Host naming anything but this loopback port is "
                  "refused with 403, even with no Origin at all "
                  "(mutation: drop the Host check, or check Origin only)")

            code = _ws_handshake(port, "/ws", origin="http://localhost:5173",
                                  host="localhost:5173")
            check(code == 403,
                  "/ws: Vite's dev origin, localhost:5173, is refused with "
                  "the flag off "
                  "(mutation: allow the dev origin unconditionally)")

            CFG.STATE_ALLOW_DEV_ORIGIN = True
            code = _ws_handshake(port, "/ws", origin="http://localhost:5173",
                                  host="localhost:5173")
            check(code == 101,
                  "/ws: the same request upgrades once "
                  "VORI_STATE_ALLOW_DEV_ORIGIN is on "
                  "(mutation: ignore CFG.STATE_ALLOW_DEV_ORIGIN in "
                  "_allowed_origins/_allowed_hosts)")
            CFG.STATE_ALLOW_DEV_ORIGIN = False

            # Host alone, no Origin at all — isolates the Host check from
            # the Origin check above (both prior cases set both headers, so
            # a broken Host check alone would hide behind a still-working
            # Origin check). A non-browser client hitting Vite's own port
            # with no Origin header takes exactly this path.
            code = _ws_handshake(port, "/ws", origin=None, host="localhost:5173")
            check(code == 403,
                  "/ws: Host localhost:5173 alone (no Origin) is refused "
                  "with the flag off "
                  "(mutation: check Origin only and never fall through to "
                  "the Host check when Origin is absent)")

            CFG.STATE_ALLOW_DEV_ORIGIN = True
            code = _ws_handshake(port, "/ws", origin=None, host="localhost:5173")
            check(code == 101,
                  "/ws: the same Host-only request upgrades once "
                  "VORI_STATE_ALLOW_DEV_ORIGIN is on "
                  "(mutation: ignore CFG.STATE_ALLOW_DEV_ORIGIN in "
                  "_allowed_hosts when Origin is absent)")
            CFG.STATE_ALLOW_DEV_ORIGIN = False

            # a legitimate same-origin request still upgrades — the
            # allowlist has to admit the app's own page, not just refuse
            # everything (mutation: an allowlist that's actually empty
            # would still pass every 403 check above)
            code = _ws_handshake(port, "/ws", origin=f"http://127.0.0.1:{port}")
            check(code == 101,
                  "/ws: the server's own origin (http://127.0.0.1:<port>) "
                  "upgrades (mutation: an allowlist that admits nothing "
                  "would still pass every refusal check above)")

            # -- the same gate on the other three doors ---------------------

            code = _ws_handshake(port, "/audio", origin="https://evil.example")
            check(code == 403,
                  "/audio: an evil Origin is refused with 403 "
                  "(mutation: gate /ws but forget /audio in "
                  "ORIGIN_GATED_ROUTES)")
            code = _ws_handshake(port, "/audio", origin=None)
            check(code == 101,
                  "/audio: no Origin header still upgrades")

            code, _ = _raw_request(port, "POST", "/attach",
                                    origin="https://evil.example")
            check(code == 403,
                  "/attach: an evil Origin is refused with 403 before the "
                  "body is ever read "
                  "(mutation: forget /attach in ORIGIN_GATED_ROUTES, or "
                  "gate do_GET only and never do_POST)")
            code, _ = _raw_request(port, "POST", "/attach", origin=None)
            check(code != 403,
                  "/attach: no Origin header reaches the handler "
                  "(400 for the empty body it then finds, never 403)")

            code, _ = _raw_request(port, "GET", "/lease-check",
                                    origin="https://evil.example")
            check(code == 403,
                  "/lease-check: an evil Origin is refused with 403 "
                  "(mutation: forget /lease-check in ORIGIN_GATED_ROUTES)")
            code, _ = _raw_request(port, "GET", "/lease-check", origin=None)
            check(code == 200,
                  "/lease-check: no Origin header reaches the handler and "
                  "answers normally")

            # -- static responses: never gated, but framed CSP ------------

            code, headers = _raw_request(port, "GET", "/",
                                          origin="https://evil.example")
            check(code == 200,
                  "static GET / is never Origin-gated — only frame-ancestors "
                  "protects it (mutation: adding '/' to ORIGIN_GATED_ROUTES "
                  "would break every browser tab, including the app's own)")
            csp = headers.get("content-security-policy")
            check(csp == "frame-ancestors 'self' tauri: vscode-webview: vscode-file:",
                  "static responses carry frame-ancestors with vscode-file: "
                  "for VS Code webview ancestor chain "
                  "(mutation: drop the Content-Security-Policy header from "
                  "_serve_static, or loosen its value)")
            check("vscode-file:" in (csp or ""),
                  "frame-ancestors header includes vscode-file: scheme "
                  "(mutation: drop vscode-file: from _FRAME_ANCESTORS_CSP)")
            check("*" not in (csp or "") and "http:" not in (csp or "")
                  and "https:" not in (csp or ""),
                  "frame-ancestors header does not widen to *, http:, or https: "
                  "(mutation: add wildcard or browser schemes to _FRAME_ANCESTORS_CSP)")
        finally:
            CFG.STATE_ALLOW_DEV_ORIGIN = was_dev
            srv.stop()
    relay.stop()
    rt.stop()
    CFG.STATE_STORE = False

    n = 20
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
