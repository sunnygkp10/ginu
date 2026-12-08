"""Attach, detach, the pty pumps and the one pen on the shells slice
(side-navigation design.md §1.2, §1.4, §4, §5).

A shell is a tmux session that runs whether anyone is looking or not.
vori attaches a pty to it **only while a browser is showing it**, so an
unwatched shell costs nothing here — no thread, no fd, no buffer. Attach
forks one pty and one `tmux attach-session` client per (browser, shell);
detach takes them away and leaves the session running. That asymmetry is
the whole reason tmux was chosen (requirements 16 and 21).

**Three threads, and what each is allowed to do.**

- `shell-pty-<id>`, one per attachment: the only thing that touches the
  master fd. It `select`s on the fd and a wake pipe, drains reads into a
  buffer and drains queued keystrokes out. It never sends a frame and
  never runs a subprocess.
- `shell-pump`, one: wakes every 16 ms while anything is attached and
  flushes each buffer as at most one frame. One display frame is the unit
  — the research's worst case, `yes hello` at 170 MB/s over 333,339 reads
  in two seconds, is ~166,000 frames a second read raw and ~62 flushed.
- `shell-work`, one: every tmux subprocess, serialised. attach, detach,
  resize, repair and the reconcile poll all queue here, so they cannot
  interleave and neither the pump nor a connection's reader thread ever
  blocks on a `subprocess.run`.

Act handlers run on the connection's reader thread under a documented
"must be quick or hand off" contract (`state/server.py`), so `attach`,
`detach` and `resize` validate in memory and hand off. Keystrokes are a
buffer append and a one-byte pipe write, never a blocking write to a pty
whose input buffer may be full (§1.4, "never on the reader thread").

**The overflow answer, which is one behaviour with the pump.** A flush is
capped at `MAX_FLUSH`. Over it the OLDEST bytes go and the newest are
kept, because in a terminal the newest bytes are the screen and the older
ones have already been overwritten. Two things then make that safe rather
than corrupting:

- the cut is moved forward to the next ESC (`_safe_tail`), so a flush
  never begins in the middle of an escape sequence and the client's
  parser is never left mid-state;
- the flush is followed by a repaint, which is the thing tmux buys that a
  bare pty could not: a dropped chunk in a delta stream is normally
  unrecoverable, and here it is a momentary redraw.

The same repair runs when `_Client.try_send_bytes` reports the outbound
queue full, and when the client asks for one.

**Three calls name an operating system, and they are not here.**
`openpty`, the `TIOCSWINSZ` ioctl and the `TIOCSCTTY` ioctl come from the
platform `Terminal` service (`vori/platform/<os>/terminal.py`, design
§1.2); everything else on this page — the fork, the fds, the threads, the
flush cap, the repaint — is policy and stays. `_terminal()` resolves the
service, and `_spawn` resolves it *before* it forks, because a child
between `fork` and `exec` must not import anything.
**The slice writer is claimed ONCE**, in `__init__`, and nothing else in
the tree writes `shells`. A second claim raises rather than quietly
sharing the pen — which is the point: a second claim half-booted Work, and a
fresh slice with exactly one owner sidesteps that.
"""
from __future__ import annotations

import os
import queue
import select
import signal
import threading
import time
from dataclasses import dataclass, field

from .. import clock
from ..state import runtime as state_runtime
from ..state.server import (SHELL_FRAME_VERSION, SHELL_INPUT, SHELL_OUTPUT,
                            SHELL_REPAINT, SHELL_SEED)
from . import registry as shell_registry
from . import tmux
from .host import HostStream, ShellHost, TmuxHost, _terminal

# One display frame. The reader never sends a frame per read; it appends,
# and the pump flushes at most this often (§1.4).
PUMP_S = 0.016

# The flush cap (§1.4). 62 frames a second of 2.7 MB each is hopeless, so
# a flush over this keeps the newest bytes and is marked truncated.
MAX_FLUSH = 256 * 1024

# The reader's own ceiling, so a stalled pump cannot grow a buffer without
# bound. Same policy as the flush cap, applied one layer earlier.
MAX_BUFFER = 4 * MAX_FLUSH

# Measured pty chunk size is ~1 KB (§1.4); asking for 64 KB costs nothing
# and means one syscall instead of sixty-four under a flood.
READ_CHUNK = 64 * 1024

# How far past a truncation cut to look for an ESC before giving up and
# taking the cut as it fell. Comfortably more than the longest escape
# sequence a terminal emits, and cheap to scan.
ESC_SCAN = 4096

# The floor between two repaints of one shell. Under a sustained flood
# every flush truncates, and a `capture-pane` per 16 ms tick would be 62
# subprocesses a second repainting a screen that is about to be
# overwritten anyway. The flag survives the wait, so the LAST truncation
# still gets its repaint — within this long of the flood ending.
REPAIR_MIN_S = 0.2

