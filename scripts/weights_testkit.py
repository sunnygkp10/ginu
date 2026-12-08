"""A loopback weight server and a manifest builder, for the weight tests.

Shared by `test_weights_fetch.py` (the download mechanics),
`test_weights_prefetch.py` (the bookkeeping around them) and
`test_weights_cache.py` (adopting a warm Hugging Face cache, and the
boot-time verification). Not named `test_*`, so `run_offline_tests.py`
imports it rather than running it — same arrangement as `tmux_testkit.py`.

Nothing here touches the network. `serving()` starts an `http.server` on a
loopback port and records, per request, the `Range` header it saw, the
status it answered with, the offset it started from and how many bytes it
actually managed to push before the client (if it was killed) hung up.
Those four are what the resume tests assert on.

`ignore_range` is the switch for the one server behaviour that is
otherwise impossible to reproduce: a server that is *sent* a `Range` and
answers 200 with the whole body anyway.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import random
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

#: Written to the socket a slice at a time so a client that hangs up
#: mid-body leaves a partial `sent` count rather than an all-or-nothing one.
_SLICE = 1 << 16

_RANGE_RE = re.compile(r"^bytes=(\d+)-")

#: The https host the manifests below point at. `loopback_urls()` swaps it
#: for the real loopback port at request time — the manifest validator
#: (T3.1) requires https:// and a loopback TLS server would mean shipping a
#: certificate into the test tree for no coverage at all. Everything
#: downstream of the URL string is the real code.
FAKE_HOST = "weights.test"


def body(size: int, seed: int) -> bytes:
    """`size` deterministic bytes. Two seeds never collide by accident."""
    return random.Random(seed).randbytes(size)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class State:
    def __init__(self) -> None:
        self.bodies: dict[str, bytes] = {}
        self.requests: list[dict] = []
        self.ignore_range = False

    def for_path(self, path: str) -> list[dict]:
        return [r for r in self.requests if r["path"] == path]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):  # noqa: A003 — silence the access log
        pass

    def do_GET(self):  # noqa: N802 — BaseHTTPRequestHandler's name
        st = self.server.state
        data = st.bodies.get(self.path)
        rng = self.headers.get("Range")
        rec = {"path": self.path, "range": rng, "status": 0,
               "start": 0, "sent": 0}
        st.requests.append(rec)

        if data is None:
            rec["status"] = 404
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        start, status = 0, 200
        if rng and not st.ignore_range:
            m = _RANGE_RE.match(rng)
            if m:
                start = int(m.group(1))
                if start >= len(data):
                    rec["status"] = 416
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(data)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206

        payload = data[start:]
        rec["start"], rec["status"] = start, status
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        if status == 206:
            self.send_header(
                "Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.end_headers()

        for i in range(0, len(payload), _SLICE):
            piece = payload[i:i + _SLICE]
            try:
                self.wfile.write(piece)
            except OSError:
                # The client hung up — that is what the resume tests do on
                # purpose. `sent` keeps whatever got through.
                break
            rec["sent"] += len(piece)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # A client that hangs up mid-body is a test doing its job, not a
        # server fault. Without this, socketserver prints a traceback per
        # kill and the test output becomes unreadable.
        pass


@contextlib.contextmanager
def serving(bodies: dict[str, bytes]):
    """Serve `bodies` (path -> content) on a loopback port.

    Yields `(base_url, state)`. `state.requests` accumulates one record per
    request, in order.
    """
    server = _Server(("127.0.0.1", 0), _Handler)
    server.state = State()
    server.state.bodies = dict(bodies)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server.state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextlib.contextmanager
def loopback_urls(weights_mod, port: int, host: str = FAKE_HOST):
    """Point `weights.Request` at the loopback fixture for the duration."""
    real = weights_mod.Request
    prefix = f"https://{host}/"

    def make(url, *a, **kw):
        if url.startswith(prefix):
            url = f"http://127.0.0.1:{port}/" + url[len(prefix):]
        return real(url, *a, **kw)

    weights_mod.Request = make
    try:
        yield
    finally:
        weights_mod.Request = real


def weight_row(role: str, name: str, data: bytes, *,
               backend: str = "fx", tier: str = "base",
               url: str | None = None) -> dict:
    """One `weights[]` entry for `name`, hashed and sized from `data`.

    `url` overrides the default `https://weights.test/<name>` — the cache
    tests need a Hugging Face `resolve` URL, because the shape of the URL
    is what decides whether a cache is looked in at all.
    """
    return {
        "role": role, "backend": backend, "tier": tier,
        "url": url or f"https://{FAKE_HOST}/{name}",
        "sha256": sha(data), "size": len(data),
    }


def hf_url(repo_id: str, revision: str, name: str) -> str:
    """The `resolve` URL a manifest carries for a Hugging Face file.

    `loopback_urls(weights, port, host="huggingface.co")` rewrites it onto
    the fixture server, so a row built from this is both "a Hugging Face
    URL" to the cache lookup and downloadable to the test — which is what
    makes "zero bytes downloaded" provable rather than vacuous.
    """
    return f"https://huggingface.co/{repo_id}/resolve/{revision}/{name}"


def hf_path(repo_id: str, revision: str, name: str) -> str:
    """The server path `hf_url` becomes once loopback_urls has rewritten it."""
    return f"/{repo_id}/resolve/{revision}/{name}"


def hf_cache_entry(root: Path, repo_id: str, revision: str, name: str,
                   data: bytes, *, ref: str | None = None) -> Path:
    """Write `data` where an existing Hugging Face cache would hold it.

    `<root>/models--<owner>--<repo>/snapshots/<revision>/<name>`, and when
    `ref` is given the `refs/<ref>` file naming that revision — the shape
    a real cache has whenever the URL points at a branch rather than at a
    commit. Returns the file written.

    A real cache stores a symlink into `blobs/`; this writes the file
    directly. The distinction is invisible to everything under test —
    `os.link` and `open` both follow a symlink — and a fixture that does
    not need `blobs/` is a fixture with one less thing to get wrong.
    """
    repo_dir = Path(root) / ("models--" + repo_id.replace("/", "--"))
    dest = repo_dir / "snapshots" / revision / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    if ref:
        refs = repo_dir / "refs"
        refs.mkdir(parents=True, exist_ok=True)
        (refs / ref).write_text(revision + "\n", encoding="utf-8")
    return dest


def write_manifest(home: Path, rows: list[dict]) -> Path:
    """A valid schema-2 manifest at `<home>/runtime/manifest.json`.

    Everything outside `weights[]` is the smallest shape T3.1's validator
    accepts: target macos-arm64 (so `accelerated` is null), no audio
    binaries (so nothing is hashed off the runtime tree).
    """
    runtime = Path(home) / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": 2,
        "version": "1.0.0",
        "target": "macos-arm64",
        "hardware": {"arch": "arm64", "min_os": "14.0", "speaker_mode": False},
        "python": "3.12.0",
        "packages": [{"name": "vori", "version": "1.0.0", "sha256": sha(b"vori")}],
        "implementations": {
            "stt": ["fx"], "tts": ["fx"], "vad": ["fx"], "turn": ["fx"],
            "addressing": ["fx"], "fingerprint": ["fx"], "embedding": ["fx"],
        },
        "services": {
            "keep_awake": None, "autostart": None, "secrets": None,
            "file_lock": None, "mic_permission": None,
            "device_changes": None, "terminal": None,
        },
        "audio": {"implementations": ["fx"], "binaries": [],
                  "cancellation": "unavailable", "bypass": False},
        "weights": list(rows),
        "licenses": [{"package": "vori", "license": "MIT"}],
        "accelerated": None,
    }
    path = runtime / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path
