"""The state server's per-launch key.

An Origin header says which page a *browser* loaded; any other program can
write whatever it likes there. So every private route and every route that
changes something also needs a secret minted fresh at each launch:

- The engine writes it to `run/launch-key`, readable by its owner only. The
  desktop shell and the VS Code extension read that file.
- A browser tab cannot read files. It asks for a visit (`/key/open`): the
  engine opens the person's own browser on a link holding a code that works
  once, and the page trades the code (`/key/claim`) for the key and a pass of
  its own.
- The pass is how a tab that outlives a restart gets the next key: it answers
  a fresh nonce (`/key/nonce`, `/key/resume`). The pass itself is never sent
  again, so a program that takes the port while Ginu is stopped learns nothing
  it can use later.

A request presents the key in `X-Vori-Key`, or as `?key=` where a page cannot
set a header (a WebSocket, an `<img>`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

from ..storage import paths
from .disk import write_json_atomic, write_text_atomic

HEADER = "X-Vori-Key"
ROUTE_PREFIX = "/key/"
#: What the two lane hooks may reach with their own, narrower key.
HOOK_ROUTES = frozenset({"/lease-check", "/subagent-check"})

CODE_TTL_S = 30.0
NONCE_TTL_S = 30.0
NONCES_KEEP = 64
PASSES_KEEP = 8
OPEN_EVERY_S = 20.0
MAX_BODY = 4096


def _mac(secret: str, text: str) -> str:
    return hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()


def hook_env(server) -> dict[str, str]:
    """What a lane's hooks need to ask `server` their two questions: its
    port, and a key good for those routes only."""
    env = {"VORI_LEASE_PORT": str(server.port)}
    key = getattr(server, "launch_key", None)
    if key is not None:
        env["VORI_LEASE_KEY"] = key.hook_value
    return env


def open_in_browser(url: str) -> None:
    """The person's default browser, on a link that holds a one-time code.
    Never on a command line where that can be helped: other accounts can read
    those."""
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/osascript", "-"], timeout=20, check=False,
                       input=f"open location {json.dumps(url)}\n", text=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif os.name == "nt":
        os.startfile(url)       # noqa: S606 — a URL we built
    elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        import webbrowser
        webbrowser.open(url)


class LaunchKey:
    def __init__(self, opener=open_in_browser):
        self.value = secrets.token_urlsafe(32)
        self.hook_value = _mac(self.value, "hooks")
        self._opener = opener
        self._lock = threading.Lock()
        self._codes: dict[str, float] = {}
        self._nonces: dict[str, float] = {}
        self._last_open = -OPEN_EVERY_S

    # -- the file --------------------------------------------------------------

    def publish(self) -> None:
        write_text_atomic(str(paths.launch_key()), self.value, mode=0o600)

    def withdraw(self) -> None:
        """Only if the file is still ours: a newer engine may own it."""
        path = paths.launch_key()
        try:
            if path.read_text(encoding="utf-8") == self.value:
                path.unlink()
        except OSError:
            pass

    # -- the check -------------------------------------------------------------

    def admits(self, h) -> bool:
        """Whether this request carries the key (or, on the hooks' own two
        routes, the hooks' key)."""
        url = urlparse(h.path)
        given = h.headers.get(HEADER) or (parse_qs(url.query).get("key") or [""])[0]
        raw = given.encode("utf-8", "replace")
        if hmac.compare_digest(raw, self.value.encode()):
            return True
        return url.path in HOOK_ROUTES and hmac.compare_digest(
            raw, self.hook_value.encode())

    # -- getting a browser tab its key ------------------------------------------

    def serve(self, h, route: str) -> None:
        """`POST /key/<verb>`. The caller has already checked Origin and
        Host; a request with no Origin is not a page and gets nothing."""
        verb = {"open": self._open, "claim": self._claim, "nonce": self._nonce,
                "resume": self._resume}.get(route[len(ROUTE_PREFIX):])
        try:
            length = int(h.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if verb is None or not 0 <= length <= MAX_BODY \
                or h.headers.get("Origin") is None:
            h.close_connection = True
            h.send_error(403)
            return
        try:
            body = json.loads(h.rfile.read(length) or b"{}")
        except ValueError:
            body = None
        out = verb(h, body) if isinstance(body, dict) else None
        payload = json.dumps(out or {"ok": False}).encode()
        h.send_response(200 if out else 403)
        h.send_header("Content-Type", "application/json")
        h.send_header("Cache-Control", "no-store")
        h.send_header("Content-Length", str(len(payload)))
        h.end_headers()
        h.wfile.write(payload)

    def _open(self, h, body: dict) -> dict | None:
        path = str(body.get("path") or "/")
        if not path.startswith("/") or path.startswith("//") or "\\" in path \
                or not path.isprintable() or "#" in path or " " in path:
            path = "/"
        now = time.monotonic()
        with self._lock:
            if now - self._last_open < OPEN_EVERY_S:
                return None
            self._last_open = now
            self._codes = {c: t for c, t in self._codes.items()
                           if now - t < CODE_TTL_S}
            code = secrets.token_urlsafe(24)
            self._codes[code] = now
        # Host is on the allowlist, and is the one this tab knows us by.
        url = f"http://{h.headers.get('Host')}{path}#code={code}"
        threading.Thread(target=self._run_opener, args=(url,), daemon=True,
                         name="state-open-browser").start()
        return {"ok": True}

    def _run_opener(self, url: str) -> None:
        try:
            self._opener(url)
        except Exception:       # noqa: BLE001 — no browser here is not a fault
            pass

    def _claim(self, _h, body: dict) -> dict | None:
        """A one-time code, or the key itself (the VS Code panel is handed
        that), for the key and a new pass."""
        code, key = str(body.get("code") or ""), str(body.get("key") or "")
        with self._lock:
            issued = self._codes.pop(code, None)
        fresh = issued is not None and time.monotonic() - issued < CODE_TTL_S
        if not fresh and not hmac.compare_digest(
                key.encode("utf-8", "replace"), self.value.encode()):
            return None
        pass_id, secret = secrets.token_urlsafe(9), secrets.token_urlsafe(32)
        with self._lock:
            passes = self._read_passes()
            passes[pass_id] = {"secret": secret, "seen": time.time()}
            for old in sorted(passes, key=lambda p: passes[p]["seen"])[:-PASSES_KEEP]:
                del passes[old]
            try:
                write_json_atomic(str(paths.browser_passes()), passes, mode=0o600)
            except OSError:
                pass        # this tab will have to ask again after a restart
        return {"ok": True, "key": self.value, "id": pass_id, "secret": secret}

    def _nonce(self, _h, _body: dict) -> dict | None:
        now = time.monotonic()
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            self._nonces = {n: t for n, t in self._nonces.items()
                            if now - t < NONCE_TTL_S}
            while len(self._nonces) >= NONCES_KEEP:
                del self._nonces[next(iter(self._nonces))]
            self._nonces[nonce] = now
        return {"ok": True, "nonce": nonce}

    def _resume(self, _h, body: dict) -> dict | None:
        nonce, pass_id = str(body.get("nonce") or ""), str(body.get("id") or "")
        with self._lock:
            issued = self._nonces.pop(nonce, None)
            if issued is None or time.monotonic() - issued >= NONCE_TTL_S:
                return None
            passes = self._read_passes()
            held = passes.get(pass_id)
            if held is None or not hmac.compare_digest(
                    str(body.get("mac") or "").encode("utf-8", "replace"),
                    _mac(held["secret"], nonce).encode()):
                return None
            held["seen"] = time.time()
            try:
                write_json_atomic(str(paths.browser_passes()), passes, mode=0o600)
            except OSError:
                pass
        return {"ok": True, "key": self.value}

    @staticmethod
    def _read_passes() -> dict[str, dict]:
        try:
            raw = json.loads(paths.browser_passes().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if isinstance(v, dict)
                and isinstance(v.get("secret"), str)
                and isinstance(v.get("seen"), (int, float))}