# The reader's select timeout: long enough to be idle-cheap, short enough
# that a stop flag is noticed promptly. The wake pipe is what makes
# keystroke latency independent of this.
SELECT_S = 0.25

# The reconcile poll (§4: "refreshed on change and on a slow poll").
# Faster while something is attached, because that is when a shell dying
# is worth noticing quickly; slower otherwise. With nothing recorded and
# nothing attached the poll doesn't run at all — a feature nobody is using
# should not cost a subprocess a minute forever.
POLL_ATTACHED_S = 5.0
POLL_IDLE_S = 30.0

# `last_input_at` is stamped in memory on every keystroke and written to
# `shells.json` at most this often (and on detach). The design asks for
# "one wall-clock stamp on the input path"; a disk write per keystroke is
# not what that means.
INPUT_PERSIST_S = 10.0

# A stopped shell that no vori pane has shown (nor an outside `tmux attach`
# has had open) for this long is ended by the host (shell-redesign D5). Long
# enough to come back and read why it stopped; short enough that the list does
# not pile up. Counted from the later of `died_at` and `last_shown_at`. The
# only place vori ends a shell unasked, so it only ever acts on a shell tmux
# itself reports dead in the same read.
STOPPED_KEEP_S = 600.0

# Consecutive `try_send_bytes` failures before the attachment is torn
# down. A queue that stays full is a browser that has stopped draining,
# and repainting at it forever helps nobody.
SEND_FAIL_LIMIT = 8

# The repaint's first bytes. tmux puts an attached client's terminal into
# the alternate screen and keeps it there for the life of the attachment
# (measured: `\x1b[?1049h` is in the attach repaint, and `refresh-client`
# does NOT re-send it). A client that answers a repaint with `term.reset()`
# has therefore left the buffer tmux believes it is in, so the repaint
# payload puts it back before painting.
ALT_ENTER = b"\x1b[?1049h\x1b[H\x1b[2J"


def frame(kind: int, shell_id: str, payload: bytes) -> bytes:
    """The wire layout from design.md §3: version, kind, id length, id,
    payload. The mirror of `_dispatch_binary`'s decode in `state/server.py`."""
    idb = shell_id.encode()
    return bytes((SHELL_FRAME_VERSION, kind, len(idb))) + idb + payload


def _crlf(text: str) -> bytes:
    """`capture-pane` returns lines separated by `\\n`. A terminal needs
    CRLF: `LiveTerm` runs with `convertEol: false` because a pty emits real
    CRLF and converting it corrupts absolute positioning (§2), so a bare
    `\\n` here would staircase every seeded line down the screen."""
    if not text:
        return b""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return ("\r\n".join(lines) + "\r\n").encode("utf-8", "replace")


def _safe_tail(data: bytes, limit: int) -> bytes:
    """Keep the newest `limit` bytes, then walk the cut FORWARD to the next
    ESC so the kept slice never opens mid-escape-sequence.

    Dropping the oldest bytes is the design's answer (§1.4). Dropping them
    at an arbitrary offset is not quite: the first kept bytes would be the
    tail of a sequence whose introducer went, and the client's parser would
    eat the real content that follows as parameters. The repaint would fix
    the screen and the parser would still be wrong. Scanning to the next
    ESC costs a `find` over 4 KB and removes the whole class."""
    if len(data) <= limit:
        return data
    cut = len(data) - limit
    found = data.find(0x1B, cut, cut + ESC_SCAN)
    if found > 0:
        cut = found
    return data[cut:]


# `scan_bell` states: the escape-sequence position the last chunk ended in.
_BEL_PLAIN, _BEL_ESC, _BEL_OSC, _BEL_OSC_ESC = 0, 1, 2, 3


def scan_bell(data: bytes, state: int = _BEL_PLAIN) -> tuple[bool, int]:
    """Did `data` ring the bell, and where does the escape-sequence parse
    stand afterwards.
    A BEL (0x07) rings — except as the terminator of an OSC string
    (`ESC ] ... BEL`, how a shell sets its title), which is not a bell at
    all. `state` carries the parse across reads, so a sequence split between
    two chunks is still read as one. tmux does not flag a bell in a window
    a client is attached to, so this
    is the only way an attached shell's bell is seen.
    """
    rang = False
    for b in data:
        if state == _BEL_PLAIN:
            if b == 0x07:
                rang = True
            elif b == 0x1B:
                state = _BEL_ESC
        elif state == _BEL_ESC:
            state = _BEL_OSC if b == 0x5D else (
                _BEL_ESC if b == 0x1B else _BEL_PLAIN)
        elif state == _BEL_OSC:
            if b == 0x07:
                state = _BEL_PLAIN
            elif b == 0x1B:
                state = _BEL_OSC_ESC
        else:  # _BEL_OSC_ESC: ESC \ is the string terminator
            state = _BEL_PLAIN if b == 0x5C else (
                _BEL_OSC_ESC if b == 0x1B else _BEL_OSC)
    return rang, state


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    _terminal().set_winsize(fd, cols, rows)


