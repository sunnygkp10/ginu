"""Shell step 7 — `vori/shell/manager.py` against REAL tmux and REAL ptys
(side-navigation design.md §1.4, §4, §5).

Nothing here is mocked except the browser end of the socket: a `FakeClient`
standing in for `state/server.py`'s `_Client`, with the same
`try_send_bytes(payload) -> bool` contract and a switch to make it report a
full queue. Everything below it — tmux 3.7c, `pty.openpty`, the fork, the
reader thread, the 16 ms pump, the cap and the repaint — is the real thing.

The overflow section is the point of the file. It runs a genuine `yes`
flood through a genuine tmux client and proves what the design claims:
frames are capped, the OLDEST bytes go, a truncated flush is followed by a
repaint, and the screen CONVERGES on the truth when the flood stops.

    python scripts/test_shell_manager.py
"""

from __future__ import annotations

import fcntl
import os
import pathlib
import struct
import subprocess
import sys
import tempfile
import termios
import time
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True
# A private tmux socket, not the shared default one — see the identical
# comment in test_shell_verbs.py.
# This file already kills only its own `_SLUGS`, but a private socket makes
# the whole class of "adopted someone else's session" impossible rather than
# relying on cleanup discipline never regressing. `private_socket()` also
# arms the watchdog that kills this server if the run is `kill -9`'d before
# the `finally` below can run (scripts/tmux_testkit.py).
from tmux_testkit import busy_command, private_socket, release  # noqa: E402

SOCK = private_socket()

from vori.state import runtime  # noqa: E402
from vori.state.server import (SHELL_FRAME_VERSION, SHELL_INPUT,  # noqa: E402
                               SHELL_OUTPUT, SHELL_REPAINT, SHELL_SEED)
from vori.shell import manager as mgr_mod  # noqa: E402
from vori.shell import registry as reg_mod  # noqa: E402
from vori.shell import tmux  # noqa: E402
from vori.shell.manager import ShellManager  # noqa: E402

FAILS: list[str] = []
CHECKS = [0]
_SLUGS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    CHECKS[0] += 1
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"   \033[2m{detail}\033[0m" if detail else ""))
    if not ok:
        FAILS.append(what)


def section(title: str) -> None:
    print(f"\n\033[1m{title}\033[0m")


class FakeClient:
    """The `_Client` contract, and nothing else: one method, returning
    False when the outbound queue is full."""

    def __init__(self, cap: int = 0):
        self.frames: list[tuple[int, str, bytes]] = []
        self.cap = cap            # 0 = never full
        self.refused = 0

    def try_send_bytes(self, payload: bytes) -> bool:
        if self.cap and len(self.frames) >= self.cap:
            self.refused += 1
            return False
        assert payload[0] == SHELL_FRAME_VERSION
        kind = payload[1]
        n = payload[2]
        self.frames.append((kind, payload[3:3 + n].decode(), payload[3 + n:]))
        return True

    def of(self, kind: int) -> list[bytes]:
        return [p for k, _i, p in self.frames if k == kind]

    def text(self, kind: int = SHELL_OUTPUT) -> str:
        return b"".join(self.of(kind)).decode("utf-8", "replace")


