"""The state server: localhost WebSocket + the static SPA, behind one flag.

`CFG.STATE_SERVER` (default off) — flag-off, no socket opens and nothing
here is constructed. Flag-on:

- `GET /` and static paths serve `vori/web/` (path-confined).
- `GET /ws` upgrades to a WebSocket speaking the client sync protocol:
  the client opens with `{"type":"have","versions":{...}}` (empty first
  time); the server answers `{"type":"hello","root":{...},"state":{...}}`
  carrying only slices newer than claimed, then attaches the connection to
  the relay for patches and stream frames. Reconnect is the same dance —
  no special case (spec §2.8).
- Inbound `{"type":"act","act":...}` frames dispatch through a registry
  the session fills in (approve/deny, mutes, sends…); every act gets an
  `{"type":"ack"}` with ok/why. Unknown acts fail honestly.
- `GET /audio` upgrades to a second, unrelated WebSocket (browser-audio
  design.md §1.1): raw PCM frames with an 8-byte header, plus small
  text/JSON control messages, on their own connection so a large `/ws`
  hello can never queue behind — or in front of — an audio frame. This
  route never touches the relay, the act/query registry, or
  `handle_message`; see `register_audio_client`.

Everything runs on its own threads (one accept loop, one reader and one
writer per connection); a failure anywhere sheds to nothing — the voice
loop never feels the browser (the same law as the remote layer).
"""

from __future__ import annotations

import json
import os
import queue
import socket
import struct
import subprocess
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from .. import __version__
from ..config import CFG
from ..remote import priority
from ..storage import paths
from .. import winproc
from .disk import write_json_atomic
from . import log as state_log
from . import launch_key as launch_key_mod
from . import parts as partsmod
from . import ws

# The new SPA (vori-web) is the default client once it has been built;
# the old vori/web stays the fallback until its deletion commit.
_PKG_DIR = os.path.dirname(os.path.dirname(__file__))
_DIST = os.path.abspath(os.path.join(_PKG_DIR, "..", "vori-web", "dist"))
_FALLBACK = os.path.join(_PKG_DIR, "web")


def _live_web_root(cache: dict) -> str:
    """dist/ if it exists, else the vori/web fallback — resolved fresh
    against the filesystem instead of decided once at import. That used
    to be a module-level constant fixed the first time this module was
    ever imported: a bundle built into dist/ *after* that point (dist/
    didn't exist yet when the process booted) stayed invisible for the
    rest of that session, because nothing re-ran the check short of
    killing the process so the next import redid it. `cache` is stat'd
    on dist/'s own mtime so a steady session isn't hitting the
    filesystem on every static request — a real `pnpm build` always
    moves that mtime (hashed asset filenames change), so a rebuild is
    still picked up without a restart."""
    try:
        mtime = os.stat(_DIST).st_mtime
    except OSError:
        mtime = None
    if cache.get("mtime", "unset") != mtime:
        cache["mtime"] = mtime
        cache["root"] = _DIST if mtime is not None else _FALLBACK
    return cache["root"]


# How many act acks are kept for idempotent replay: a client that resends
# a queued act after reconnect with the same rid gets the original ack
# back instead of a second execution.
ACK_REPLAY_KEEP = 256

# `register_act`/`attach_registry` calls come in bursts — `_state_register_acts`
# alone fires ~50 of them on every session boot — so a `caps` broadcast per
# call would flood an already-connected page. This window collapses a burst
# into one frame the same way relay.py's COALESCE_S collapses a milestone
# storm into one flush.
CAPS_COALESCE_S = 0.1


def _ack_replay_frame(frame: dict) -> dict:
    """What gets cached for a `rid`, not necessarily what got sent.

    `archived_list`/`history_list` handed back a 1.88 MB `ack` on the 24th
    (remote-state-transport design §1.3b) — and the replay cache handed
    the SAME megabyte back again on every reconnect that resent the same
    `rid`, which is what turned one oversized reply into several. An ack
    over `CFG.CTL_MAX` is cached as a `re-run` stand-in instead of the
    frame itself: the first caller still gets the real answer, a replay
    gets told to ask again, and every caller of a large act already
    re-issues it from a mount effect (design §6.4), so `re-run` costs it
    nothing it wasn't already doing on a fresh mount."""
    try:
        size = len(json.dumps(frame))
    except (TypeError, ValueError):
        return frame
    if size <= CFG.CTL_MAX:
        return frame
    return {"type": "ack", "act": frame.get("act"), "ok": False,
            "why": "re-run", "rid": frame.get("rid")}

# Shell binary frame layout (design.md §3), both directions:
#   byte 0      version, 0x01
#   byte 1      kind: 0x01 output · 0x02 input · 0x03 repaint · 0x04 seed
#   byte 2      length of the shell id in bytes
#   bytes 3..   shell id, utf-8
#   rest        payload — raw pty bytes
# Base64-in-JSON was the alternative and costs 33% plus escaping on a path
# that has to survive 170 MB/s bursts, for no benefit.
SHELL_FRAME_VERSION = 0x01
SHELL_OUTPUT, SHELL_INPUT, SHELL_REPAINT, SHELL_SEED = 0x01, 0x02, 0x03, 0x04

# FLAG (attach brief): this is the first path by which browser
# content reaches the host filesystem. It is deliberately CONSTRAINED, not
# general: bytes land only under UPLOAD_DIR with a sanitised basename and a
# size cap, never at a caller-chosen path — the same posture as the rest of
# this loopback socket. The session wipes the directory at startup, so
# nothing accumulates across sessions.
UPLOAD_DIR = str(paths.home() / "uploads")
MAX_ATTACH_BYTES = 32 * 1024 * 1024

# The Origin/Host allowlist (design.md §8, T1): the socket has to check
# these itself, because browsers don't apply same-origin rules to
# WebSockets. Every route that can read or act — never a static GET,
# which carries `frame-ancestors` instead (`_serve_static`) — is checked
# against `StateServer._origin_host_allowed` before it runs. `/subagent-check`
# joins this set the day T29 adds it (design.md §13.3); no new mechanism,
# just a fifth name here.
ORIGIN_GATED_ROUTES = frozenset({"/ws", "/audio", "/attach", "/lease-check",
                                 "/subagent-check", "/local-audio",
                                 "/ide-detach"})

# `POST /local-audio` (VS Code design §2.3, T35): the desktop shell's **Turn
# on voice** for an engine booted with `VORI_LOCAL_AUDIO=0`. Gated like the
# acts: it opens a microphone, so a page from any other origin is refused.
LOCAL_AUDIO_ROUTE = "/local-audio"

# `GET /scratch-img/<id>`: one stored scratchpad image (vori/scratch_images.py).
# The id is the whole request — 32 hex chars looked up in vori's own store
# directory, never joined to a path — and only that store's png/jpeg/webp/gif
# are ever returned. Host/Origin gated like the reads above.
SCRATCH_IMG_PREFIX = "/scratch-img/"

# `GET /page/<id>/<version>`: one stored scratchpad page's HTML, as text
# (vori/pages/serve.py). Same posture as the image route: a fixed id shape
# looked up in vori's own store, gated like the reads above.
PAGE_PREFIX = "/page/"

# `/health` (design.md §2.5, T2) is deliberately NOT in the set above: the
# Rust supervisor's attach check and the extension's probe both hit it
# before either side has any reason to trust the other, the same posture
# `/` already has. It carries counts and booleans only — no session
# content — so leaving it ungated costs nothing `frame-ancestors` doesn't
# already cover for a browser that could frame it.
HEALTH_ROUTE = "/health"

#: The four client kinds `/health.clients` counts (design.md §2.5). A
#: `have.client.kind` naming anything else, or naming nothing at all —
#: every bundle before this field existed — counts as "browser": the
#: honest default for "a page that didn't say what it was."
CLIENT_KINDS = ("window", "browser", "vscode", "phone")

# `frame-ancestors` (design.md §8, T1): only the app's own webviews may
# frame vori. `vscode-webview:` covers the extension's iframe host
# (design.md §5's `/ide/<id>`); `tauri:` covers the desktop app. A webview's
# ancestor chain ends at `vscode-file://vscode-app`, and `frame-ancestors`
# checks every ancestor, so `vscode-file:` must be listed.
_FRAME_ANCESTORS_CSP = "frame-ancestors 'self' tauri: vscode-webview: vscode-file:"