@dataclass
class _Attachment:
    """One browser looking at one shell: one pty, one tmux client, one
    reader thread. Keyed by (connection, shell) rather than by shell alone,
    because §5 says a second client attaching gets the byte stream too and
    input from both interleaves — two vori panes are two tmux clients, the
    same as an outside `tmux attach`, so there is one rule rather than two."""

    key: tuple
    shell_id: str
    slug: str
    client: object                   # state.server._Client
    master: int
    pid: int
    tty: str                         # the client name `detach-client -t` wants
    cols: int
    rows: int
    wake_r: int
    wake_w: int
    lock: threading.Lock = field(default_factory=threading.Lock)
    out: bytearray = field(default_factory=bytearray)     # pty -> browser
    inbuf: bytearray = field(default_factory=bytearray)   # browser -> pty
    truncated: bool = False          # the reader had to drop; the pump repairs
    stop: bool = False
    thread: object = None
    needs_repair: bool = False
    repair_queued: bool = False
    last_repair: float = 0.0
    send_fails: int = 0
    dropped: int = 0                 # bytes the cap threw away, cumulative
    repairs: int = 0
    bell_state: int = _BEL_PLAIN     # scan_bell's parse position between reads


class ShellManager:
    """The session-side half of Shell. Construct one; it claims the slice,
    reconciles the registry against tmux and then does nothing until a
    browser attaches."""

    def __init__(self, registry=None, complain=None,
                 host: ShellHost | None = None) -> None:
        self.host: ShellHost = host or TmuxHost()
        self.registry = registry or shell_registry.Registry()
        self._complain = complain or (lambda m: None)
        self.preflight = self.host.preflight()
        self._lock = threading.RLock()
        self._att: dict[tuple, _Attachment] = {}
        # An attach is queued before it exists, so the map alone cannot
        # answer "is this pane already coming up". Without these two, a
        # browser that mounts the terminal twice — which React in strict
        # mode does as a matter of course — forks two ptys onto one shell
        # and only ever detaches one.
        self._pending: set = set()      # attach queued or running
        self._cancel: set = set()       # detached before its attach landed
        self._sizes: dict[str, tuple[int, int]] = {}     # shell -> wanted geometry
        self._applied: dict[str, tuple[int, int]] = {}   # shell -> geometry on tmux
        self._last_input: dict[str, float] = {}          # wall, in memory
        self.stopped_keep_s = STOPPED_KEEP_S
        self._now = clock.wall           # a seam for the clean-up's clock
        self._bell: set[str] = set()     # shells that rang while attached, unseen
        self._persisted: dict[str, float] = {}           # wall, last written
        self._published: dict | None = None
        self._last_poll = 0.0
        self._stopping = False
        self._wake = threading.Event()
        self._jobs: queue.Queue = queue.Queue()

        # The one claim. Nothing else in the tree writes `shells`; a second
        # claim raises here rather than half-booting, which is the whole
        # value of the single-writer rule.
        self._writer = None
        rt = state_runtime.get()
        if rt is not None:
            self._writer = rt.claim("shells", by="shell")

        self._work = threading.Thread(target=self._work_loop, name="shell-work",
                                      daemon=True)
        self._pump = threading.Thread(target=self._pump_loop, name="shell-pump",
                                      daemon=True)
        self._work.start()
        self._pump.start()
        # Restore validates against tmux, it does not trust the file (§4) —
        # on the work thread, because session boot should not wait on a
        # subprocess for a feature nobody has opened yet.
        self._jobs.put(("refresh", True))

    # -- the doors the server calls -----------------------------------------

    def attach(self, client, shell_id: str, cols: int, rows: int):
        """`shell.attach {id, cols, rows}`, a client act. Validates what it
        can in memory and hands the rest off, per §1.4's reader-thread
        contract. Returns `(ok, why)`; the pane appearing is the real ack."""
        if not self.preflight.ok:
            # Cached at construction: tmux installed since (the onboarding
            # row's Re-check) would otherwise stay refused until restart.
            self.preflight = self.host.preflight(force=True)
        if not self.preflight.ok:
            return False, self.preflight.hint
        cols, rows = self._sane(cols, rows)
        rec = self.registry.get_shell(shell_id)
        if rec is None:
            return False, f"no shell {shell_id!r}"
        key = (id(client), shell_id)
        with self._lock:
            self._sizes[shell_id] = (cols, rows)
            if key in self._att:
                # Re-attaching the pane that is already open: take the new
                # geometry and repaint rather than forking a second pty.
                self._att[key].needs_repair = True
                self._jobs.put(("resize", shell_id))
            elif key in self._pending:
                self._cancel.discard(key)     # it was on its way; let it land
            else:
                self._pending.add(key)
                self._jobs.put(("attach", (client, shell_id, cols, rows)))
        self._wake.set()
        return True, ""

    def detach(self, client, shell_id: str):
        """`shell.detach {id}`. Leaving the shell, closing the pane and
        changing the split all land here; the tmux session and everything
        in it keeps running."""
        key = (id(client), shell_id)
        att = self._take(key)
        if att is None:
            with self._lock:
                if key in self._pending:
                    # Opened and closed faster than the fork: let the
                    # attach land and take itself straight back down,
                    # rather than leaving a pty nobody will ever detach.
                    self._cancel.add(key)
                    return True, ""
            return False, "not attached"
        self._jobs.put(("teardown", att))
        return True, ""

    def detach_all(self, client) -> int:
        """Every shell this connection was showing. The socket dropping and
        vori exiting are the same path as closing a pane (§5)."""
        with self._lock:
            keys = [k for k in self._att if k[0] == id(client)]
            self._cancel |= {k for k in self._pending if k[0] == id(client)}
        n = 0
        for k in keys:
            att = self._take(k)
            if att is not None:
                self._jobs.put(("teardown", att))
                n += 1
        return n

    def resize(self, client, shell_id: str, cols: int, rows: int):
        """`shell.resize {id, cols, rows}`. Two calls in this order, both
        required (§1.3): `resize-window` so tmux's own model changes under
        `window-size manual`, then `TIOCSWINSZ` so the pty agrees. Doing
        only the second leaves tmux painting at the old width.

        Coalesced: a window drag fires this ~60 times a second and the job
        reads the latest wanted geometry, so a burst collapses to one
        subprocess."""
        cols, rows = self._sane(cols, rows)
        with self._lock:
            self._sizes[shell_id] = (cols, rows)
        self._jobs.put(("resize", shell_id))
        return True, ""

    def on_binary(self, client, kind: int, shell_id: str, payload: bytes) -> None:
        """The one consumer of inbound BINARY frames, wired through
        `StateServer.register_binary_handler`. Keystrokes are a buffer
        append and a pipe poke; an inbound repaint frame is the client
        asking for the same repair the pump asks for itself (§1.4)."""
        if kind == SHELL_INPUT:
            self._input(client, shell_id, payload)
        elif kind == SHELL_REPAINT:
            self.request_repaint(client, shell_id)

    def request_repaint(self, client, shell_id: str):
        att = self._get(client, shell_id)
        if att is None:
            return False, "not attached"
        att.needs_repair = True
        self._wake.set()
        return True, ""

    def capture(self, shell_id: str) -> str:
        """A fresh `capture-pane` — the user's manual repaint (§3's
        `shell.capture` query) and the body of the automatic one."""
        rec = self.registry.get_shell(shell_id)
        if rec is None:
            raise KeyError(shell_id)
        return self.host.capture(self.host.slug_of(rec.tmux_session))

    def refresh(self, *, reconcile: bool = False) -> None:
        """Recompute the slice from tmux plus the file and publish it if it
        changed. Cheap to call from a verb after any mutation."""
        self._jobs.put(("refresh", reconcile))

    def shutdown(self) -> None:
        """vori exiting is a detach, not a close (§5, assumption 5). Every
        tmux session survives this untouched."""
        self._stopping = True
        with self._lock:
            keys = list(self._att)
        for k in keys:
            att = self._take(k)
            if att is not None:
                self._teardown(att)
        self._persist_input(force=True)
        self._wake.set()
        self._jobs.put(("stop", None))
        self._work.join(timeout=2.0)
        self._pump.join(timeout=1.0)

    # -- introspection (tests, and the verbs in step 8) ----------------------

    def is_attached(self, client, shell_id: str) -> bool:
        return self._get(client, shell_id) is not None

    def attachment_count(self, shell_id: str | None = None) -> int:
        with self._lock:
            if shell_id is None:
                return len(self._att)
            return sum(1 for k in self._att if k[1] == shell_id)

    def stats(self, client, shell_id: str) -> dict:
        """What the pump did to one attachment: bytes thrown away by the
        cap and repaints issued. The `clipped` marker in the pane header is
        the client's own read of a repaint frame arriving; this is the
        number behind it."""
        att = self._get(client, shell_id)
        if att is None:
            return {}
        return {"dropped": att.dropped, "repairs": att.repairs,
                "cols": att.cols, "rows": att.rows, "tty": att.tty}

    def sync(self, timeout: float = 5.0) -> bool:
        """Block until the work queue has drained past this point. Tests
        want it; nothing in production does."""
        done = threading.Event()
        self._jobs.put(("sync", done))
        return done.wait(timeout)

    # -- internals: bookkeeping ----------------------------------------------

    def _sane(self, cols: int, rows: int) -> tuple[int, int]:
        """A terminal with no geometry draws boxes at the wrong width and
        never corrects itself (§1.4). A missing or absurd size is a bug
        upstream, and 80x24 is the answer every terminal has given to it."""
        try:
            cols, rows = int(cols), int(rows)
        except (TypeError, ValueError):
            return 80, 24
        if not (1 <= cols <= 2000) or not (1 <= rows <= 2000):
            return 80, 24
        return cols, rows

    def _get(self, client, shell_id: str) -> _Attachment | None:
        with self._lock:
            return self._att.get((id(client), shell_id))

    def _take(self, key) -> _Attachment | None:
        """Pop exactly once, so teardown can never run twice on one pty."""
        with self._lock:
            return self._att.pop(key, None)

    def _snapshot(self) -> list:
        with self._lock:
            return list(self._att.values())

    def _poke(self, att: _Attachment) -> None:
        try:
            os.write(att.wake_w, b"\x01")
        except OSError:
            pass

    def _input(self, client, shell_id: str, payload: bytes) -> None:
        att = self._get(client, shell_id)
        if att is None:
            return
        with att.lock:
            att.inbuf += payload
        self._poke(att)
        self._last_input[shell_id] = clock.wall()

    def _persist_input(self, *, force: bool = False) -> None:
        """`last_input_at` reaches disk on a clock, not on a keystroke."""
        for sid, ts in list(self._last_input.items()):
            if force or ts - self._persisted.get(sid, 0.0) >= INPUT_PERSIST_S:
                self._persisted[sid] = ts
                self.registry.touch_input(sid, ts)

    # -- internals: the work thread (every tmux subprocess) ------------------

    def _work_loop(self) -> None:
        while True:
            job, arg = self._jobs.get()
            if job == "stop":
                return
            try:
                if job == "attach":
                    self._attach_now(*arg)
                elif job == "teardown":
                    self._teardown(arg)
                elif job == "resize":
                    self._resize_now(arg)
                elif job == "repair":
                    self._repair(arg)
                elif job == "refresh":
                    self._refresh(reconcile=bool(arg))
                elif job == "sync":
                    arg.set()
            except tmux.TmuxUnavailable as e:
                self._complain(f"[shell] {e}")
            except Exception as e:  # noqa: BLE001 — one shell must not take the session
                self._complain(f"[shell] {job} failed: {e.__class__.__name__}: {e}")

    def _attach_now(self, client, shell_id: str, cols: int, rows: int) -> None:
        """The order in §1.4, and getting it wrong is the classic terminal
        bug: geometry reaches tmux and the pty BEFORE the first byte is
        drawn, so nothing has to wait for a later resize to look right."""
        key = (id(client), shell_id)
        try:
            self._attach_inner(key, client, shell_id, cols, rows)
        finally:
            with self._lock:
                self._pending.discard(key)
                self._cancel.discard(key)

    def _attach_inner(self, key, client, shell_id: str,
                      cols: int, rows: int) -> None:
        rec = self.registry.get_shell(shell_id)
        if rec is None:
            return
        slug = self.host.slug_of(rec.tmux_session)
        if not self.host.exists(slug):
            # The file said it existed and tmux says otherwise; tmux wins.
            self._refresh(reconcile=True)
            return

        self.registry.touch_shown(shell_id, self._now())
        # Attaching is looking: tmux clears its own bell flag on attach, so
        # the stream-scanned one clears with it.
        with self._lock:
            self._bell.discard(shell_id)

        # 1. tmux's own model of the window, under `window-size manual`.
        with self._lock:
            cols, rows = self._sizes.get(shell_id, (cols, rows))
        self.host.resize(slug, cols=cols, rows=rows)
        self._applied[shell_id] = (cols, rows)

        # 2. The seed: the scrollback ABOVE the screen, read before any pty
        #    exists so it cannot race the repaint that paints on top of it.
        try:
            seed = self.host.capture(slug, history_only=True)
        except RuntimeError:
            seed = ""

        # 3. The pty, sized before the fork. `pty.fork()` gives no way to
        #    set the winsize before the child execs, and a size arriving
        #    after tmux has drawn is exactly the failure this order exists
        #    to avoid — so the pair is opened, sized, and only then forked.
        stream = self.host.attach(slug, cols, rows)
        master, pid, tty = stream.master, stream.pid, stream.tty

        # 4. The seed frame, before the reader thread can buffer one byte.
        if seed.strip():
            client.try_send_bytes(frame(SHELL_SEED, shell_id, _crlf(seed)))

        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_r, False)
        att = _Attachment(key=key, shell_id=shell_id, slug=slug, client=client,
                          master=master, pid=pid, tty=tty, cols=cols, rows=rows,
                          wake_r=wake_r, wake_w=wake_w)
        with self._lock:
            undo = self._stopping or key in self._cancel
            if not undo:
                self._att[key] = att
        if undo:
            self._teardown(att)
            return
        att.thread = threading.Thread(target=self._read_loop, args=(att,),
                                      name=f"shell-pty-{shell_id}", daemon=True)
        att.thread.start()
        self._wake.set()
        self._refresh()

    def _teardown(self, att: _Attachment) -> None:
        """`detach-client`, close the fd, reap the child, join the reader.
        The tmux session survives all of it."""
        att.stop = True
        self._poke(att)
        thread = att.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        if att.tty:
            try:
                self.host.detach(HostStream(att.master, att.pid, att.tty))
            except Exception:  # noqa: BLE001 — a client already gone is not news
                pass
        for fd in (att.master, att.wake_r, att.wake_w):
            try:
                os.close(fd)
            except OSError:
                pass
        self._reap(att.pid)
        self._persist_input(force=True)
        self.registry.touch_shown(att.shell_id, self._now())
        self._refresh()

    def _reap(self, pid: int) -> None:
        if not pid:
            return
        for _ in range(25):                       # ~0.5 s of grace
            try:
                done, _st = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                return
            if done:
                return
            time.sleep(0.02)
        try:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        except (OSError, ChildProcessError):
            pass

    def _resize_now(self, shell_id: str) -> None:
        with self._lock:
            want = self._sizes.get(shell_id)
            atts = [a for a in self._att.values() if a.shell_id == shell_id]
        if want is None:
            return
        cols, rows = want
        if self._applied.get(shell_id) != want:
            rec = self.registry.get_shell(shell_id)
            if rec is None:
                return
            self.host.resize(self.host.slug_of(rec.tmux_session), cols=cols, rows=rows)
            self._applied[shell_id] = want
        for att in atts:
            if (att.cols, att.rows) == want:
                continue
            try:
                _set_winsize(att.master, cols, rows)
            except OSError:
                continue
            att.cols, att.rows = cols, rows
            att.needs_repair = True
        self._wake.set()

    def _repair(self, att: _Attachment) -> None:
        """The repaint behind a truncated flush. Cleared BEFORE the capture
        so a truncation arriving during it re-arms the flag and gets its
        own repaint — the last one always lands after the last drop."""
        att.repair_queued = False
        att.needs_repair = False
        att.last_repair = time.monotonic()
        with self._lock:
            if att.key not in self._att:
                return
        try:
            text = self.host.capture(att.slug)
        except Exception:  # noqa: BLE001
            text = ""
        # The client answers this frame with `term.reset()`, which drops it
        # out of the alternate screen tmux believes it is in — so put it
        # back, clear, and paint the pane's text. `refresh-client` then
        # redraws through the pty right behind, carrying the cursor
        # position and attributes that a text dump cannot.
        att.client.try_send_bytes(
            frame(SHELL_REPAINT, att.shell_id, ALT_ENTER + _crlf(text)))
        att.repairs += 1
        try:
            self.host.redraw(HostStream(att.master, att.pid, att.tty))
        except Exception:  # noqa: BLE001
            pass

    # -- internals: the reader thread ----------------------------------------

    def _read_loop(self, att: _Attachment) -> None:
        """The only thread that touches the master fd, both directions. The
        wake pipe is what keeps keystroke latency off `SELECT_S`."""
        master = att.master
        while not att.stop:
            try:
                wlist = [master] if att.inbuf else []
                r, w, _x = select.select([master, att.wake_r], wlist, [], SELECT_S)
            except (OSError, ValueError):
                break
            if att.wake_r in r:
                try:
                    os.read(att.wake_r, 4096)
                except OSError:
                    pass
            if master in w:
                with att.lock:
                    chunk = bytes(att.inbuf[:8192])
                if chunk:
                    try:
                        n = os.write(master, chunk)
                    except BlockingIOError:
                        n = 0
                    except OSError:
                        break
                    if n:
                        with att.lock:
                            del att.inbuf[:n]
            if master in r:
                try:
                    data = os.read(master, READ_CHUNK)
                except BlockingIOError:
                    continue
                except OSError:
                    data = b""            # EIO on macOS: the slave is gone
                if not data:
                    break
                rang, att.bell_state = scan_bell(data, att.bell_state)
                if rang:
                    self._rang(att.shell_id)
                with att.lock:
                    att.out += data
                    if len(att.out) > MAX_BUFFER:
                        att.out[:] = _safe_tail(bytes(att.out), MAX_FLUSH)
                        att.truncated = True
                # Deliberately no `self._wake.set()` here: the pump is on a
                # clock, and a reader that could ring it would undo the
                # coalescing entirely (see `_pump_loop`).
        self._on_eof(att)

    def _rang(self, shell_id: str) -> None:
        """A bell in an attached shell: remember it and publish. Only the
        false -> true edge queues a refresh, so a program ringing in a loop
        does not flood the work thread."""
        with self._lock:
            fresh = shell_id not in self._bell
            self._bell.add(shell_id)
        if fresh:
            self._jobs.put(("refresh", False))

    def _on_eof(self, att: _Attachment) -> None:
        """The pty ended. That is either the shell exiting or something
        detaching our client, and the two look identical from here — so
        ask tmux which it was rather than guessing (§4, and §5's "dies
        while attached")."""
        if att.stop:
            return                        # a deliberate teardown, already handled
        taken = self._take(att.key)
        if taken is None:
            return
        self._jobs.put(("teardown", taken))
        self._jobs.put(("refresh", True))

    # -- internals: the pump --------------------------------------------------

    def _pump_loop(self) -> None:
        while not self._stopping:
            if self._att:
                # A display frame, and data arriving does NOT shorten it.
                # This was an Event the reader set on every read, which
                # collapsed the pump straight back into one frame per
                # read: measured, a `yes` flood through real tmux produced
                # 125,401 frames of ~10 bytes in 4.5 s. Paced, the same
                # flood is ~62 frames a second. The whole point of the
                # pump is that it is a clock, not a doorbell.
                time.sleep(PUMP_S)
            else:
                # Nothing attached: sleep long and let attach wake us.
                self._wake.wait(1.0)
                self._wake.clear()
            if self._stopping:
                return
            for att in self._snapshot():
                self._flush(att)
            self._maybe_poll()

    def _flush(self, att: _Attachment) -> None:
        with att.lock:
            data = bytes(att.out)
            att.out.clear()
            truncated = att.truncated
            att.truncated = False
        if len(data) > MAX_FLUSH:
            att.dropped += len(data) - MAX_FLUSH
            data = _safe_tail(data, MAX_FLUSH)
            truncated = True
        if data:
            if att.client.try_send_bytes(frame(SHELL_OUTPUT, att.shell_id, data)):
                att.send_fails = 0
            else:
                # A full outbound queue is a dropped chunk in a delta
                # stream, which nothing downstream can fix — so it takes
                # the same repair as a truncation (§1.4).
                att.send_fails += 1
                truncated = True
                if att.send_fails >= SEND_FAIL_LIMIT:
                    taken = self._take(att.key)
                    if taken is not None:
                        self._complain(
                            f"[shell] {att.shell_id}: browser stopped draining, "
                            f"detaching")
                        self._jobs.put(("teardown", taken))
                    return
        if truncated:
            att.needs_repair = True
        if (att.needs_repair and not att.repair_queued
                and time.monotonic() - att.last_repair >= REPAIR_MIN_S):
            att.repair_queued = True
            self._jobs.put(("repair", att))

    def _maybe_poll(self) -> None:
        now = time.monotonic()
        attached = self.attachment_count()
        if now - self._last_poll < (POLL_ATTACHED_S if attached else POLL_IDLE_S):
            return
        self._last_poll = now
        self._persist_input()
        if not attached and not self.registry.list_shells():
            return                        # nothing to be stale about
        self._jobs.put(("refresh", False))

    # -- internals: the slice -------------------------------------------------

    def _sweep_stopped(self, recs, by_name, mine) -> list:
        """End stopped shells nobody has looked at for `stopped_keep_s`, and
        keep the clock honest for the ones somebody is looking at.

        Fails closed: a shell is ended only if tmux reported its pane dead in
        THIS read, no vori pane has it, no outside client is attached, and
        both clocks are past the window. A running or lost shell is never
        touched here — lost ones wait for a reopen or `shell.dismiss_lost`."""
        now = self._now()
        keep = []
        for rec in recs:
            live = by_name.get(rec.tmux_session)
            shown = mine.get(rec.id, 0) > 0
            if shown and now - rec.last_shown_at >= INPUT_PERSIST_S:
                self.registry.touch_shown(rec.id, now)
            if (rec.state == shell_registry.STOPPED and live is not None
                    and live.dead and not shown and live.clients == 0
                    and now - max(rec.died_at, rec.last_shown_at) >= self.stopped_keep_s):
                self.host.kill(self.host.slug_of(rec.tmux_session))
                self.registry.remove_shell(rec.id)
                continue
            keep.append(rec)
        return keep

    @staticmethod
    def _live_state(s) -> str:
        if s is None:
            return shell_registry.LOST
        return shell_registry.STOPPED if s.dead else shell_registry.RUNNING

    def _refresh(self, *, reconcile: bool = False) -> None:
        """The slice is a projection (§4): `cmd`, `activity_at`, geometry
        and the live half of `status` come from `list-sessions`, the rest
        from the file. Published only when it actually changed, so a poll
        over an idle machine does not bump the version every five seconds."""
        sessions = self.host.list() if self.preflight.ok else []
        by_name = {s.name: s for s in sessions}
        recs = self.registry.list_shells()

        if not reconcile and self.preflight.ok:
            known = {r.tmux_session for r in recs}
            reconcile = any(
                self._live_state(by_name.get(r.tmux_session)) != r.state
                for r in recs
            ) or any(
                s.name.startswith(self.host.session_prefix) and s.name not in known
                for s in sessions
            )
        if reconcile and self.preflight.ok:
            self.registry.reconcile(sessions)
            recs = self.registry.list_shells()

        # Auto-title (side-navigation, unnamed shells): no extra tmux call —
        # `sessions` above is the same `list-sessions` this refresh already
        # paid for. A record with no live session (tmux unreachable, or the
        # session just went dead) keeps whatever title it last had rather
        # than being guessed at from nothing.
        for rec in recs:
            if rec.user_named:
                continue
            s = by_name.get(rec.tmux_session)
            if s is None:
                continue
            base = shell_registry.auto_title(s.cwd)
            if shell_registry.is_folder_name(base, rec.name):
                continue              # still its folder's name (or `api 2`): leave it
            want = shell_registry.unique_name(
                base, (r.name for r in recs if r.id != rec.id))
            if want != rec.name:
                self.registry.set_auto_name(rec.id, want)

        for rec in recs:
            s = by_name.get(rec.tmux_session)
            if s is not None and s.cwd and rec.state == shell_registry.RUNNING:
                self.registry.set_last_path(rec.id, s.cwd)

        mine: dict[str, int] = {}
        for _cid, sid in self._snapshot_keys():
            mine[sid] = mine.get(sid, 0) + 1

        if self.preflight.ok:
            recs = self._sweep_stopped(recs, by_name, mine)

        rows = []
        for rec in sorted(recs, key=lambda r: r.sort_key):
            s = by_name.get(rec.tmux_session)
            here = mine.get(rec.id, 0)
            # A list, not a flag: "vori is showing this" and "something
            # outside vori is looking at it" are two facts and the row can
            # carry both. `clients > here` is the only way to tell an
            # outside `tmux attach` from our own panes.
            who = []
            if here:
                who.append("vori")
            if s is not None and s.clients > here:
                who.append("external")
            running = rec.state == shell_registry.RUNNING and s is not None
            cmd = s.cmd if running else ""
            with self._lock:
                rang = rec.id in self._bell
            rows.append({
                "id": rec.id, "name": rec.name, "group": rec.group,
                "cwd": rec.cwd, "cmd": cmd, "status": rec.status,
                # The fields the surface reads (shell-redesign §4); `status`
                # stays for an older frontend, with dead = stopped or lost.
                "state": rec.state,
                "busy": running and shell_registry.is_busy(cmd),
                "exit_code": rec.exit_code,
                "attention": bool(s is not None and s.bell) or rang,
                "path": (s.cwd if s is not None and s.cwd else rec.cwd),
                "attached_by": who,
                "activity_at": s.activity if s else 0.0,
                "last_input_at": max(rec.last_input_at,
                                     self._last_input.get(rec.id, 0.0)),
                "cols": s.cols if s else 0, "rows": s.rows if s else 0,
                "sort_key": rec.sort_key,
            })
        groups = [
            {"id": g.id, "name": g.name, "kind": g.kind, "path": g.path,
             "sort_key": g.sort_key}
            for g in sorted(self.registry.list_groups(), key=lambda g: g.sort_key)
        ]
        p = self.preflight
        payload = {"shells": rows, "groups": groups,
                   "tmux": {"present": p.present, "version": p.version,
                            "ok": p.ok, "hint": p.hint}}
        if payload == self._published:
            return
        self._published = payload
        w = self._writer
        if w is not None:
            w.update(lambda d: d.update(**payload), kind="shells_changed")

    def _snapshot_keys(self) -> list:
        with self._lock:
            return list(self._att)