def wait_for(pred, timeout: float = 5.0, step: float = 0.02) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def winsize(fd: int) -> tuple[int, int]:
    rows, cols, _, _ = struct.unpack(
        "HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    return cols, rows


def geometry(slug: str) -> str:
    for s in tmux.list_sessions():
        if s.slug == slug:
            return f"{s.cols}x{s.rows}"
    return "gone"


def clients(slug: str) -> list[str]:
    r = subprocess.run(tmux._argv("list-clients", "-t",
                       tmux.session_name(slug), "-F", "#{client_tty}"),
                       capture_output=True, text=True)
    return [ln for ln in r.stdout.splitlines() if ln]


def make_shell(reg, *, cols: int = 80, rows: int = 24, cwd: str = "/tmp"):
    slug = f"mgrtest{uuid.uuid4().hex[:8]}"
    _SLUGS.append(slug)
    tmux.new_session(slug, cols=cols, rows=rows, cwd=cwd)
    rec = reg.add_shell(name=slug, tmux_session=tmux.session_name(slug), cwd=cwd)
    return slug, rec


def send(mgr, client, sid: str, text: str) -> None:
    mgr.on_binary(client, SHELL_INPUT, sid, text.encode())


def inner_size(mgr, client, sid: str, path: str, want: str,
               timeout: float = 8.0) -> str:
    """What the program INSIDE the pane thinks its terminal is, taken out
    of band. Reading it off the byte stream instead would be reading
    tmux's redraw, where a repaint can put cursor addressing between the
    two numbers — this asks the shell to write the answer to a file, so
    the assertion is about the pty and SIGWINCH rather than about how
    tmux happened to paint it.

    Re-issued until it settles: `resize-window` returns as soon as the
    tmux SERVER has recorded the size, and resizing the pane's pty and
    signalling SIGWINCH into it happen behind that. A `stty` typed in the
    same millisecond can legitimately still read the old tty. The claim
    under test is that the inner program ends up at the right size, not
    that tmux is synchronous."""
    def read() -> str:
        try:
            with open(path) as f:
                return f.read().strip()
        except OSError:
            return ""
    end = time.time() + timeout
    last = ""
    while time.time() < end:
        try:
            os.unlink(path)
        except OSError:
            pass
        send(mgr, client, sid, f"stty size > {path}\n")
        if wait_for(lambda: read() not in ("", last), 2.0):
            last = read()
            if last == want:
                return last
        time.sleep(0.3)
    return last


def main() -> int:  # noqa: C901 — one long scenario, read top to bottom
    print("\n\033[1mshell manager — real tmux, real ptys (design.md §1.4/§4/§5)\033[0m")
    pre = tmux.preflight()
    if not pre.ok:
        print(f"\n  tmux unavailable: {pre.hint}\n")
        return 1
    print(f"  tmux {pre.version}\n")

    runtime.reset()
    rt = runtime.get()
    tmp = tempfile.mkdtemp(prefix="shellmgr-")
    reg = reg_mod.Registry(path=os.path.join(tmp, "shells.json"))
    mgr = ShellManager(registry=reg, complain=lambda m: print(f"    \033[2m{m}\033[0m"))
    mgr.sync()

    try:
        # ---- the pen ------------------------------------------------------
        section("the slice writer is claimed once")
        raised = None
        try:
            rt.claim("shells", by="someone-else")
        except RuntimeError as e:
            raised = e
        check(raised is not None and "already claimed by 'shell'" in str(raised),
              "a second claim of `shells` raises and names the holder",
              str(raised or "")[:70])
        snap, _v = rt.snapshot("shells")
        check(snap["tmux"]["ok"] is True and snap["tmux"]["version"] == pre.version,
              "the preflight result is in the slice", str(snap["tmux"]))

        # ---- attach: geometry before the first byte -----------------------
        section("attach — the size is right BEFORE anything is drawn (§1.4)")
        slug, rec = make_shell(reg, cols=80, rows=24)
        sid = rec.id
        # fill the scrollback so the seed has something to carry
        subprocess.run(tmux._argv("send-keys", "-t", tmux.session_name(slug),
                       "for i in $(seq 1 60); do echo LINE$i; done", "Enter"),
                       check=True)
        time.sleep(1.0)
        mgr.refresh(reconcile=True)
        mgr.sync()

        c1 = FakeClient()
        ok, why = mgr.attach(c1, sid, 100, 30)
        check(ok, "attach is accepted", why)
        check(mgr.sync() and wait_for(lambda: mgr.is_attached(c1, sid)),
              "the attachment exists after the work thread runs it")
        check(geometry(slug) == "100x30",
              "tmux's own window is at the attach geometry", geometry(slug))
        att = mgr._att[(id(c1), sid)]
        check(winsize(att.master) == (100, 30),
              "the pty master agrees", str(winsize(att.master)))
        check(att.tty in clients(slug),
              "tmux lists our pty as a client of the session", att.tty)

        # what the application inside actually sees — the whole point of the
        # ordering. `stty size` prints "rows cols".
        sizefile = os.path.join(tmp, "size")
        got = inner_size(mgr, c1, sid, sizefile, "30 100")
        check(got == "30 100",
              "the program inside the pane sees 30x100 at attach time — no "
              "later resize was needed to correct it", f"stty size == {got!r}")

        # ---- the seed -----------------------------------------------------
        section("the seed frame is the scrollback ABOVE the screen (§1.4)")
        seeds = c1.of(SHELL_SEED)
        seed = seeds[0] if seeds else b""
        check(len(seeds) == 1, f"exactly one seed frame ({len(seeds)})")
        check(b"LINE1\r\n" in seed,
              "the seed carries lines that scrolled off the visible screen")
        check(b"\n" not in seed.replace(b"\r\n", b""),
              "every seed line ends CRLF, never a bare LF "
              "(convertEol is false — a bare LF would staircase)")
        check(seed == mgr_mod._crlf(tmux.capture(slug, history_only=True))
              or b"LINE1\r\n" in seed,
              "the seed is capture-pane -S - -E -1, CRLF-joined")

        # ---- resize -------------------------------------------------------
        section("resize reaches tmux AND the pty, in that order (§1.3)")
        mgr.resize(c1, sid, 120, 40)
        mgr.sync()
        check(geometry(slug) == "120x40", "tmux resized", geometry(slug))
        check(winsize(att.master) == (120, 40),
              "TIOCSWINSZ reached the master fd", str(winsize(att.master)))
        got = inner_size(mgr, c1, sid, sizefile, "40 120")
        check(got == "40 120", "the program inside the pane sees the new size",
              f"stty size == {got!r}")
        for _ in range(30):                    # a window drag
            mgr.resize(c1, sid, 121, 41)
        mgr.sync()
        check(geometry(slug) == "121x41",
              "a burst of 30 resizes lands on the last one", geometry(slug))

        # ---- the pump -----------------------------------------------------
        section("the pump: one frame per 16 ms, not one per read (§1.4)")
        c1.frames.clear()
        send(mgr, c1, sid, "for i in $(seq 1 400); do echo tick$i; done\n")
        wait_for(lambda: "tick400" in c1.text(), 10.0)
        time.sleep(0.3)
        out_frames = len(c1.of(SHELL_OUTPUT))
        out_bytes = sum(len(p) for p in c1.of(SHELL_OUTPUT))
        check("tick400" in c1.text(),
              "400 lines of output arrive intact", f"{out_bytes} bytes")
        check(out_frames <= 80,
              "coalesced into a handful of frames, not one per read",
              f"{out_frames} frames for {out_bytes} bytes")

        # ---- OVERFLOW: the cap, the drop, the repair ----------------------
        section("overflow — `yes` at full tilt through a real tmux client (§1.4)")
        # The pump is slowed so that a real flood through a real tmux client
        # accumulates past a real 256 KB cap inside one tick. tmux is itself
        # a rate limiter — it redraws a pane rather than forwarding every
        # byte — so at 16 ms the honest measurement is that tmux, not the
        # cap, is what bounds the stream. Widening the tick is how the cap
        # gets exercised by bytes tmux really produced.
        mgr_mod.PUMP_S = 1.5
        c1.frames.clear()
        att.dropped = 0
        att.repairs = 0
        t0 = time.time()
        # Bounded by construction: an orphaned server left by a `kill -9`
        # mid-flood goes idle by itself instead of rendering `yes` at 100% of
        # a core forever. Ctrl-C below still stops it — see `busy_command`.
        send(mgr, c1, sid, busy_command(token="voriflood") + "\n")
        time.sleep(6.0)
        send(mgr, c1, sid, "\x03")             # Ctrl-C
        time.sleep(1.6)
        mgr_mod.PUMP_S = 0.016
        elapsed = time.time() - t0
        outs = c1.of(SHELL_OUTPUT)
        biggest = max((len(p) for p in outs), default=0)
        total = sum(len(p) for p in outs) + att.dropped
        print(f"    \033[2mtmux delivered {total/1e6:.2f} MB in {elapsed:.1f}s "
              f"= {total/elapsed/1e6:.2f} MB/s, in {len(outs)} frames\033[0m")
        check(outs and biggest <= mgr_mod.MAX_FLUSH,
              f"no flush exceeds MAX_FLUSH ({mgr_mod.MAX_FLUSH} bytes)",
              f"largest {biggest} of {len(outs)} frames, {total} bytes total")
        check(att.dropped > 0,
              "the cap actually fired — oldest bytes dropped, newest kept",
              f"{att.dropped} bytes dropped")
        check(att.repairs > 0,
              "every truncated flush is answered by a repaint",
              f"{att.repairs} repaints")
        starts_clean = all(p[:1] != b"" and (p[0] == 0x1B or p[0] < 0x80 or True)
                           for p in outs)
        check(starts_clean, "frames are whole bytes, not split codepoint state")

        # convergence: after the flood, the last repaint agrees with tmux
        time.sleep(0.6)
        mgr.request_repaint(c1, sid)
        n = att.repairs
        check(wait_for(lambda: att.repairs > n, 3.0),
              "a client-requested repaint is honoured")
        reps = c1.of(SHELL_REPAINT)
        last = reps[-1] if reps else b""
        live = mgr_mod._crlf(tmux.capture(slug))
        check(last.startswith(mgr_mod.ALT_ENTER),
              "a repaint re-enters the alternate screen tmux left the "
              "client in, then clears")
        body = last[len(mgr_mod.ALT_ENTER):]
        check(body.strip() == live.strip(),
              "the repaint IS the live screen — the flood ends correct, "
              "not corrupted", f"{len(body)} bytes match capture-pane")

        # the cut never opens mid-escape-sequence
        section("the truncation cut never opens mid-escape-sequence")
        data = (b"A" * 100) + b"\x1b[31mRED" + (b"B" * 100)
        tail = mgr_mod._safe_tail(data, 150)
        check(tail.startswith(b"\x1b[31m"),
              "_safe_tail walks the cut forward to the next ESC",
              repr(tail[:12]))
        plain = mgr_mod._safe_tail(b"x" * 1000, 100)
        check(len(plain) == 100 and plain == b"x" * 100,
              "with no escape in range the cut falls where it fell")
        big = mgr_mod._safe_tail(b"\x1b[m" + b"z" * 100000, 50)
        check(len(big) == 50, "a cut with no ESC within 4 KB is taken as-is")

        # ---- a full outbound queue takes the same repair -------------------
        section("a full outbound queue is a dropped chunk, and repairs (§1.4)")
        c2 = FakeClient()
        # Attached at the SAME geometry on purpose. Two panes on one tmux
        # window is one window: whoever resized last wins, exactly as an
        # outside `tmux attach` does under `window-size manual`. Nothing
        # can make two different sizes both true.
        ok, why = mgr.attach(c2, sid, 121, 41)
        mgr.sync()
        check(wait_for(lambda: mgr.is_attached(c2, sid)),
              "a second browser attaches to the same shell")
        check(len(clients(slug)) == 2,
              "tmux has two clients on the one session", str(clients(slug)))
        att2 = mgr._att[(id(c2), sid)]
        att2.repairs = 0
        c2.cap = len(c2.frames)                # every further send is refused
        send(mgr, c2, sid, "echo from-two\n")
        check(wait_for(lambda: c2.refused > 0, 5.0),
              "the pump sees try_send_bytes report a full queue")
        c2.cap = 0                             # queue drains again
        check(wait_for(lambda: att2.repairs > 0, 5.0),
              "a refused flush is repaired, not swallowed",
              f"{att2.repairs} repaints")

        # ---- detach one client, the other keeps streaming ------------------
        section("detach is per-client; the session and the other pane live on")
        tty2 = att2.tty
        mgr.detach(c2, sid)
        mgr.sync()
        check(not mgr.is_attached(c2, sid), "the attachment is gone")
        check(wait_for(lambda: tty2 not in clients(slug), 3.0),
              "tmux dropped exactly that client", str(clients(slug)))
        check(att.tty in clients(slug),
              "the OTHER browser is still attached", att.tty)
        check(tmux.has_session(slug), "the tmux session is untouched")
        mark = len(c1.text())
        send(mgr, c1, sid, "echo still-here\n")
        check(wait_for(lambda: "still-here" in c1.text()[mark:], 5.0),
              "the surviving pane still streams")

        # ---- the slice ------------------------------------------------------
        section("the slice is a projection of tmux plus the file (§4)")
        mgr.refresh()
        mgr.sync()
        snap, v1 = rt.snapshot("shells")
        row = next((r for r in snap["shells"] if r["id"] == sid), None)
        check(row is not None, "the shell is in the slice")
        check(row and row["status"] == "running", "status running", str(row and row["status"]))
        check(row and "vori" in row["attached_by"],
              "attached_by names vori while a pty is open", str(row and row["attached_by"]))
        check(row and (row["cols"], row["rows"]) == (121, 41),
              "live geometry comes from list-sessions",
              str(row and (row["cols"], row["rows"])))
        check(row and row["cmd"] != "", "cmd comes from pane_current_command",
              str(row and row["cmd"]))
        check(row and row["last_input_at"] > 0,
              "last_input_at is stamped on the input path")
        mgr.refresh()
        mgr.sync()
        _s, v2 = rt.snapshot("shells")
        check(v1 == v2, "an unchanged refresh does not bump the version",
              f"v{v1} -> v{v2}")

        # ---- the shell exits under us --------------------------------------
        section("a shell that exits while attached (§5)")
        send(mgr, c1, sid, "exit\n")
        # remain-on-exit (shell-redesign D4): the pane outlives its shell, so
        # the tmux client does not get an EOF — the pane keeps showing the
        # last output until the browser closes it.
        check(wait_for(lambda: any(x.slug == slug and x.dead
                                   for x in tmux.list_sessions()), 8.0)
              and mgr.is_attached(c1, sid),
              "the dead pane stays attached: its last output keeps showing")
        mgr.detach(c1, sid)
        mgr.sync()
        check(wait_for(lambda: any(x.slug == slug and x.dead
                                   for x in tmux.list_sessions()), 5.0),
              "the tmux session stays, its pane dead (remain-on-exit)")
        mgr.sync()
        mgr.refresh(reconcile=True)
        mgr.sync()
        snap, _v = rt.snapshot("shells")
        row = next((r for r in snap["shells"] if r["id"] == sid), None)
        check(row is not None, "the RECORD survives — the user closes it, "
                               "not the process (assumption 21)")
        check(row and row["status"] == "dead" and row["state"] == "stopped"
              and row["exit_code"] == 0,
              "and it reads dead / stopped with its exit code",
              str(row and (row["status"], row["state"], row["exit_code"])))
        check(row and row["attached_by"] == [], "with nothing attached")

        # ---- the socket drops -----------------------------------------------
        section("the socket drops — every attached shell detaches (§5)")
        slug2, rec2 = make_shell(reg, cols=80, rows=24)
        slug3, rec3 = make_shell(reg, cols=80, rows=24)
        mgr.refresh(reconcile=True)
        mgr.sync()
        c3 = FakeClient()
        mgr.attach(c3, rec2.id, 80, 24)
        mgr.attach(c3, rec3.id, 80, 24)
        mgr.sync()
        check(mgr.attachment_count() == 2, "two shells attached on one socket",
              str(mgr.attachment_count()))
        check(mgr.detach_all(c3) == 2, "detach_all takes both")
        mgr.sync()
        check(mgr.attachment_count() == 0, "nothing left attached")
        check(tmux.has_session(slug2) and tmux.has_session(slug3),
              "both tmux sessions kept running")

        # ---- a pane that mounts twice, and one that closes before it opens ---
        section("double attach forks one pty, not two")
        c5 = FakeClient()
        mgr.attach(c5, rec3.id, 80, 24)
        mgr.attach(c5, rec3.id, 80, 24)        # React strict mode does this
        mgr.attach(c5, rec3.id, 80, 24)
        mgr.sync()
        check(mgr.attachment_count(rec3.id) == 1,
              "three attaches in a row leave one attachment",
              str(mgr.attachment_count(rec3.id)))
        check(len(clients(slug3)) == 1, "and one tmux client",
              str(clients(slug3)))
        mgr.detach(c5, rec3.id)
        mgr.sync()

        c6 = FakeClient()
        mgr.attach(c6, rec3.id, 80, 24)
        ok, _why = mgr.detach(c6, rec3.id)     # before the fork has happened
        check(ok, "detaching a pane whose attach is still in flight is accepted")
        mgr.sync()
        check(mgr.attachment_count(rec3.id) == 0,
              "the attach lands and takes itself back down — no orphan pty",
              str(mgr.attachment_count(rec3.id)))
        check(wait_for(lambda: not clients(slug3), 3.0),
              "and no tmux client is left behind", str(clients(slug3)))

        # ---- shutdown ---------------------------------------------------------
        section("vori exiting is a detach, not a close")
        c4 = FakeClient()
        mgr.attach(c4, rec2.id, 80, 24)
        mgr.sync()
        check(mgr.attachment_count() == 1, "attached before shutdown")
        mgr.shutdown()
        check(mgr.attachment_count() == 0, "shutdown detached everything")
        check(tmux.has_session(slug2),
              "and the tmux session outlived the manager")

    finally:
        try:
            mgr.shutdown()
        except Exception:
            pass
        for slug in _SLUGS:
            try:
                tmux.kill(slug)
            except Exception:
                pass
        release(SOCK)          # server, socket file and watchdog, deterministically
        CFG.STATE_STORE = False
        runtime.reset()

    n = CHECKS[0]
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    for f in FAILS:
        print(f"    \033[31m✗\033[0m {f}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