def _git_commit() -> str:
    """Best effort — the About strip shows it when it exists."""
    try:
        r = subprocess.run(["git", "-C", _PKG_DIR, "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=2,
                           creationflags=winproc.creationflags())
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""

def _git_web_tree() -> str:
    """Short hash of the `vori-web` tree at HEAD — the stale-bundle banner
    compares this, not `_git_commit()`, so a Python-only commit elsewhere
    in the repo can't light it."""
    try:
        r = subprocess.run(["git", "-C", _PKG_DIR, "rev-parse", "--short", "HEAD:vori-web"],
                           capture_output=True, text=True, timeout=2,
                           creationflags=winproc.creationflags())
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""

_MIME = {".html": "text/html; charset=utf-8", ".css": "text/css",
         ".js": "application/javascript", ".json": "application/json",
         ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".ico": "image/x-icon",
         ".woff2": "font/woff2"}


class _Client:
    """One attached browser: a writer thread draining an outbound queue, so
    relay callbacks stay enqueue-cheap and a stalled reader can't block
    anyone else."""

    def __init__(self, conn: socket.socket):
        self.conn = conn
        self.q: queue.Queue[bytes | None] = queue.Queue(maxsize=512)
        #: Set by the `have` handler once this connection is attached
        #: (state-sync T1). None until then, and None forever when the
        #: state log is off — the send path reads it with one `is not None`.
        self.meter = None
        #: What the `have` claimed (design §6.2). 1 until a `have` arrives,
        #: which is exactly the "bundle from before this existed" case, and
        #: is also what an act/query dispatched before the handshake sees.
        self.proto = 1
        #: Whether this connection presented an allowed Origin, so may
        #: send acts. Set by `_serve_ws`; default-deny for any other path.
        self.act_trusted = False
        self.writer = threading.Thread(target=self._drain, daemon=True,
                                       name="state-ws-writer")
        self.writer.start()

    def send_frame(self, frame: dict) -> None:
        try:
            body = json.dumps(frame)
            if self.meter is not None:
                self.meter.frame(state_log.meter_key(frame), len(body),
                                 version=frame.get("version"))
            self.q.put_nowait(ws.encode_text(body))
        except queue.Full:
            pass        # a hopeless client re-syncs on reconnect

    def try_send_bytes(self, payload: bytes) -> bool:
        """Enqueue a BINARY frame. Unlike `send_frame`, a full queue is
        reported rather than swallowed (design.md §3) — a dropped shell
        chunk is a delta stream corruption with nothing to fix it, so the
        caller answers with a `capture-pane` repaint instead of assuming
        delivery."""
        try:
            self.q.put_nowait(ws.encode_frame(payload, ws.BINARY))
            return True
        except queue.Full:
            return False

    def _drain(self) -> None:
        while True:
            item = self.q.get()
            if item is None:
                return
            try:
                self.conn.sendall(item)
            except OSError:
                return

    def close(self) -> None:
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.conn.close()
        except OSError:
            pass


# `/audio` frame layout (design.md §1.2), both directions, little-endian
# throughout to match the int16 LE payload:
#   byte  0    version, 0x01
#   byte  1    kind: 0x01 mic frame (up) · 0x02 speech frame (down) ·
#              0x03 probe frame (down)
#   bytes 2-3  epoch, u16 — the playback epoch the frame belongs to (down);
#              zero on the way up
#   bytes 4-7  seq, u32 — per direction, per connection, from zero
#   bytes 8..  payload, int16 LE mono samples
# Control (hello, flush, consumed, probe/posture) rides the same socket as
# small TEXT/JSON frames — the only control messages are rare and tiny and
# a third socket would be a third thing to keep alive.
AUDIO_FRAME_VERSION = 0x01
AUDIO_KIND_MIC, AUDIO_KIND_SPEECH, AUDIO_KIND_PROBE = 0x01, 0x02, 0x03
_AUDIO_HEADER = struct.Struct("<BBHI")


def pack_audio_frame(kind: int, epoch: int, seq: int, payload: bytes) -> bytes:
    return _AUDIO_HEADER.pack(AUDIO_FRAME_VERSION, kind, epoch & 0xFFFF,
                              seq & 0xFFFFFFFF) + bytes(payload)


def unpack_audio_frame(frame: bytes) -> tuple[int, int, int, bytes] | None:
    """`None` for anything too short or the wrong version — dropped
    silently, the same posture `_dispatch_binary` takes with a malformed
    shell frame."""
    if len(frame) < _AUDIO_HEADER.size or frame[0] != AUDIO_FRAME_VERSION:
        return None
    _, kind, epoch, seq = _AUDIO_HEADER.unpack_from(frame)
    return kind, epoch, seq, frame[_AUDIO_HEADER.size:]


class _AudioClient:
    """One `/audio` connection: a writer thread draining an outbound queue,
    modelled on `_Client`, but never attached to the relay, never handed a
    `hello`, and never routed through `handle_message` (design.md §1.1) —
    a pipe with a header, nothing more.

    `on_binary(kind, epoch, seq, payload)` and `on_text(msg)` are set by
    whoever calls `register_audio_client`; unset, inbound frames are parsed
    and dropped, the same posture an unregistered shell binary frame gets.
    """

    def __init__(self, conn: socket.socket):
        self.conn = conn
        self.q: queue.Queue[bytes | None] = queue.Queue(maxsize=512)
        self.on_binary: Callable[[int, int, int, bytes], None] = lambda *a: None
        self.on_text: Callable[[dict], None] = lambda m: None
        self.writer = threading.Thread(target=self._drain, daemon=True,
                                       name="state-audio-writer")
        self.writer.start()

    def send_audio(self, kind: int, epoch: int, seq: int, payload: bytes) -> None:
        try:
            self.q.put_nowait(ws.encode_frame(
                pack_audio_frame(kind, epoch, seq, payload), ws.BINARY))
        except queue.Full:
            pass        # the drop is the caller's to count (BrowserSink, step 3)

    def send_text(self, msg: dict) -> None:
        try:
            self.q.put_nowait(ws.encode_text(json.dumps(msg)))
        except queue.Full:
            pass

    def flush(self, epoch: int) -> None:
        """The down-direction half of design.md §1.3: drop whatever this
        connection has queued but not yet sent, then tell the page the
        epoch that follows. Nothing queued ahead of the control message
        survives to be sent after it — the one frame the writer thread may
        already have pulled off the queue before this ran is already past
        this door (the single-frame race §1.3 accepts as the loopback
        floor); nothing behind it does."""
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        self.send_text({"kind": "flush", "epoch": epoch})

    def _drain(self) -> None:
        while True:
            item = self.q.get()
            if item is None:
                return
            try:
                self.conn.sendall(item)
            except OSError:
                return

    def close(self) -> None:
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.conn.close()
        except OSError:
            pass


#: The two inbound types whose handling can block for seconds: `act` runs a
#: command (30 s budget) and `query` a query (10 s). `have` and `ping` only
#: read in-memory state and must stay inline — `have` is what attaches the
#: relay handle, and moving `ping` off the loop would only add latency to
#: the phone's own liveness check.
_MAY_BLOCK = frozenset({"act", "query"})


#: Acts that must never queue behind a slow query or command: a stop-the-voice
#: press has to land now, whatever the page asked a moment earlier. They run on
#: their own lane (`_lane`), ahead of anything waiting on the blocking one.
_URGENT_ACTS = frozenset({"pause", "mic_mute", "speaker_mute"})

INLINE, URGENT, SLOW = "inline", "urgent", "slow"


def _lane(opcode: int, payload: bytes) -> str:
    """Peek at an inbound frame without committing to it: `SLOW` (an act or
    query that can block for seconds), `URGENT` (an act in `_URGENT_ACTS`) or
    `INLINE`. Binary is never blocking (shell bytes go straight to the relay),
    and anything undecodable is left inline for `handle_message` to drop the
    way it always has."""
    if opcode != ws.TEXT:
        return INLINE
    try:
        msg = json.loads(payload.decode())
    except Exception:
        return INLINE
    if not isinstance(msg, dict) or msg.get("type") not in _MAY_BLOCK:
        return INLINE
    name = msg.get("act") if msg.get("type") == "act" else None
    if name is None and msg.get("type") == "act":
        name = msg.get("name")
    return URGENT if name in _URGENT_ACTS else SLOW


def _may_block(opcode: int, payload: bytes) -> bool:
    return _lane(opcode, payload) != INLINE


def _num(value: object) -> int | float | None:
    """A `getStats()` field, or `None` — never a string, never raised on
    whatever shape the phone's report actually had."""
    if isinstance(value, bool):
        return None
    return value if isinstance(value, (int, float)) else None


def _bool(value: object) -> bool | None:
    """Same contract as `_num`, for the audiotel sample's element/track
    flags — a JS `null` (element doesn't exist yet) must stay `None`, not
    become `False`."""
    return value if isinstance(value, bool) else None


class _RemotePeerClient:
    """One paired phone, as the state server sees it (remote-web-ui R1):
    the two methods `handle_message` and the relay call on a `_Client`,
    against a `MacPeer` instead of a socket. No writer thread and no
    queue — those exist to keep a blocking `sendall` off the relay's
    calling thread, and aiortc's channel send is non-blocking against
    SCTP's own buffer. What it does need is the LOOP: the relay and the
    act handlers call `send_frame` from their own threads, and an
    `RTCDataChannel` may only be driven from the thread its loop runs
    on, so every send is marshalled there with `call_soon_threadsafe`."""

    #: Tells `handle_message` this connection came over the peer connection
    #: rather than the localhost socket. Only the client post-mortem needs
    #: to know; everything else is deliberately transport-blind.
    is_remote = True

    #: The carrier may be interest-scoped (design §1.6, §5): this one is the
    #: budgeted WebRTC peer path. Decided per carrier rather than by "has a
    #: PeerSender", so a future SSH carrier stays unscoped by default.
    scopable = True

    def __init__(self, peer, loop) -> None:
        self.peer = peer
        self._loop = loop
        #: See `_Client.meter` — same contract, same owner.
        self.meter = None
        #: See `_Client.proto` — same contract, same owner.
        self.proto = 1
        #: The two classes and the window (state-sync T7). Built here
        #: rather than at `have` time because acks and results reach
        #: `send_frame` before any handshake does, and they are exactly
        #: the frames that must not wait behind bulk.
        from ..remote.sender import PeerSender     # noqa: PLC0415

        # `send_ctl` exists on every `MacPeer` and answers False until the
        # phone opens `vori-ctl`, so there is nothing to wire up when it
        # does and nothing to unwire when it goes: the sender's fallback
        # to bulk IS the old-bundle path.
        self.sender = PeerSender(
            send_bulk=peer.send,
            send_ctl=getattr(peer, "send_ctl", None),
            schedule=lambda delay, fn: loop.call_later(delay, fn),
            buffered=lambda: getattr(
                getattr(peer, "_channel", None), "bufferedAmount", None),
            # state-sync T13, optional: told apart from a quiet peer by
            # `ctl_idle_s` (None on a peer/bundle with no ctl channel,
            # which correctly leaves the detector never firing for it),
            # and acted on by closing the Mac's own end — never a direct
            # `createDataChannel`, see `MacPeer.reopen_bulk_channel`.
            ctl_alive=lambda: (getattr(peer, "ctl_idle_s", None) is not None
                               and peer.ctl_idle_s < CFG.REMOTE_BULK_STUCK_CTL_ALIVE_S),
            reopen=lambda: getattr(peer, "reopen_bulk_channel", lambda: None)(),
            # design §9.3, build L10: `MacPeer.chunks`, the same read
            # `_log_peer_backlog` logs every second — optional, so a fake
            # peer with no such property leaves the detector's new clause
            # off, same posture as `ctl_alive`/`reopen` above.
            chunks=lambda: getattr(peer, "chunks", None),
            wedge=lambda: getattr(peer, "sctp_state", None),
            drop=lambda: getattr(peer, "drop_wedged", lambda: None)())
        # design §3.2/§3.4, build L8: the budget-row and RTP-loss inputs
        # live on the session (mouth, mute state) and the controller
        # (`_refresh_rtp_loss`), neither of which knows this sender
        # exists. Duck-typed onto the peer itself — the same pattern
        # `PeerSender.__init__` above already reads `peer.send_ctl`,
        # `peer.ctl_idle_s`, `peer.reopen_bulk_channel` through — so both
        # callers can reach it via the one object they already hold.
        peer.remote_sender = self.sender
        # Fix F8: the 1 Hz `live` tick the phone judges staleness by.
        self.sender.start_live_tick()

    def send_frame(self, frame: dict, tier: int | None = None) -> None:
        try:
            if self.meter is not None:
                # One extra serialization of the frame, on the caller's
                # thread rather than the loop's. It is the only way to
                # know what the phone was actually charged for, and the
                # whole point of T1 is that nothing knew.
                self.meter.frame(state_log.meter_key(frame),
                                 len(json.dumps(frame)),
                                 version=frame.get("version"))
            # Onto the loop, then into the sender — which is where the
            # decision about ORDER is made. `peer.send` used to be called
            # here directly, and a pong handed to it landed behind
            # whatever megabyte was already chunked into SCTP.
            if tier is None:
                self._loop.call_soon_threadsafe(self.sender.submit, frame)
            else:
                self._loop.call_soon_threadsafe(self.sender.submit, frame, tier)
        except RuntimeError:
            pass        # the loop is gone: the connection is over anyway

    def try_send_bytes(self, payload: bytes) -> bool:
        """Scheduled, not confirmed: SCTP has no bounded queue to report
        full, so the answer is whether the send could be handed to the
        loop at all. A channel that closed in between drops the bytes the
        way a dropped socket would, and the shell manager's repaint
        repair covers it (design.md §5)."""
        try:
            self._loop.call_soon_threadsafe(self.peer.send_bytes, bytes(payload))
            return True
        except RuntimeError:
            return False


class StateServer:
    def __init__(self, rt, relay, host: str = "127.0.0.1",
                 port: int | None = None, web_root: str | None = None,
                 complain=None, *, engine_marker: bool = False):
        self._rt = rt
        self._relay = relay
        self._complain = complain or (lambda m: None)
        self._acts: dict[str, callable] = {}
        self._client_acts: dict[str, callable] = {}
        self._binary_handler = None
        self._caps_lock = threading.Lock()
        self._caps_timer: threading.Timer | None = None
        self._ack_replay: OrderedDict[str, dict] = OrderedDict()
        self._ack_lock = threading.Lock()
        # /health's client-by-kind counts (design.md §2.5, T2): keyed by
        # the client object itself (hashable by identity, same as
        # `Relay._clients`), set from `have.client.kind` and cleared in
        # `client_gone` — so a resync (a second `have` on the same
        # connection) overwrites in place instead of double-counting, and
        # a dropped connection decrements instead of leaking forever.
        self._client_kinds: dict[object, str] = {}
        self._client_kinds_lock = threading.Lock()
        # Seams for fields no other part of this file can compute honestly
        # (design.md §2.5, T2). None until whoever owns the fact wires it
        # in — the session, once the worker pool / vault exist — and
        # `_health_body` reads a missing or raising seam as the zero/false
        # it would have been before that thing existed, never a guess.
        # `ide_stats_fn` in particular stays this way clean through to T9:
        # there is no IdeWorker yet, so {tabs, live, busy, subagents} is
        # the true count of zero, not a placeholder standing in for one.
        self.lanes_live_fn: Callable[[], int] | None = None
        self.ide_stats_fn: Callable[[], dict] | None = None
        self.dreamer_pending_fn: Callable[[], bool] | None = None
        # `POST /local-audio` (T35): the session's `start_local_audio`,
        # `() -> (ok, why)`. None until the session wires it; the route
        # then answers 501 rather than pretending audio started.
        self.start_local_audio_fn: Callable[[], tuple[bool, str]] | None = None
        # The epoch. Slice
        # versions are per-process counters that restart at 0, and the
        # other three fields here are identical across a restart of the
        # same build — so nothing in a hello told a client it was talking
        # to a NEW process. A page that outlived a session restart
        # re-handshook claiming the dead process's numbers and the server,
        # correctly by its own rule, sent nothing. This is the one bit
        # that makes "the versions you hold" a meaningful claim.
        self._boot = uuid.uuid4().hex
        # `run/engine.json` (VS Code design §2.1, T4): the engine's own
        # liveness marker, written before the socket below binds so `vm`
        # can see it the moment the process exists, not just once /health
        # answers. Reuses `self._boot` rather than minting a second id —
        # it's the same boot a client's `hello` sees. Only written when
        # engine_marker=True to avoid test StateServers interfering with
        # the real engine's marker.
        self._engine_marker = engine_marker
        if self._engine_marker:
            self._write_engine_file()
        # The real engine also asks for its launch key on every private
        # route (launch_key.py); a bare server in a test has none.
        self.launch_key = (launch_key_mod.LaunchKey() if engine_marker
                           else None)
        self._server_info = {"version": __version__,
                             "commit": _git_commit(),
                             "webTree": _git_web_tree(),
                             "machine": socket.gethostname(),
                             "boot": self._boot}
        self._web_root_override = os.path.abspath(web_root) if web_root else None
        self._web_root_cache: dict = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def do_GET(self):  # noqa: N802 — stdlib naming
                route = self.path.split("?")[0]
                gated = (route in ORIGIN_GATED_ROUTES
                         or route.startswith(SCRATCH_IMG_PREFIX)
                         or route.startswith(PAGE_PREFIX))
                if gated and not outer._origin_host_allowed(self):
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                if gated and not outer._key_ok(self):
                    self.send_error(HTTPStatus.UNAUTHORIZED)
                    return
                if route.startswith(SCRATCH_IMG_PREFIX):
                    outer._serve_scratch_image(self, route)
                elif route.startswith(PAGE_PREFIX):
                    outer._serve_page(self, route)
                elif route == "/ws":
                    outer._serve_ws(self)
                elif route == "/audio":
                    outer._serve_audio(self)
                elif route == "/lease-check":
                    outer._serve_lease_check(self)
                elif route == "/subagent-check":
                    outer._serve_subagent_check(self)
                elif route == HEALTH_ROUTE:
                    outer._serve_health(self)
                else:
                    outer._serve_static(self)

            def _refuse(self, status):
                # the body was never read: what follows it on this socket
                # is not a request
                self.close_connection = True
                self.send_error(status)

            def do_POST(self):  # noqa: N802 — stdlib naming
                route = self.path.split("?")[0]
                if not outer._origin_host_allowed(self):
                    self._refuse(HTTPStatus.FORBIDDEN)
                    return
                if (outer.launch_key is not None
                        and route.startswith(launch_key_mod.ROUTE_PREFIX)):
                    outer.launch_key.serve(self, route)
                    return
                if not outer._key_ok(self):
                    self._refuse(HTTPStatus.UNAUTHORIZED)
                    return
                if route == "/attach":
                    outer._serve_attach(self)
                elif route == LOCAL_AUDIO_ROUTE:
                    outer._serve_local_audio(self)
                elif route == "/ide-detach":
                    outer._serve_ide_detach(self)
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)

        # port=0 means "any free port" (tests) — `or` would swallow it
        self._httpd = ThreadingHTTPServer(
            (host, CFG.STATE_PORT if port is None else port), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        if self.launch_key is not None:
            # After the bind: an engine that could not have the port must
            # not overwrite the key of the one that does.
            try:
                self.launch_key.publish()
            except OSError as e:
                self._complain(f"[state] could not write run/launch-key: {e}")
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        name="state-server", daemon=True)
        self._thread.start()

    def _write_engine_file(self) -> None:
        """Degrade, never crash (design.md's own law): a run directory
        that doesn't exist yet, isn't writable, or lives on a read-only
        filesystem must not stop the engine from booting. One line to the
        complain sink and boot continues with no marker file — `vm` falls
        back to its old reaping behaviour, which is no worse than before
        T4 existed."""
        try:
            write_json_atomic(str(paths.engine_json()),
                              {"pid": os.getpid(), "boot": self._boot,
                               "state": "starting"})
        except OSError as e:
            self._complain(f"[state] could not write run/engine.json: {e}")

    def _remove_engine_file(self) -> None:
        """Only if the file still names *this* process. A stop() that
        runs late — after a crash and restart already wrote a fresh
        engine.json with a new pid — must not delete the new engine's
        marker out from under it."""
        path = paths.engine_json()
        try:
            with open(path, encoding="utf-8") as f:
                recorded = json.load(f)
        except (OSError, ValueError):
            return
        if recorded.get("pid") != os.getpid():
            return
        try:
            os.remove(path)
        except OSError:
            pass

    @property
    def web_root(self) -> str:
        """A test/tool-supplied path wins outright and never auto-detects.
        Otherwise resolved live per access — see `_live_web_root`."""
        return self._web_root_override or _live_web_root(self._web_root_cache)

    # -- the Origin/Host allowlist (design.md §8, T1) --------------------------

    def _allowed_origins(self) -> frozenset[str]:
        """The app's own webviews and same-machine HTTP, always; Vite's dev
        origin (`vori-web/vite.config.ts`, port 5173) only under
        `CFG.STATE_ALLOW_DEV_ORIGIN`. A request with no Origin header at all
        — the extension host's probe, `vm`, anything that isn't a browser —
        still connects here but is READ-ONLY: `_serve_ws` leaves
        `act_trusted` False and `handle_message` refuses its acts and shell
        keystrokes."""
        origins = {
            f"http://127.0.0.1:{self.port}",
            f"http://localhost:{self.port}",
            "tauri://localhost",
            "https://tauri.localhost",
            # WebView2 on Windows serves the page from http://tauri.localhost
            # (Tauri 2 default, `useHttpsScheme` false); the app doesn't set it.
            "http://tauri.localhost",
        }
        if CFG.STATE_ALLOW_DEV_ORIGIN:
            origins.add("http://localhost:5173")
            origins.add("http://127.0.0.1:5173")
        return frozenset(origins)

    def _allowed_hosts(self) -> frozenset[str]:
        """Stops DNS rebinding: a Host naming anything but this loopback
        port is refused even if Origin were somehow spoofed past the check
        above. Vite's proxy (`vite.config.ts`) doesn't set `changeOrigin`,
        so a dev-mode upgrade still carries the browser's own
        `localhost:5173`/`127.0.0.1:5173` as Host, not the target's — that
        alias only opens under the same dev flag as the Origin above."""
        hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if CFG.STATE_ALLOW_DEV_ORIGIN:
            hosts.add("127.0.0.1:5173")
            hosts.add("localhost:5173")
        return frozenset(hosts)

    def _origin_host_allowed(self, h) -> bool:
        """`True` unless the request names an Origin outside the allowlist
        or a Host that isn't this loopback port. Guards every route in
        `ORIGIN_GATED_ROUTES`."""
        origin = h.headers.get("Origin")
        if origin is not None and origin not in self._allowed_origins():
            return False
        host = (h.headers.get("Host") or "").strip()
        if host not in self._allowed_hosts():
            return False
        return True

    def _key_ok(self, h) -> bool:
        return self.launch_key is None or self.launch_key.admits(h)

    # -- acts -----------------------------------------------------------------

    def register_act(self, name: str, handler) -> None:
        """handler(params: dict) -> (ok: bool, why: str). Runs on the
        connection's reader thread — must be quick or hand off.

        Also broadcasts the updated `caps` frame (coalesced — see
        `_broadcast_caps_coalesced`) to every already-connected client.
        Acts registered through this plain door — `feedback_excerpt`,
        `feedback_submit`, every act in `_state_register_acts` — used to
        reach `attach_registry`'s caps broadcast only if a registry
        command happened to be wired in afterwards; a page connected
        before this act existed and no later registry attach never
        learned it was there."""
        self._acts[name] = handler
        self._broadcast_caps_coalesced()

    def register_client_act(self, name: str, handler) -> None:
        """A second act door, checked before `_acts` in `_dispatch_act`:
        `handler(client: _Client, params: dict) -> (ok, why[, data])`.
        For acts that bind to one specific connection's byte stream —
        `shell.attach` / `detach` / `resize` need the `_Client` itself to
        wire `try_send_bytes` to the right pty (design.md §3)."""
        self._client_acts[name] = handler
        self._broadcast_caps_coalesced()

    def register_client_gone(self, handler) -> None:
        """`handler(client)` — called once when a browser's socket ends, by
        the connection's own thread on its way out.

        Only the shell path needs this and it needs it badly: a `_Client`
        that has gone still accepts `try_send_bytes` into a queue nobody
        drains, so without a hangup signal a dropped socket leaves a pty,
        a reader thread and a tmux client alive with nowhere to send.
        design.md §5 is explicit that the socket dropping detaches every
        attached shell; this is the edge that says so."""
        self._client_gone = handler

    _client_gone = None

    def register_audio_client(self, handler) -> None:
        """`handler(client: _AudioClient)` — called once, on the `/audio`
        connection's own thread, right after the socket upgrades and
        before any frame is read. Set `client.on_binary`/`client.on_text`
        there to receive frames, and call `client.send_audio`/
        `client.send_text`/`client.flush` to push them. This connection
        never touches the relay, the act/query registry, or
        `handle_message` (design.md §1.1) — a second, unrelated pipe on
        the same server, not a second `/ws`."""
        self._audio_handler = handler

    _audio_handler = None

    def register_binary_handler(self, handler) -> None:
        """The one consumer of inbound BINARY frames:
        `handler(client: _Client, kind: int, shell_id: str, payload: bytes)`.
        Frames arriving before anything registers are dropped — there is
        nothing to route them to yet."""
        self._binary_handler = handler

    # -- queries/commands (memory spec §9) ------------------------------------

    def attach_registry(self, registry) -> None:
        """Wire a `vori.state.registry.Registry`: its queries dispatch on
        the new `query` message type; its commands are ALSO exposed as
        acts so they inherit the ack-replay idempotency door unchanged.

        Also broadcasts the current `acts`/`queries` lists to every
        already-connected client (windows sign-in diagnosis, "Fix
        direction"). A client's `hello` is a one-time snapshot; wiring
        that lands after it — `account`, `shell`, the avatar block, all
        of which attach a second time after adding commands — used to be
        invisible until that client reconnected. Coalesced the same way
        `register_act` is — see `_broadcast_caps_coalesced`."""
        self._registry = registry
        for name in registry.commands:
            self._acts[name] = self._command_adapter(name)
        self._broadcast_caps_coalesced()

    _registry = None

    def _broadcast_caps_coalesced(self) -> None:
        """Debounce a `caps` broadcast (CAPS_COALESCE_S) so a burst of
        `register_act`/`attach_registry` calls — a whole session boot is
        dozens of them — collapses into one frame instead of one per
        call. Skipped outright when nobody is connected yet: whatever is
        in `_acts`/`_registry` by the time a first `hello` arrives is
        already the truth, no broadcast needed."""
        if self._relay.client_count() == 0:
            return
        with self._caps_lock:
            if self._caps_timer is not None:
                return
            self._caps_timer = threading.Timer(CAPS_COALESCE_S, self._flush_caps)
            self._caps_timer.daemon = True
            self._caps_timer.start()

    def _flush_caps(self) -> None:
        with self._caps_lock:
            self._caps_timer = None
        self._relay.broadcast({
            "type": "caps",
            "acts": sorted({*self._acts, *self._client_acts}),
            "queries": sorted(self._registry.queries) if self._registry else [],
        })

    def _command_adapter(self, name: str):
        from .. import commands
        from .registry import HandlerError

        def run(params: dict):
            # The armed-button door (memory design §2.2): the browser
            # confirms in the browser with an arm-then-fire click, and
            # `confirm` is how that reaches here. Popped before the params
            # reach the command's pydantic model — an extra key has no
            # business there. A user clicking their own button is not the
            # assistant asking, so this is enforcement of the arm, not a
            # second permission gate.
            params = dict(params)
            confirmed = bool(params.pop("confirm", False))
            if commands.act_is_consequential(name) and not confirmed:
                # Shared by every entry in CONSEQUENTIAL_ACTS, not just
                # memory's — Shell's `shell.close` rides this same door.
                return False, f"needs_confirmation: {name} needs a confirm first"
            try:
                data = self._registry.run_command(name, params)
                return True, "", data
            except HandlerError as e:
                return False, f"{e.code}: {e.message}"
        return run

    def _send_reply(self, client: _Client, frame: dict,
                    tier: int | None = None) -> None:
        """An `ack` or `result`, out. Split into parts (design §6.2, build
        L3) only for a client whose `have` claimed `proto >= 3` — an older
        bundle does not know how to stage `part`/`parts` on anything but a
        patch, so it keeps getting the whole frame, exactly as today
        (still windowed once it is over `CFG.CTL_MAX`, by `PeerSender`'s
        own size check — the SCTP wall this build removes is the one for
        clients that asked for the fix).

        `split_reply` is a no-op for anything already small enough, so
        this is safe to call unconditionally for every proto-3+ client
        rather than checking size here too.
        """
        # `tier` (T10) is only ever passed for a scoped client's
        # `agent.tail`, and only to a client that takes it.
        extra = {} if tier is None else {"tier": tier}
        if getattr(client, "proto", 1) < 3:
            client.send_frame(frame, **extra)
            return
        for part in partsmod.split_reply(frame):
            client.send_frame(part, **extra)

    def _dispatch_query(self, client: _Client, msg: dict) -> None:
        from .registry import HandlerError
        qid = msg.get("id")
        name = str(msg.get("name", ""))
        params = dict(msg.get("params") or {})
        if self._registry is None:
            err = {"code": "unavailable", "message": "no query registry"}
            self._send_reply(client, {"type": "result", "id": qid, "ok": False,
                                      "error": err})
            return
        try:
            data = self._registry.run_query(name, params)
            tier = None
            if name == "agent.tail" and self._scoped(client):
                # The reply takes the want's prio for that label: focus is
                # tier 2, a prefetched neighbour tier 3 (design §2.4).
                prio = client.sender.tail_prio(str(params.get("label", "")))
                tier = priority.tail_tier(prio) if prio is not None else None
            self._send_reply(client, {"type": "result", "id": qid, "ok": True,
                                      "data": data}, tier)
        except HandlerError as e:
            self._send_reply(client, {"type": "result", "id": qid, "ok": False,
                                      "error": {"code": e.code, "message": e.message}})

    # -- /health (design.md §2.5, T2) ------------------------------------------

    def _safe_call(self, fn, default):
        """`fn()`, or `default` if there's no `fn` yet or it raised — the
        same "degrade, never crash" contract every field in `_health_body`
        gets. A probe hitting `/health` must never learn that a lane
        record was mid-mutation from a 500 instead of a number."""
        if fn is None:
            return default
        try:
            return fn()
        except Exception:  # noqa: BLE001 — a health probe never raises
            return default

    def _ide_stats(self) -> dict:
        """`{tabs, live, busy, subagents}` (design.md §2.5). All zero until
        `ide_stats_fn` is wired (T9's `IdeWorker` is the first thing that
        can answer this truthfully) — and a wired function that returns
        the wrong shape, or raises, is read the same honest zero rather
        than trusted partially."""
        default = {"tabs": 0, "live": 0, "busy": 0, "subagents": 0}
        stats = self._safe_call(self.ide_stats_fn, None)
        if not isinstance(stats, dict):
            return default
        try:
            return {k: int(stats.get(k, 0)) for k in default}
        except (TypeError, ValueError):
            return default

    def client_count(self, kind: str) -> int:
        """Clients of one kind connected now (`have`'s `client.kind`)."""
        with self._client_kinds_lock:
            return sum(1 for k in self._client_kinds.values() if k == kind)

    def _health_body(self) -> dict:
        with self._client_kinds_lock:
            kinds = list(self._client_kinds.values())
        clients = {k: 0 for k in CLIENT_KINDS}
        for k in kinds:
            clients[k] = clients.get(k, 0) + 1
        return {
            "app": "vori",
            "version": self._server_info["version"],
            "boot": self._boot,
            "pid": os.getpid(),
            "headless": bool(CFG.HEADLESS),
            "local_audio": bool(CFG.LOCAL_AUDIO),
            "clients": clients,
            "lanes_live": self._safe_call(self.lanes_live_fn, 0),
            "ide": self._ide_stats(),
            "dreamer_pending": bool(self._safe_call(self.dreamer_pending_fn, False)),
        }

    def _serve_health(self, h) -> None:
        """Ungated (see `HEALTH_ROUTE`'s note) and deliberately thin: every
        field is a count or a boolean, nothing that names a file, a
        conversation, or a person — the one door that has to answer before
        either side of the connection has any reason to trust the other."""
        body = json.dumps(self._health_body()).encode()
        h.send_response(HTTPStatus.OK)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    def _serve_local_audio(self, h) -> None:
        """Start local audio in-process (T35) and answer `{ok, why}`.
        Synchronous — the caller waits out the rebuild (bounded by the
        session's own deadlines) so the button can say what happened. A
        seam that raises reads as a refusal, never a 500 with no reason."""
        try:
            length = int(h.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 0:
            h.rfile.read(min(length, 4096))     # no body expected; drain it
        fn = self.start_local_audio_fn
        if fn is None:
            status = HTTPStatus.NOT_IMPLEMENTED
            ok, why = False, "this engine cannot start audio in-process"
        else:
            status = HTTPStatus.OK
            try:
                ok, why = fn()
            except Exception as e:      # noqa: BLE001 — degrade, never crash
                ok, why = False, f"{type(e).__name__}: {e}"
        body = json.dumps({"ok": bool(ok), "why": str(why)}).encode()
        h.send_response(status)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    # -- the lease endpoint (state/42) ----------------------------------------

    lease_table = None      # set by the session when reviews exist
    # The VS Code tabs' own table (vscode design §4.3, T15): a second
    # `LeaseTable`, asked after the review table — a reviewed file stays
    # reviewed whoever is asking.
    ide_leases = None
    # `(command, cwd) -> (allow, reason)`: the main brain's `git merge` into
    # a checkout a VS Code chat is working in. Set by the session.
    merge_check = None

    def _serve_lease_check(self, h) -> None:
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(h.path).query)
        path = (q.get("path") or [""])[0]
        lease = (q.get("lease") or [""])[0]
        cmd = (q.get("cmd") or [""])[0]
        allow, reason = True, ""
        if path:
            for table in (self.lease_table, self.ide_leases):
                if table is not None and allow:
                    allow, reason = table.check(path, lease)
        elif cmd and self.merge_check is not None:
            try:
                allow, reason = self.merge_check(cmd, (q.get("cwd") or [""])[0])
            except Exception:
                allow, reason = True, ""    # cooperative: fail open
        body = json.dumps({"allow": allow, "reason": reason}).encode()
        h.send_response(HTTPStatus.OK)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    # `(window id) -> None`: a VS Code window is closing (set by the session).
    ide_detach = None

    def _serve_ide_detach(self, h) -> None:
        """The extension's deactivate hook: `POST /ide-detach?win=<id>`.
        Origin/Host-gated like the acts (the extension host sends no Origin).
        It only ends the lease the caller named; a heartbeat re-opens it."""
        from urllib.parse import parse_qs, urlparse
        win = (parse_qs(urlparse(h.path).query).get("win") or [""])[0]
        if self.ide_detach is not None and win:
            try:
                self.ide_detach(win)
            except Exception:
                pass
        h.send_response(HTTPStatus.NO_CONTENT)
        h.send_header("Content-Length", "0")
        h.end_headers()

    # `(lease, background, model, call id, turn id) -> (allow, reason)`: a VS
    # Code tab's sub-agent call (vscode design §13.3). Set by the session.
    subagent_check = None

    def _serve_subagent_check(self, h) -> None:
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(h.path).query)

        def arg(k: str) -> str:
            return (q.get(k) or [""])[0]

        allow, reason = True, ""
        if self.subagent_check is not None:
            try:
                allow, reason = self.subagent_check(
                    arg("lease"), arg("background") == "1", arg("model"),
                    arg("id"), arg("turn"))
            except Exception:
                allow, reason = True, ""    # cooperative: fail open
        body = json.dumps({"allow": allow, "reason": reason}).encode()
        h.send_response(HTTPStatus.OK)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    # -- attachments (attach brief) --------------------------------

    def _serve_attach(self, h) -> None:
        """Bytes from the browser to the host, the ONLY way (decided): the
        browser may be a phone or a remote client where no shared path
        exists, so a path reference is meaningless and bytes are the one
        route that works everywhere. Constrained on purpose — see the
        UPLOAD_DIR flag above."""
        import re as _re
        import time as _time
        from urllib.parse import unquote

        try:
            length = int(h.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            h.send_error(HTTPStatus.BAD_REQUEST, "empty body")
            return
        if length > MAX_ATTACH_BYTES:
            h.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                         f"attachment over {MAX_ATTACH_BYTES // (1 << 20)}MB")
            return
        raw_name = unquote(h.headers.get("X-Vori-Filename", "") or "")
        # basename only, benign characters only — never a caller-chosen path
        name = os.path.basename(raw_name).strip()
        name = _re.sub(r"[^A-Za-z0-9._ -]", "_", name) or "attachment.bin"
        body = h.rfile.read(length)
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        path = os.path.join(UPLOAD_DIR, f"{int(_time.time() * 1000)}-{name}")
        try:
            with open(path, "wb") as f:
                f.write(body)
        except OSError as e:
            h.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, str(e))
            return
        out = json.dumps({"ok": True, "path": path, "name": name}).encode()
        h.send_response(HTTPStatus.OK)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(out)))
        h.end_headers()
        h.wfile.write(out)

    # -- static ---------------------------------------------------------------

    def _serve_scratch_image(self, h, route: str) -> None:
        """The original of one stored image, by id. Anything that is not
        exactly `<32 hex>` — a traversal, an extension, a nested path — is
        a 404 that does not say why; the store lookup does the rest."""
        from .. import scratch_images
        image_id = route[len(SCRATCH_IMG_PREFIX):]
        try:
            mime, body = scratch_images.read(image_id, "full")
        except (scratch_images.ImageRefusal, OSError):
            h.send_error(HTTPStatus.NOT_FOUND)
            return
        h.send_response(HTTPStatus.OK)
        h.send_header("Content-Type", mime)
        h.send_header("Content-Length", str(len(body)))
        # content-addressed: the bytes behind an id never change
        h.send_header("Cache-Control", "private, max-age=86400, immutable")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Content-Security-Policy",
                      "default-src 'none'; sandbox; " + _FRAME_ANCESTORS_CSP)
        h.end_headers()
        h.wfile.write(body)

    def _serve_page(self, h, route: str) -> None:
        """One stored page's fragment, as text that runs nothing when the
        URL is opened directly. The id/version shape check and the store
        lookup live in `vori/pages/serve.py`; anything else is a bare 404."""
        from ..pages import serve as page_serve
        try:
            found = page_serve.asset(route)
        except OSError:
            found = None
        if found is not None:
            self._serve_page_asset(h, *found)
            return
        try:
            body = page_serve.http_body(route)
        except OSError:
            body = None
        if body is None:
            h.send_error(HTTPStatus.NOT_FOUND)
            return
        h.send_response(HTTPStatus.OK)
        h.send_header("Content-Type", "text/plain; charset=utf-8")
        h.send_header("Content-Length", str(len(body)))
        # a stored version never changes
        h.send_header("Cache-Control", "private, max-age=86400, immutable")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Content-Security-Policy",
                      page_serve.CSP + "; " + _FRAME_ANCESTORS_CSP)
        h.end_headers()
        h.wfile.write(body)

    def _serve_page_asset(self, h, kind: str, mime: str, path) -> None:
        """A recorded page's scene document or audio (vori/pages/serve.py
        `asset`). The audio answers byte ranges, which is how a media
        element seeks; the scene document can be re-cut, so it is
        revalidated, never cached for a day like the page itself."""
        from ..pages import serve as page_serve
        try:
            size = os.path.getsize(path)
            rng = page_serve.byte_range(h.headers.get("Range"), size) if kind == "audio" else None
            if rng == "bad":
                h.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                h.send_header("Content-Range", f"bytes */{size}")
                h.send_header("Content-Length", "0")
                h.end_headers()
                return
            start, end = rng if rng else (0, size - 1)
            with open(path, "rb") as f:
                f.seek(start)
                body = f.read(end - start + 1) if size else b""
        except OSError:
            h.send_error(HTTPStatus.NOT_FOUND)
            return
        h.send_response(HTTPStatus.PARTIAL_CONTENT if rng else HTTPStatus.OK)
        h.send_header("Content-Type", mime)
        h.send_header("Content-Length", str(len(body)))
        if kind == "audio":
            h.send_header("Accept-Ranges", "bytes")
            if rng:
                h.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        # a re-record replaces both files under the same version
        h.send_header("Cache-Control", "private, no-cache")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Content-Security-Policy",
                      page_serve.CSP + "; " + _FRAME_ANCESTORS_CSP)
        h.end_headers()
        h.wfile.write(body)

    def _serve_static(self, h) -> None:
        path = h.path.split("?")[0]
        if path in ("/", ""):
            path = "/index.html"
        full = os.path.abspath(os.path.join(self.web_root, path.lstrip("/")))
        if not full.startswith(self.web_root + os.sep) \
                and full != self.web_root:
            h.send_error(HTTPStatus.FORBIDDEN)
            return
        if not os.path.isfile(full):
            # SPA fallback: the new client uses path routing, so a
            # deep-link refresh (GET /agents) must serve the app shell.
            # Anything that looks like an asset (has an extension) still
            # 404s honestly.
            if "." not in os.path.basename(path):
                index = os.path.join(self.web_root, "index.html")
                if os.path.isfile(index):
                    full = index
                else:
                    h.send_error(HTTPStatus.NOT_FOUND)
                    return
            else:
                h.send_error(HTTPStatus.NOT_FOUND)
                return
        try:
            with open(full, "rb") as f:
                body = f.read()
        except OSError:
            h.send_error(HTTPStatus.NOT_FOUND)
            return
        ext = os.path.splitext(full)[1].lower()
        h.send_response(HTTPStatus.OK)
        h.send_header("Content-Type", _MIME.get(ext, "application/octet-stream"))
        h.send_header("Content-Length", str(len(body)))
        h.send_header("Cache-Control", "no-cache")
        h.send_header("Content-Security-Policy", _FRAME_ANCESTORS_CSP)
        h.end_headers()
        h.wfile.write(body)

    # -- the websocket --------------------------------------------------------

    def _serve_ws(self, h) -> None:
        key = h.headers.get("Sec-WebSocket-Key")
        if h.headers.get("Upgrade", "").lower() != "websocket" or not key:
            h.send_error(HTTPStatus.BAD_REQUEST)
            return
        h.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        h.send_header("Upgrade", "websocket")
        h.send_header("Connection", "Upgrade")
        h.send_header("Sec-WebSocket-Accept", ws.accept_key(key))
        h.end_headers()
        h.wfile.flush()
        conn = h.connection
        conn.settimeout(None)
        client = _Client(conn)
        # `_origin_host_allowed` has already refused a wrong Origin; what is
        # left is "an allowed Origin" or "none at all". Only the first is a
        # browser page we vouch for, so only it may act. A client with no
        # Origin (any local process, a worker lane) still gets state.
        client.act_trusted = h.headers.get("Origin") is not None
        reader = ws.FrameReader(
            h.rfile, pong=lambda p: client.q.put(ws.encode_frame(p, ws.PONG)))
        handle = None
        # Acts and queries run on a worker, not on this reader: a handler can
        # block for seconds (a query 10 s, a command 30 s) and the reader
        # would sit inside it while the next frame — a pause press — waited
        # unread in the socket. One worker keeps them in arrival order; the
        # urgent acts (`_URGENT_ACTS`) have a lane of their own so nothing
        # queued ahead can delay them.
        slow = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wsact")
        urgent = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wsurgent")

        def run(opcode: int, payload: bytes) -> None:
            try:
                self.handle_message(client, opcode, payload, None)
            except Exception as e:  # noqa: BLE001 — shed to nothing
                self._complain(f"[state] ws dispatch error: {e}")

        try:
            for opcode, payload in reader.messages():
                lane = _lane(opcode, payload)
                if lane == INLINE:
                    handle = self.handle_message(client, opcode, payload, handle)
                else:
                    (urgent if lane == URGENT else slow).submit(
                        run, opcode, payload)
        except Exception as e:  # noqa: BLE001 — shed to nothing
            self._complain(f"[state] ws connection error: {e}")
        finally:
            slow.shutdown(wait=False)
            urgent.shutdown(wait=False)
            self.client_gone(client, handle)
            client.close()

    def _serve_audio(self, h) -> None:
        """`GET /audio` (design.md §1.1): the same upgrade handshake as
        `/ws`, but the loop that follows never calls `handle_message` —
        there is no relay, no act/query dispatch, no hello. Just an
        `_AudioClient` and two callbacks a caller wires with
        `register_audio_client`."""
        key = h.headers.get("Sec-WebSocket-Key")
        if h.headers.get("Upgrade", "").lower() != "websocket" or not key:
            h.send_error(HTTPStatus.BAD_REQUEST)
            return
        h.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        h.send_header("Upgrade", "websocket")
        h.send_header("Connection", "Upgrade")
        h.send_header("Sec-WebSocket-Accept", ws.accept_key(key))
        h.end_headers()
        h.wfile.flush()
        conn = h.connection
        conn.settimeout(None)
        client = _AudioClient(conn)
        if self._audio_handler is not None:
            try:
                self._audio_handler(client)
            except Exception as e:  # noqa: BLE001 — shed to nothing
                self._complain(f"[state] audio client handler error: {e}")
        reader = ws.FrameReader(
            h.rfile, pong=lambda p: client.q.put(ws.encode_frame(p, ws.PONG)))
        try:
            for opcode, payload in reader.messages():
                if opcode == ws.BINARY:
                    parsed = unpack_audio_frame(payload)
                    if parsed is None:
                        continue
                    try:
                        client.on_binary(*parsed)
                    except Exception as e:  # noqa: BLE001 — shed to nothing
                        self._complain(f"[state] audio frame handler error: {e}")
                elif opcode == ws.TEXT:
                    try:
                        msg = json.loads(payload.decode())
                    except Exception:
                        continue
                    if isinstance(msg, dict):
                        try:
                            client.on_text(msg)
                        except Exception as e:  # noqa: BLE001 — shed to nothing
                            self._complain(f"[state] audio control handler error: {e}")
        except Exception as e:  # noqa: BLE001 — shed to nothing
            self._complain(f"[state] audio ws connection error: {e}")
        finally:
            client.close()

    def attach_remote_peer(self, peer):
        """Bind a state-mode `MacPeer` to this server (remote-web-ui R1):
        returns the closure to install as `peer.on_state_message`, which
        feeds every inbound frame through `handle_message` exactly as the
        WebSocket loop does, keeping this connection's relay handle in
        between. Must be called on the peer's loop thread — the controller
        does, right after building the peer — so the loop captured here is
        the one the channel lives on. The peer closing is this connection's
        teardown: `client_gone` runs through the same hook a dropped socket
        does, so a dropped phone leaves no pty behind either."""
        import asyncio
        client = _RemotePeerClient(peer, asyncio.get_running_loop())
        state = {"handle": None, "gone": False}
        # ONE worker, and one is not an accident. `handle_message` used to
        # run entirely inline here, on the loop that drives SCTP, ICE
        # consent and the audio tracks — and `Registry._run` blocks on
        # `future.result(timeout=...)` for up to 10 s (query) or 30 s
        # (command). `scripts/test_remote_loop_block.py` measures it: a 2 s
        # handler froze the loop for 2.02 s, which on the wire means the Mac
        # answers no consent checks and pumps no audio for that long while
        # its own connectionState still reads `connected`. A single worker
        # keeps acts and queries in exactly the arrival order the loop gave
        # them — so a slow query still delays the next act, as it always
        # did — and changes only the one thing that was wrong: the loop is
        # free.
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rpeer")
        urgent_pool = ThreadPoolExecutor(max_workers=1,
                                         thread_name_prefix="rpeer-urgent")

        def run_off_loop(opcode: int, payload: bytes) -> None:
            if state["gone"]:
                return
            try:
                # The return is the relay handle, and only `have` ever
                # produces one — `have` is not in `_MAY_BLOCK`, so it stays
                # inline and this can never be the call that attaches.
                self.handle_message(client, opcode, payload, state["handle"])
            except Exception as e:  # noqa: BLE001 — shed to nothing
                self._complain(f"[state] remote dispatch error: {e}")

        def on_state_message(opcode: int, payload: bytes) -> None:
            if state["gone"]:
                return
            lane = _lane(opcode, payload)
            if lane != INLINE:
                try:
                    (urgent_pool if lane == URGENT else pool).submit(
                        run_off_loop, opcode, payload)
                except RuntimeError:
                    pass            # pool already shut down: peer is gone
                return
            state["handle"] = self.handle_message(client, opcode, payload,
                                                  state["handle"])

        previous_closed = peer.on_closed

        def closed() -> None:
            if not state["gone"]:
                state["gone"] = True
                self.client_gone(client, state["handle"])
                state["handle"] = None
                # Not `wait=True`: this runs ON the loop thread, and a
                # handler still inside its 30 s budget would block the
                # teardown for the rest of it.
                pool.shutdown(wait=False)
                urgent_pool.shutdown(wait=False)
            previous_closed()

        peer.on_closed = closed
        return on_state_message

    def handle_message(self, client, opcode: int, payload: bytes, handle=None):
        """One inbound message, whatever carried it (remote-web-ui R1,
        design assumption 5): the WebSocket loop above and a remote peer
        both land here, so the act registry, the query table, the relay
        and the ack-replay cache are the literal same code on every
        transport — two copies would drift the day one was touched.

        `client` is anything shaped like `_Client` (`send_frame(dict)`,
        `try_send_bytes(bytes) -> bool`). `handle` is the relay handle this
        connection holds, or None before its `have`; the return value is the
        handle to keep — the one passed in, or the one a `have` just
        attached — so the caller's teardown can detach exactly what was
        attached."""
        if opcode == ws.BINARY:
            if not self._may_act(client):
                return handle       # shell keystrokes: acting, so refused
            self._dispatch_binary(client, payload)
            return handle
        if opcode != ws.TEXT:
            return handle
        try:
            msg = json.loads(payload.decode())
        except Exception as e:  # noqa: BLE001
            self._complain(f"[state] dropped unparseable text frame: {e.__class__.__name__}")
            return handle
        mtype = msg.get("type")
        if mtype == "have":
            # `have` is also the explicit resync (diagnosis §5): the
            # protocol had no "give me everything", and gated on
            # `handle is None` a second one fell through the elif chain
            # and got no reply at all. A client that already holds a
            # handle is detached FIRST, so the snapshot below and the
            # re-attach's catch-up pass are the only things it hears —
            # no window where the old attachment and the new hello both
            # speak. Nothing new on the wire; old clients never send it.
            resync = handle is not None
            if resync:
                self._relay.detach(handle)
            claimed = dict(msg.get("versions") or {})
            versions = dict(claimed)
            # Versions only mean anything about the process that minted
            # them. A client that names a different boot id — or names
            # none, because it predates this key — is claiming numbers
            # this process never issued, so they are worth exactly
            # nothing and it gets the whole state. Costs one full push
            # per reconnect-after-restart, which is the correct price.
            boot_match = msg.get("boot") == self._boot
            if not boot_match:
                versions = {}
            # Attach BEFORE the hello frame is queued, not after: `send_frame`
            # only enqueues onto the client's own writer thread, so a caller
            # reading the reply off the real socket can observe it before this
            # handler thread reaches the next line. Attaching first closes
            # that window — by the time any byte of the hello can leave the
            # queue, the relay attachment this hello promises already exists.
            remote = bool(getattr(client, "is_remote", False))
            # /health's client-by-kind count (design.md §2.5, T2): a phone
            # is told apart by transport (`is_remote`), never by what it
            # claims — nothing else can open a `_RemotePeerClient`. Every
            # other kind is exactly what `have.client.kind` declares, or
            # "browser" for anything that declares something else or
            # nothing at all (old bundles, `vm`, a probe with no `client`
            # key). Keyed by identity so a resync overwrites instead of
            # double-counting the same connection.
            declared = msg.get("client")
            kind = declared.get("kind") if isinstance(declared, dict) else None
            if remote:
                kind = "phone"
            elif kind not in CLIENT_KINDS:
                kind = "browser"
            with self._client_kinds_lock:
                self._client_kinds[client] = kind
            # One meter per attached connection (T1). Re-`have` on a live
            # connection replaces it, flushing the period it interrupted —
            # a resync is exactly the event whose cost this counts.
            previous_meter = getattr(client, "meter", None)
            if previous_meter is not None:
                previous_meter.flush()
            try:
                client.meter = state_log.ByteMeter(
                    ("remote" if remote else "local") + f"-{id(client) & 0xffff:04x}",
                    remote=remote)
                # F9: a phone also gets a meter at the wire — `_emit`, after
                # the sender has collapsed, dropped and split — beside the
                # offered-bytes one above. Same label, so a `bulk_total`
                # and a `wire_total` row line up by client and minute.
                wire_sender = getattr(client, "sender", None)
                if wire_sender is not None:
                    if wire_sender.wire_meter is not None:
                        wire_sender.wire_meter.flush()
                    wire_sender.wire_meter = state_log.ByteMeter(
                        client.meter.label, remote=True, prefix="wire",
                        over_limit=partsmod.PART_MAX)
            except Exception:
                pass
            # What this client can be sent (design §3.9). A bundle from
            # before the diff protocol sends no `proto` at all, and the
            # relay answers it with whole slices exactly as today.
            proto = msg.get("proto")
            proto = int(proto) if isinstance(proto, int) else 1
            # Remembered on the client (design §6.2): `_dispatch_act` and
            # `_dispatch_query` read this to decide whether an oversized
            # ack/result may be split into parts — a decision made per
            # reply, long after this `have` handler has returned.
            client.proto = proto
            # Lazy attach (design §9.2, build L6): the `have` carries what
            # the client is already showing, exactly as a `view` message
            # would, so the hello can be scoped to it from the start
            # rather than sending everything and correcting a moment
            # later. Absent or malformed, `view` stays None, and
            # `attach_for_hello` falls all the way back to today's
            # behaviour — no shape here is ever trusted to change what a
            # client that said nothing gets.
            view = msg.get("view")
            if not (isinstance(view, dict) and isinstance(view.get("surface"), str)
                    and view.get("surface")):
                view = None
            # One decision, under one lock (design §3.6): what this client
            # already holds, what is small enough to ride inside the hello,
            # what is only a few patches behind and can be repaired from
            # the ring, and what has to follow as parts. The hello itself
            # becomes a few KB where a reconnect used to cost 1.45 MB.
            sender = getattr(client, "sender", None)
            # On-demand remote (design §4, §5): a scoped client attaches
            # with an interest — its `have.want`, or one that arrived
            # before the attach — and every other client with None, which
            # is today's behaviour byte for byte.
            want = None
            interest = tails = None
            client.want_seq = -1
            if self._scoped(client):
                want = self._newer_want(self._parse_want(msg.get("want")),
                                        getattr(client, "pending_want", None))
                client.pending_want = None
                if want is not None:
                    client.want_seq = want["seq"]
                interest, kept = self._want_sets(want)
                tails = frozenset(label for label, _ in kept)
            handle, hello_state, follows, catchup = \
                self._relay.attach_for_hello(client.send_frame, versions, proto,
                                             view=view,
                                             defer_background=sender is not None,
                                             max_frame=(partsmod.PART_MAX
                                                        if sender is not None
                                                        else None),
                                             interest=interest, tails=tails)
            # The sender's one seam back into the relay (design §4.2): a
            # slice whose patches collapsed while the link was behind is
            # resolved from the ring at the moment there is budget, so
            # what goes out is what the phone needs now rather than the
            # history of how the slice got here. `entity` (build L6) is
            # only ever passed by `PeerSender.pull`, for the lazy-attach
            # case; every other call keeps the two-argument shape this
            # lambda has always had.
            if sender is not None:
                sender.set_resolver(
                    lambda name, have, entity=None, h=handle: self._relay.frames_for(
                        h, name, have, entity=entity))
                if interest is not None:
                    sender.set_want_tails(kept)
                if view is not None:
                    # Tiering as of the moment of connect (design §5.1):
                    # without this the sender answers every `_tier` call
                    # with "no view yet" until the client's own follow-up
                    # `view` message arrives, which needlessly treats the
                    # hello's own view-scoped catch-up as background.
                    entity = view.get("entity")
                    entity = entity if isinstance(entity, str) else None
                    sender.set_view(view.get("surface"), entity,
                                    bool(view.get("visible", True)))
                    # The background slices the hello deferred (Home's
                    # `agents` and `projects`): queued now as tier-3 marks,
                    # behind everything the surface draws. A scoped client
                    # has no background: `want` decides what it is sent.
                    for name in () if interest is not None else self._relay.unheld(
                            handle, priority.SURFACE_BACKGROUND.get(
                                view.get("surface"), ())):
                        sender.pull(name, entity)
            root = self._rt.root()
            hello_frame = {
                "type": "hello", "root": root, "state": hello_state,
                # Named rather than carried, and arriving immediately
                # behind this frame on the same ordered channel. A client
                # that does not know the key sees the slices missing from
                # `state` and waits for the patches, which is what it did
                # before this existed.
                "follows": follows,
                # capability lists (frontend-arch §5.2): what THIS server
                # serves, so unwired UI derives instead of being flagged.
                # Old clients ignore the extra keys. Slices are already in
                # `root`. Stream kinds are the publishers that exist
                # in-tree (relay level feed + bus STREAM events).
                "acts": sorted({*self._acts, *self._client_acts}),
                "queries": sorted(self._registry.queries)
                if self._registry else [],
                "streams": ["level", "tail", "line", "tool", "shell"],
                "server": dict(self._server_info)}
            if interest is not None:
                # Additive: an old client ignores it, and a new one sends
                # `want` only when it sees it (design §6).
                hello_frame["features"] = ["scoped"]
            hello_bytes = state_log.frame_bytes(hello_frame)
            client.send_frame(hello_frame)
            # The catch-up, behind the hello and in order. Ring replays
            # first where the claim was covered, parts where it was not.
            for frame in catchup:
                client.send_frame(frame)
            # One row per handshake (diagnosis, "Also found"): the file
            # that did not exist when a stale tasks board had to be
            # diagnosed by reading code paths. `suppressed` is the field
            # that answers it directly, and it must not count a slice that
            # was named in `follows` — that one was promised, not withheld.
            state_log.hello(claimed, root, hello_state, boot_match,
                            resync=resync, remote=remote,
                            nbytes=hello_bytes, follows=follows)
            if want is not None:
                self._ack_want(client, want)
            return handle
        elif mtype == "want":
            self._handle_want(client, handle, msg)
        elif mtype == "act":
            if self._may_act(client):
                self._dispatch_act(client, msg)
            else:
                self._refuse_originless_act(client, msg)
        elif mtype == "query":
            self._dispatch_query(client, msg)
        elif mtype == "sync":
            # "I am behind on exactly this slice" (state-sync design §3.3).
            # Deliberately NOT in `_MAY_BLOCK`: it reads in-memory state
            # and a ring, the same as `have`, and pushing it to the worker
            # would put it behind whatever act is running — which is
            # exactly the case where a board is already stale.
            #
            # No handle means this connection never sent `have`, so there
            # is nothing attached to repair and nothing to answer with.
            name = msg.get("slice")
            have = msg.get("have")
            if handle is not None and isinstance(name, str) and name:
                have_i = int(have) if isinstance(have, (int, float)) else -1
                # `sync`-as-mark (remote-state-transport design §7, build
                # L9): a remote peer routes through its `PeerSender`
                # instead of `Relay.sync` computing and sending the
                # catch-up directly — a second `sync` for the same slice
                # then collapses onto the first (`PeerSender._mark_slice`)
                # instead of queueing a second full copy. The desktop
                # socket path has no sender and keeps today's behaviour
                # exactly (design §13: no window or budget applies to it).
                sender = getattr(client, "sender", None)
                if sender is not None:
                    sender.submit({"type": "sync", "slice": name, "have": have_i})
                else:
                    self._relay.sync(handle, name, have_i)
        elif mtype == "rx":
            # The phone's cumulative count of bulk bytes received
            # (state-sync T8). Cumulative on purpose: a lost report is
            # superseded by the next one rather than leaving the sender's
            # window permanently short. This is the ONLY real ack the Mac
            # has — `bufferedAmount` on aiortc is decremented at chunking
            # time and reads 0 with a thousand chunks still queued.
            sender = getattr(client, "sender", None)
            total = msg.get("bytes")
            if sender is not None and isinstance(total, (int, float)):
                sender.ack(int(total))
        elif mtype == "link":
            # What the phone's connection actually is, and what it is
            # hearing. `pair` selects the bulk budget (a relay path is
            # behind coturn's 64 kbps policer; a direct one is not) and
            # `conceal` drives the adaptive step — concealed audio samples
            # are the sound of someone hearing gaps, and nothing else the
            # Mac can measure says that.
            sender = getattr(client, "sender", None)
            if sender is not None:
                pair = msg.get("pair")
                if isinstance(pair, str):
                    sender.set_link(pair)
                conceal = msg.get("conceal")
                if isinstance(conceal, (int, float)):
                    sender.note_conceal(float(conceal))
                # htmlpad §4.5: the phone's playout lag `J` — jitter buffer
                # plus output — which the Mac's played-seconds clock cannot
                # see, so a cut can be placed where it was heard.
                j = msg.get("j")
                if isinstance(j, (int, float)) and not isinstance(j, bool):
                    sender.note_playout_lag(float(j))
        elif mtype == "view":
            # "This is what I'm showing" (remote-state-transport design
            # §5.1, build L4) — declared, not asked: the client names a
            # surface (and optionally the entity within it) on every route
            # change, visibility change, and once right after its `have`.
            # `set_view` re-tiers the sender's queue against
            # `vori/remote/priority.py`'s table AND pumps immediately, so
            # a switch to a surface whose slice is already sitting in the
            # queue as a background mark starts leaving on this tick
            # rather than waiting for the next timer.
            sender = getattr(client, "sender", None)
            surface = msg.get("surface")
            if sender is not None and isinstance(surface, str) and surface:
                entity = msg.get("entity")
                entity = entity if isinstance(entity, str) else None
                sender.set_view(surface, entity, bool(msg.get("visible", True)))
                if handle is not None and not self._scoped(client):
                    # Lazy attach's other half (design §9.2, build L6): a
                    # slice this surface owns that the hello never
                    # claimed — cursor still -1, never sent — is pulled
                    # now rather than waiting for it to next happen to
                    # change. A no-op for every slice the hello already
                    # covered (tier 1, or the view it was told about at
                    # connect time), which is the ordinary case.
                    for name in self._relay.unheld(
                            handle, priority.attached_for(surface)):
                        sender.pull(name, entity)
        elif mtype == "ping":
            client.send_frame({"type": "pong", "t": msg.get("t")})
        elif mtype == "clientlog":
            self._dispatch_client_log(client, msg)
        else:
            # An unknown frame type used to fall through here in silence,
            # which hid a whole class of client/server shape mismatches.
            self._complain(
                f"[state] dropped unknown message type {mtype!r}"
                + (f" (act {msg.get('act')!r})" if msg.get("act") else ""))
        return handle

    # -- on-demand remote: `want` (design §2.2, §5) ---------------------------

    def _scoped(self, client) -> bool:
        """Scoping is per client, and only when all three hold: a scopable
        carrier with a `PeerSender` (the budgeted phone path), a `have`
        that claimed proto >= 4, and `REMOTE_SCOPED_PUSH` on. Everything
        else — the local socket, Electron, VS Code, old phone bundles —
        has no interest and is sent everything, as before."""
        return (self._scopable(client)
                and getattr(client, "proto", 1) >= 4)

    @staticmethod
    def _scopable(client) -> bool:
        """The carrier half of `_scoped`, which is all that can be known
        before a `have` has claimed a proto."""
        return (bool(CFG.REMOTE_SCOPED_PUSH)
                and bool(getattr(client, "scopable", False))
                and getattr(client, "sender", None) is not None)

    @staticmethod
    def _parse_want(raw) -> dict | None:
        """A `want` frame, or None for anything malformed. Never trusted:
        a bad entry is dropped, never widened into something else."""
        if not isinstance(raw, dict):
            return None
        seq = raw.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            return None
        slices = raw.get("slices")
        tails: list[tuple[str, str]] = []
        for t in raw.get("tails") or ():
            if isinstance(t, dict) and isinstance(t.get("label"), str) \
                    and t["label"]:
                prio = "focus" if t.get("prio") == "focus" else "prefetch"
                tails.append((t["label"], prio))
        return {"seq": seq,
                "slices": [n for n in slices if isinstance(n, str)]
                if isinstance(slices, list) else [],
                "tails": tails,
                "visible": raw.get("visible") is not False}

    @staticmethod
    def _newer_want(a: dict | None, b: dict | None) -> dict | None:
        if a is None or b is None:
            return a or b
        return a if a["seq"] >= b["seq"] else b

    def _want_sets(self, want: dict | None):
        """`(slice interest, kept tails)` for a want, kept being
        `[(label, prio)]` capped at `REMOTE_TAIL_SUBS_MAX` (focus first; the
        overflow is logged as `want_trimmed`). No want yet means the
        always-on set and no tails."""
        if want is None:
            return priority.interest_for((), True), []
        known = set(self._rt.store.names())
        interest = priority.interest_for(
            [n for n in want["slices"] if n in known], want["visible"])
        if not want["visible"]:
            return interest, []
        kept, dropped = priority.trim_tails(want["tails"])
        if dropped:
            try:
                from ..remote import log as remote_log
                remote_log.event("want_trimmed", seq=want["seq"],
                                 asked=len(want["tails"]), kept=len(kept),
                                 dropped=len(dropped))
            except Exception:       # a log never breaks the want
                pass
        return interest, kept

    def _ack_want(self, client, want: dict) -> None:
        client.send_frame({"type": "want_ack", "seq": want["seq"]})

    def _handle_want(self, client, handle, msg: dict) -> None:
        """Apply a `want` (declarative: the whole interest set every time).
        A frame not newer than the last applied is ignored — except an
        equal `seq`, which is a re-send because the ack was lost and is
        acked again. One that arrives before the attach completes is held
        and applied by the `have` handler. An unscoped client's is dropped
        quietly: it was sent in error, and complaining helps nobody."""
        want = self._parse_want(msg)
        if want is None:
            return
        if handle is None:
            if self._scopable(client):
                held = getattr(client, "pending_want", None)
                client.pending_want = self._newer_want(want, held)
            return
        if not self._scoped(client):
            return
        last = getattr(client, "want_seq", -1)
        if want["seq"] < last:
            return
        if want["seq"] == last:
            self._ack_want(client, want)
            return
        client.want_seq = want["seq"]
        interest, kept = self._want_sets(want)
        behind = self._relay.set_interest(
            handle, interest, frozenset(label for label, _ in kept))
        sender = client.sender
        sender.set_want_tails(kept)
        for name, cursor in behind.items():
            sender._mark_slice(name, cursor)
        self._ack_want(client, want)

    #: Page frame events a client may report (htmlpad §7.3), and the only
    #: fields kept from each, every one a short string.
    _PAGE_EVENTS = {
        "page_frame_dead": ("page", "after_ms"),
        "page_cue_miss": ("page", "id"),
        "page_kit_error": ("page", "message"),
        # the frame loaded and its kit never said ready (policy refused the
        # script, or it died on load): pointing and narration are silently off
        "page_kit_silent": ("page", "after_ms"),
    }

    def _record_page_events(self, events: list) -> list:
        """Write the page frame's events to the audio-path log beside the
        Mac's own `page_cue_*` rows, and return the rest. Shape-checked and
        capped: an id of an anchor at most, a kit message at most 200
        characters. Never shown to the model, never acted on."""
        rest = []
        for item in events[:60]:
            kind = item.get("kind") if isinstance(item, dict) else None
            keep = self._PAGE_EVENTS.get(kind) if isinstance(kind, str) else None
            if keep is None:
                rest.append(item)
                continue
            fields = {}
            for k in keep:
                v = item.get(k)
                if isinstance(v, bool):
                    continue
                if isinstance(v, (int, float)):
                    fields[k] = v
                elif isinstance(v, str):
                    fields[k] = v[:200]
            try:
                from ..storage import audio_events
                audio_events.record(kind, **fields)
            except Exception:
                pass
        return rest + events[60:]

    def _dispatch_client_log(self, client, msg: dict) -> None:
        """The phone's own peer-connection post-mortem, carried up on the
        connection that replaced the dead one.
        Every drop analysis so far has split on one fact the Mac cannot
        see: what the phone's `RTCPeerConnection` was doing in the seconds
        before it gave up. The Mac's log said 69 s twice; the
        server's signalling log said the real lifetime was ~40 s twice and
        the other ~30 s was the Mac lagging. Nothing on this machine could
        name what ended the 40 s, because the phone writes nothing durable.
        This is the phone writing it down and handing it over.

        `pairstats` extended the same events list with `getStats()` samples
        of the selected candidate pair (postmortem.ts's `PeerStatsEvent`) —
        the evidence for whether the phone's ICE consent checks are starved
        from the first second of every connection. Told apart from the
        state transitions by `kind`.

        `audiotel` (vori-web's `audiotel.ts`) rides the same list with a
        third and fourth kind: a once-a-second sample of whether the phone
        actually played what this Mac queued (`phone_audio_sample`), and the
        backgrounded/locked/hidden transitions around it
        (`phone_lifecycle`). Unlike the postmortem kinds above, which only
        arrive once on the NEXT connection after a drop, these are pushed
        continuously while the connection is live — that is the entire
        point, a time series to line up against this process's own
        `sink_play`/`sink_recv` rows on the same clock.

        Answers only, never questions: this accepts a list and appends it to
        the remote log. Nothing here is trusted for any decision.

        Page frame events (htmlpad §7.3) are the one kind any client may
        send, desk or phone: `_record_page_events` takes them out first."""
        events = msg.get("events")
        if not isinstance(events, list) or not events:
            return
        events = self._record_page_events(events)
        if not getattr(client, "is_remote", False):
            return              # a desktop socket has no peer to report on
        if not events:
            return
        try:
            from ..remote import log as remote_log
            # One row per event, not one row holding a list: the log's
            # `_clean` flattens any container to a 200-character repr, and a
            # truncated post-mortem is worse than none. Same shape as the
            # Mac's own `peer_state` rows, so the two read side by side.
            for item in events[:60]:
                if not isinstance(item, dict):
                    continue
                ms = item.get("ms")
                ms_clean = ms if isinstance(ms, (int, float)) else None
                kind = item.get("kind")
                if kind == "stats":
                    remote_log.event(
                        "peer_client_stats",
                        client=getattr(getattr(client, "meter", None),
                                       "label", None),
                        ms=ms_clean,
                        state=str(item.get("state", ""))[:20],
                        requests_sent=_num(item.get("requestsSent")),
                        requests_received=_num(item.get("requestsReceived")),
                        responses_sent=_num(item.get("responsesSent")),
                        responses_received=_num(item.get("responsesReceived")),
                        consent_requests_sent=_num(item.get("consentRequestsSent")),
                        bytes_sent=_num(item.get("bytesSent")),
                        bytes_received=_num(item.get("bytesReceived")),
                        rtt=_num(item.get("currentRoundTripTime")),
                        local_candidate_type=str(item.get("localCandidateType", ""))[:20],
                        remote_candidate_type=str(item.get("remoteCandidateType", ""))[:20],
                        protocol=str(item.get("protocol", ""))[:20],
                        # The selected candidate's address:port each side. A
                        # carrier NAT rebinding the phone's public mapping
                        # mid-session (leading suspect for the ~140s one-way
                        # inbound death, findings §2) shows here as a change in
                        # the last samples before inbound stops.
                        local_addr=str(item.get("localCandidateAddress", ""))[:50],
                        local_port=_num(item.get("localCandidatePort")),
                        remote_addr=str(item.get("remoteCandidateAddress", ""))[:50],
                        remote_port=_num(item.get("remoteCandidatePort")))
                elif kind == "audiotel":
                    remote_log.event(
                        "phone_audio_sample",
                        ms=ms_clean,
                        ctx_state=str(item.get("ctxState", ""))[:20],
                        el_muted=_bool(item.get("elMuted")),
                        el_paused=_bool(item.get("elPaused")),
                        el_volume=_num(item.get("elVolume")),
                        el_ready_state=_num(item.get("elReadyState")),
                        el_has_src=_bool(item.get("elHasSrc")),
                        sink_id=str(item.get("sinkId", ""))[:40],
                        visibility=str(item.get("visibility", ""))[:20],
                        mic_live=_bool(item.get("micLive")),
                        track_ready_state=str(item.get("trackReadyState", ""))[:20],
                        track_muted=_bool(item.get("trackMuted")),
                        track_enabled=_bool(item.get("trackEnabled")),
                        packets_received=_num(item.get("packetsReceived")),
                        bytes_received=_num(item.get("bytesReceived")),
                        concealed_samples=_num(item.get("concealedSamples")),
                        total_samples_received=_num(item.get("totalSamplesReceived")),
                        audio_level=_num(item.get("audioLevel")),
                        native_category=str(item.get("nativeCategory", ""))[:30],
                        native_mode=str(item.get("nativeMode", ""))[:30],
                        native_route=str(item.get("nativeRoute", ""))[:60])
                elif kind == "lifecycle":
                    remote_log.event(
                        "phone_lifecycle",
                        ms=ms_clean,
                        transition=str(item.get("transition", ""))[:30])
                elif kind == "view_latency":
                    # The loading contract's own measurement (remote-state-
                    # transport design §8.5, build L5): milliseconds from the
                    # phone's `view` frame leaving to that surface's tier-2
                    # slice(s) reaching `version >= 0` with `gap` clear.
                    # Without this row the loader's flicker is an opinion —
                    # this is what makes it a number. Named here explicitly
                    # rather than falling through to the `else` branch below,
                    # which would mislabel it as a peer connection-state
                    # transition it is not.
                    remote_log.event(
                        "view_latency",
                        ms=ms_clean,
                        surface=str(item.get("surface", ""))[:20],
                        from_version=_num(item.get("from_version")))
                else:
                    remote_log.event(
                        "peer_client_state",
                        ms=ms_clean,
                        conn=str(item.get("conn", ""))[:20],
                        ice=str(item.get("ice", ""))[:20])
        except Exception as e:  # noqa: BLE001 — bookkeeping never raises
            self._complain(f"[state] client log write failed: {e}")

    def client_gone(self, client, handle) -> None:
        """A connection is over, whatever carried it: detach its relay
        handle and tell the one consumer that cares (the shell manager,
        `register_client_gone`) so a dropped connection leaves no pty
        behind. Exactly what `_serve_ws`'s own teardown did inline."""
        if handle is not None:
            self._relay.detach(handle)
        with self._client_kinds_lock:
            self._client_kinds.pop(client, None)
        # The last partial minute, written down rather than lost — a
        # connection that dies mid-burst is exactly the one worth counting.
        meter = getattr(client, "meter", None)
        if meter is not None:
            meter.flush()
            try:
                client.meter = None
            except Exception:
                pass
        # A stale relay handle resolves to nothing, which would look like
        # a sender that had quietly stopped repairing anything.
        sender = getattr(client, "sender", None)
        if sender is not None:
            sender.set_resolver(None)
            if getattr(sender, "wire_meter", None) is not None:
                sender.wire_meter.flush()
                sender.wire_meter = None
        if self._client_gone is not None:
            try:
                self._client_gone(client)
            except Exception as e:  # noqa: BLE001 — shed to nothing
                self._complain(f"[state] client-gone handler error: {e}")

    @staticmethod
    def _may_act(client) -> bool:
        """Acts (and shell keystrokes) need a connection that presented an
        allowed Origin. Anything else shaped like a client — the remote
        peer on the relay path, which has its own authentication — carries
        no `act_trusted` attribute and is trusted as before."""
        return getattr(client, "act_trusted", True)

    def _refuse_originless_act(self, client, msg: dict) -> None:
        act = str(msg.get("act") or msg.get("name") or "")
        self._complain(f"[state] act {act!r} refused: connection sent no Origin")
        frame = {"type": "ack", "act": act, "ok": False,
                 "why": "acts need an allowed Origin; this connection sent none"}
        rid = msg.get("rid", msg.get("id"))
        if rid is not None:
            frame["rid"] = rid
        client.send_frame(frame)

    def _dispatch_act(self, client: _Client, msg: dict) -> None:
        # §9.2's command shape — {"type":"act","id","name","params"} —
        # normalises onto the existing flat act wire, so both doors share
        # the replay cache and every existing client stays untouched.
        if "act" not in msg and "name" in msg:
            msg = {"type": "act", "act": str(msg["name"]),
                   "rid": msg.get("id"), **dict(msg.get("params") or {})}
        act = str(msg.get("act", ""))
        rid = msg.get("rid")
        if rid is not None:
            with self._ack_lock:
                cached = self._ack_replay.get(str(rid))
            if cached is not None:
                # idempotent replay: same rid → the original ack, no
                # second execution (a queued act resent after reconnect)
                client.send_frame(cached)
                return
        params = {k: v for k, v in msg.items() if k not in ("type", "act")}
        client_handler = self._client_acts.get(act)
        handler = self._acts.get(act)
        if client_handler is None and handler is None:
            self._complain(f"[state] act {act!r} refused: no such act")
            client.send_frame({"type": "ack", "act": act, "ok": False,
                               "why": f"no such act: {act!r}"})
            return
        data = None
        try:
            result = (client_handler(client, params) if client_handler is not None
                      else handler(params))
            if len(result) == 3:
                ok, why, data = result
            else:
                ok, why = result
        except Exception as e:  # noqa: BLE001
            ok, why = False, f"{e.__class__.__name__}: {e}"
            self._complain(f"[state] act {act!r} raised {why}")
        else:
            if not ok:
                self._complain(f"[state] act {act!r} refused: {why}")
        frame = {"type": "ack", "act": act, "ok": bool(ok), "why": why}
        if rid is not None:
            frame["rid"] = rid            # the client's correlation id
        if data is not None:
            frame["data"] = data
        if rid is not None:
            with self._ack_lock:
                self._ack_replay[str(rid)] = _ack_replay_frame(frame)
                while len(self._ack_replay) > ACK_REPLAY_KEEP:
                    self._ack_replay.popitem(last=False)
        self._send_reply(client, frame)

    def _dispatch_binary(self, client: _Client, payload: bytes) -> None:
        """Route an inbound BINARY frame — shell keystrokes, per the layout
        in design.md §3: version byte, kind byte, shell-id length byte,
        shell id, then the raw payload. Malformed frames and frames with
        no registered consumer are dropped silently, the same posture as
        an unknown act's params would get if acts could arrive malformed."""
        if self._binary_handler is None or len(payload) < 3 \
                or payload[0] != SHELL_FRAME_VERSION:
            return
        kind = payload[1]
        id_len = payload[2]
        if len(payload) < 3 + id_len:
            return
        shell_id = payload[3:3 + id_len].decode("utf-8", errors="replace")
        body = bytes(payload[3 + id_len:])
        try:
            self._binary_handler(client, kind, shell_id, body)
        except Exception as e:  # noqa: BLE001 — shed to nothing
            self._complain(f"[state] shell binary handler error: {e}")

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
            self._httpd.server_close()
        except Exception:
            pass
        if self._engine_marker:
            self._remove_engine_file()
            self.launch_key.withdraw()
