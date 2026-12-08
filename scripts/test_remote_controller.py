#!/usr/bin/env python3
"""remote-build-plan.md remote/9: `/remote`, the `remote` verb, and duration
words.

Two things under test. First, `vori/remote/duration.py`'s parser: does it
read "20m"/"2h"/"90 minutes"/"two hours" (and the reordered "hours two"),
and does ruling 4's bound actually hold — no default, and outside 30
minutes-12 hours is refused rather than silently clamped? Second,
`vori/remote/controller.py`'s `RemoteController`: driven against an
in-process `FakeServer` (remote/4), does `open()` actually register a
session the fake server can see, does a second `open()` while one is live
refuse with the spec's posture (error out, never replace), and does
`off()` kill the credential server-side? Also: does a leading-zero passcode
(wire §2.1) survive the whole controller -> fake-server round trip intact,
not just inside `Pairing` itself.

A last, narrower check: does `controller.py` itself contain no printing or
logging primitive, the same static proof `test_remote_lifecycle.py` runs on
`lifecycle.py` — `OpenResult.pairing` is meant to leave this module only
through a caller that already knows to bypass the recorder (`session.py`'s
`_cmd_remote`, docs/decisions/0026); this module never gets a second chance
to leak it by printing it itself.

Run:  uv run scripts/test_remote_controller.py
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_remote_server import FakeServer  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.remote import enrol  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402
from vori.remote.duration import parse_duration  # noqa: E402
from vori.remote.lifecycle import RemoteLifecycle  # noqa: E402

GREEN, RED, DIM, BOLD, OFF = (
    "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m")


def ok(msg: str) -> None:
    print(f"  {GREEN}✓{OFF} {msg}")


def bad(fails: list, msg: str) -> None:
    fails.append(msg)
    print(f"  {RED}✗{OFF} {msg}")


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        ok(good)
    else:
        bad(fails, wrong)
    return cond


MIN_S, MAX_S = CFG.REMOTE_MIN_DURATION_S, CFG.REMOTE_MAX_DURATION_S


def test_duration_parser(fails: list) -> None:
    print(f"\n{BOLD}duration parser: syntax, both word-orders, ruling 4's bound{OFF}\n")

    valid = [
        ("45m", 2700), ("2h", 7200), ("90 minutes", 5400),
        ("two hours", 7200), ("hours two", 7200), ("30m", 1800),
        ("12h", 43200), ("1.5h", 5400), ("twelve hours", 43200),
    ]
    for text, want in valid:
        seconds, err = parse_duration(text, MIN_S, MAX_S)
        check(fails, err is None and seconds == want,
              f"{text!r} parses to {want}s",
              f"{text!r} parsed to (seconds={seconds!r}, err={err!r}), wanted {want}")

    for text in ("", "   "):
        seconds, err = parse_duration(text, MIN_S, MAX_S)
        check(fails, seconds is None and err is not None,
              f"bare/blank {text!r} is refused as usage, never a guessed default",
              f"{text!r} parsed to {seconds!r} instead of being refused")

    unparseable = ("nonsense", "20", "12h1m", "20 fortnights")
    for text in unparseable:
        seconds, err = parse_duration(text, MIN_S, MAX_S)
        check(fails, seconds is None and err is not None,
              f"{text!r} is refused as unparseable",
              f"{text!r} parsed to {seconds!r} instead of being refused")

    out_of_range = ("20m", "29m", "13h", "1000h")
    for text in out_of_range:
        seconds, err = parse_duration(text, MIN_S, MAX_S)
        ok_refused = check(
            fails, seconds is None and err is not None,
            f"{text!r} is refused as outside 30m-12h",
            f"{text!r} parsed to {seconds!r} instead of being refused")
        if ok_refused:
            check(fails, "settings override" in err.message,
                  f"{text!r}'s refusal names the settings-override escape "
                  f"hatch, not a bigger command-line number",
                  f"{text!r}'s refusal message was {err.message!r}")


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def _pair(base_url: str, token: str, passcode: str) -> tuple[int, dict]:
    """Raw HTTP, playing the phone's role — proves the fake server actually
    has the session the controller just opened."""
    data = json.dumps({"token": token, "passcode": passcode}).encode("utf-8")
    req = urllib.request.Request(
        base_url + "/api/pair", data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_controller_happy_path(fails: list) -> None:
    print(f"\n{BOLD}controller against a fake server: open, refuse, off{OFF}\n")
    SECRET = "controller-test-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        controller = RemoteController(base_url=srv.base_url, secret_path=secret_path)

        check(fails, controller.status() == "remote is off",
              "status() reads 'remote is off' before anything opens",
              f"status() read {controller.status()!r} before open()")

        result = controller.open(2700)  # 45 minutes
        check(fails, result.ok and result.pairing is not None,
              "open() succeeds and returns pairing material",
              f"open() returned {result!r}")
        check(fails, controller.status().startswith("remote is waiting — "),
              "status() reads 'remote is waiting — <remaining> left, "
              "expires <time>' once open",
              f"status() read {controller.status()!r} after open()")

        status, body = _pair(srv.base_url, result.pairing.token, result.pairing.passcode)
        check(fails, status == 200 and body.get("type") == "paired",
              "the fake server actually has the session — pairing with the "
              "returned token/passcode succeeds",
              f"pairing against the fake server got ({status}, {body})")

        second = controller.open(2700)
        check(fails, not second.ok,
              "a second open() while one is live is refused, not replaced "
              "(spec §4.3's posture)",
              f"a second open() while live returned {second!r}")
        check(fails, second.pairing is None,
              "the refused second open() carries no pairing material",
              f"the refused second open() still had pairing={second.pairing!r}")

        off_result = controller.off()
        check(fails, off_result.ok,
              "off() reports success",
              f"off() returned {off_result!r}")
        check(fails, controller.status() == "remote is off",
              "status() reads 'remote is off' again after off()",
              f"status() read {controller.status()!r} after off()")

        status, body = _pair(srv.base_url, result.pairing.token, result.pairing.passcode)
        check(fails, status == 403,
              "the credential is dead server-side after off() — the same "
              "token/passcode is refused",
              f"pairing after off() got ({status}, {body}) instead of a 403 refusal")

        controller.stop()
        controller.wait_stopped()


def test_status_reports_remaining_and_expiry(fails: list) -> None:
    """`remote status` said only
    "remote is connected" — no way to answer "how long have I got". Checked
    on a fake, controllable clock so the remaining-time arithmetic is exact,
    not just "some number came back"."""
    print(f"\n{BOLD}status() carries remaining time and absolute expiry{OFF}\n")
    SECRET = "status-test-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        clock_t = [1000.0]
        # A huge unclaimed timeout: this test drives the clock 10+ minutes
        # past open() with nobody pairing, and the default 120s unclaimed-QR
        # timeout (lifecycle.py) would end the session out from under it —
        # a real concern for that timeout, not for the remaining-time math
        # this test actually checks.
        lifecycle = RemoteLifecycle(unclaimed_timeout_s=999999.0)
        controller = RemoteController(
            base_url=srv.base_url, secret_path=secret_path,
            now=lambda: clock_t[0], lifecycle=lifecycle)

        check(fails, controller.status() == "remote is off",
              "status() is honest when closed, before anything opens",
              f"status() read {controller.status()!r}")

        result = controller.open(1800)  # 30 minutes
        check(fails, result.ok, "open() succeeds", f"open() returned {result!r}")

        status = controller.status()
        check(fails,
              status.startswith("remote is waiting — 30 minutes left, expires "),
              "status() reports the full 30 minutes remaining right after open()",
              f"status() read {status!r}")

        clock_t[0] += 600  # 10 minutes pass
        status = controller.status()
        check(fails,
              status.startswith("remote is waiting — 20 minutes left, expires "),
              "status() reflects elapsed time — 20 minutes left after 10 pass",
              f"status() read {status!r}")

        extend_result = controller.extend(3600)  # top up to a fresh hour
        check(fails, extend_result.ok, "extend() succeeds while WAITING",
              f"extend() failed: {extend_result.message}")
        status = controller.status()
        check(fails,
              status.startswith("remote is waiting — 1 hour left, expires "),
              "status() reflects the extended duration, reset from the "
              "moment extend() was called",
              f"status() read {status!r}")

        off_result = controller.off()
        check(fails, off_result.ok, "off() succeeds", f"off() returned {off_result!r}")
        check(fails, controller.status() == "remote is off",
              "status() is honest again once closed — no stale remaining "
              "time or expiry left dangling in the string",
              f"status() read {controller.status()!r}")

        controller.stop()
        controller.wait_stopped()


def test_extend_refuses_when_off(fails: list) -> None:
    """`extend()` is the top-up, not a way to sneak a fresh session past
    `open()`'s one-session refusal from the other direction — with nothing
    live, it refuses and names `open` as the way in."""
    print(f"\n{BOLD}extend() refuses when there is no session to top up{OFF}\n")
    SECRET = "extend-refusal-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        controller = RemoteController(base_url=srv.base_url, secret_path=secret_path)

        result = controller.extend(1800)
        check(fails, not result.ok,
              "extend() with nothing open is refused, not a silent no-op success",
              f"extend() with no session returned {result!r}")
        check(fails, controller.status() == "remote is off",
              "the refused extend() leaves status() at 'remote is off'",
              f"status() read {controller.status()!r} after a refused extend()")

        controller.stop()
        controller.wait_stopped()


def test_stale_server_session_is_taken_over(fails: list) -> None:
    """The live-hit bug: a killed vori never sends /end, the
    server holds the corpse, and every re-open from a fresh vori got a 409
    forever. The fix: the authenticated owner reads 409 as 'my own corpse',
    ends it explicitly (the server's stated wish, spec §4.3), and retries
    exactly once."""
    print(f"\n{BOLD}a stale server session is ended and replaced, not fatal{OFF}\n")
    SECRET = "controller-test-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)

        # the crash: controller A opens and then vanishes without /end
        dead = RemoteController(base_url=srv.base_url, secret_path=secret_path)
        first = dead.open(2700)
        check(fails, first.ok, "the doomed first session opens",
              f"first open returned {first!r}")
        dead_token = first.pairing.token
        dead_pass = first.pairing.passcode

        # a fresh vori (fresh lifecycle: locally OFF, server still holding)
        controller = RemoteController(base_url=srv.base_url,
                                      secret_path=secret_path)
        result = controller.open(2700)
        check(fails, result.ok and result.pairing is not None,
              "a fresh open() against a stale server session succeeds — "
              "end-then-retry, not a 409 wall",
              f"open() against the stale session returned {result!r}")

        # the corpse is genuinely gone: its token pairs nowhere
        status, body = _pair(srv.base_url, dead_token, dead_pass)
        check(fails, status == 403,
              "the stale session's token is dead after the takeover",
              f"stale token pairing got ({status}, {body})")

        # and the new session is real
        status, body = _pair(srv.base_url, result.pairing.token,
                             result.pairing.passcode)
        check(fails, status == 200 and body.get("type") == "paired",
              "the replacement session pairs normally",
              f"pairing the new session got ({status}, {body})")

        controller.off()
        controller.stop()
        controller.wait_stopped()
        dead.stop()
        dead.wait_stopped()


def test_leading_zero_passcode_survives_the_controller(fails: list) -> None:
    """`test_remote_lifecycle.py` proves the leading zero survives inside
    `Pairing` itself (wire §2.1: the passcode is a 6-digit STRING). This
    proves it survives the whole trip remote/9 adds on top: controller ->
    `OpenResult.pairing` -> the fake server's own pairing check -> the exact
    string a phone would type back — never coerced through an int anywhere
    on the way."""
    print(f"\n{BOLD}a leading-zero passcode survives end to end{OFF}\n")
    SECRET = "leading-zero-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        lifecycle = RemoteLifecycle(passcode_source=lambda: 213)
        controller = RemoteController(
            base_url=srv.base_url, secret_path=secret_path, lifecycle=lifecycle)

        result = controller.open(2700)
        check(fails, result.ok and result.pairing is not None
              and result.pairing.passcode == "000213",
              "open() hands back the passcode with its leading zero intact",
              f"open() with passcode_source=213 returned pairing="
              f"{result.pairing!r}")

        status, body = _pair(srv.base_url, result.pairing.token, "000213")
        check(fails, status == 200 and body.get("type") == "paired",
              "the fake server accepts the exact leading-zero string back",
              f"pairing with '000213' got ({status}, {body})")

        controller.stop()
        controller.wait_stopped()


def test_setup_failures_are_values(fails: list) -> None:
    print(f"\n{BOLD}setup failures never reach the caller as an exception{OFF}\n")

    unconfigured = RemoteController(base_url="", secret_path="/dev/null")
    result = unconfigured.open(2700)
    check(fails, not result.ok and "REMOTE_URL" in result.message,
          "an empty REMOTE_URL refuses open() with a clear reason",
          f"an unconfigured controller's open() returned {result!r}")
    unconfigured.stop()

    with tempfile.TemporaryDirectory() as td:
        # A missing secret file no longer surfaces the ADR-0006 copy
        # instruction — it tries the
        # enrolment client (vori/remote/enrol.py) first, and a machine with
        # no account session gets the sign-in refusal instead.
        with mock.patch.object(enrol, "read_session", lambda: None):
            no_secret = RemoteController(
                base_url="http://127.0.0.1:1",
                secret_path=os.path.join(td, "does-not-exist"))
            result = no_secret.open(2700)
            check(fails, not result.ok and result.message == enrol.SIGN_IN_MESSAGE,
                  "a missing secret file with no account session refuses "
                  "open() with the sign-in sentence, not a file path or a "
                  "traceback",
                  f"a signed-out controller with no secret file's open() "
                  f"returned {result!r}")
            no_secret.stop()

    with tempfile.TemporaryDirectory() as td:
        unreadable = os.path.join(td, "remote-secret")
        with open(unreadable, "w") as fh:
            fh.write("whatever")
        os.chmod(unreadable, stat.S_IRUSR | stat.S_IWUSR | stat.S_IROTH)
        bad_secret = RemoteController(
            base_url="http://127.0.0.1:1", secret_path=unreadable)
        result = bad_secret.open(2700)
        check(fails, not result.ok and "readable outside its owner" in result.message,
              "a secret file with loose permissions refuses open() with a "
              "clear reason, not a traceback, and never reaches enrolment",
              f"a controller with an unsafe secret file's open() returned "
              f"{result!r}")
        bad_secret.stop()


def test_unexpected_failure_sheds_to_a_value(fails: list) -> None:
    """"The rule that overrides everything": a failure nobody anticipated —
    here, the lifecycle itself misbehaving — still comes back as an
    `OpenResult`, not an exception blown past the thread boundary onto
    whatever thread called `open()`."""
    print(f"\n{BOLD}an unexpected exception still sheds to local{OFF}\n")

    class ExplodingLifecycle:
        def open(self, now, duration_seconds):
            raise RuntimeError("boom")

    with tempfile.TemporaryDirectory() as td:
        secret_path = _write_secret(td, "whatever")
        controller = RemoteController(
            base_url="http://127.0.0.1:1", secret_path=secret_path,
            lifecycle=ExplodingLifecycle())
        result = controller.open(2700)
        check(fails, not result.ok and "boom" in result.message,
              "an exception raised deep inside open() still comes back as "
              "OpenResult(ok=False, ...), never a raised exception",
              f"open() over an exploding lifecycle returned {result!r}")
        controller.stop()
        controller.wait_stopped()


class FakeProc:
    """Stands in for the caffeinate child: records lifetime, never sleeps
    anything."""

    def __init__(self) -> None:
        self.terminated = False

    def poll(self):
        return 1 if self.terminated else None

    def terminate(self) -> None:
        self.terminated = True


def _child_process_keep(spawn):
    """A KeepAwake that babysits a child process, with `spawn` injected.

    `WakeLock(spawn=...)` only has an effect on whichever implementation the
    host selects -- `caffeinate` on a Mac. A Linux box without systemd-inhibit
    selects none, nothing is ever spawned, and a test about the child process
    reads an empty list. The refcounting under test is the same on every
    host, so the child-process implementation is named rather than inherited."""
    from vori.platform.darwin import keepawake as _ka
    return _ka.build().with_spawn(spawn)


def test_wakelock(fails: list) -> None:
    """remote/10, rescoped by the unattended-run design:
    one refcounted assertion, held while any reason is, child respawned if
    it died out from under us."""
    print(f"\n{BOLD}the wake assertion: refcounted, crash-tolerant{OFF}\n")
    from vori.wakelock import WakeLock

    spawned: list[FakeProc] = []

    def spawn() -> FakeProc:
        p = FakeProc()
        spawned.append(p)
        return p

    lock = WakeLock(keep=_child_process_keep(spawn))
    check(fails, not lock.held and not spawned,
          "nothing held, nothing spawned",
          f"a fresh WakeLock already held {lock.reasons()} / spawned {len(spawned)}")

    lock.acquire("voice session")
    lock.acquire("background tasks")
    check(fails, lock.held and len(spawned) == 1,
          "two reasons share one caffeinate child",
          f"two acquires spawned {len(spawned)} children")

    lock.release("voice session")
    check(fails, lock.held and not spawned[0].terminated,
          "dropping one reason keeps the child alive",
          "the child died while a reason was still held")

    lock.release("background tasks")
    check(fails, not lock.held and spawned[0].terminated,
          "dropping the last reason kills the child",
          f"after the last release: held={lock.held}, "
          f"terminated={spawned[0].terminated}")

    lock.acquire("remote session")
    spawned[-1].terminated = True     # the child dies out from under us
    lock.acquire("remote session")    # the re-acquire path the plan names
    check(fails, len(spawned) == 3 and spawned[-1].poll() is None,
          "a re-acquire respawns a dead child",
          f"re-acquire over a dead child left {len(spawned)} spawns, "
          f"last poll={spawned[-1].poll()!r}")
    lock.stop()
    check(fails, not lock.held and spawned[-1].terminated,
          "stop() drops everything",
          f"stop() left held={lock.held}")


def test_controller_holds_the_wakelock(fails: list) -> None:
    """The controller is one *caller* of the shared lock: acquired on a
    successful open, released on off and on stop, never held across a
    refused open."""
    print(f"\n{BOLD}the controller holds the assertion for the session's life{OFF}\n")
    from vori.wakelock import WakeLock

    SECRET = "wakelock-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        lock = WakeLock(keep=_child_process_keep(FakeProc))
        controller = RemoteController(
            base_url=srv.base_url, secret_path=secret_path, wakelock=lock)

        check(fails, not lock.held,
              "no session, no assertion",
              f"a fresh controller already held {lock.reasons()}")
        controller.open(2700)
        check(fails, "remote session" in lock.reasons(),
              "open() acquires the 'remote session' reason",
              f"after open() the lock held {lock.reasons()}")
        controller.off()
        check(fails, not lock.held,
              "off() releases it",
              f"after off() the lock still held {lock.reasons()}")

        # A refused open (nothing actually opened) must not take the lock.
        controller.open(2700)
        controller.open(2700)     # refused: already live
        check(fails, lock.reasons() == frozenset({"remote session"}),
              "a refused second open() neither doubles nor drops the reason",
              f"after a refused open the lock held {lock.reasons()}")
        controller.stop()
        controller.wait_stopped()
        check(fails, not lock.held,
              "stop() releases whatever was held",
              f"after stop() the lock still held {lock.reasons()}")


def test_controller_never_prints_or_logs(fails: list) -> None:
    print(f"\n{BOLD}controller.py contains no printing/logging primitive{OFF}\n")
    src = Path(__file__).resolve().parent.parent / "vori" / "remote" / "controller.py"
    text = src.read_text()
    banned = ["print(", "logging.", "ui.event", ".write("]
    hits = [b for b in banned if b in text]
    check(fails, not hits,
          "controller.py contains no logging/printing primitive of its own",
          f"controller.py contains {hits} — a path for the pairing "
          f"material to reach disk from inside this module")


def test_bulk_stuck_respects_backlog_chunks(fails: list) -> None:
    """remote-state-transport design §9.3, build L10: `MacPeer.chunks` —
    the same number the controller's own `peer_backlog` row logs every
    second — is the stuck-bulk detector's fourth clause. SCTP still
    holding chunks for this peer is proof the association is draining,
    not wedged: every one of the 24th's `bulk_stuck` rows fired with
    chunks in the hundreds, and this is the guard that stops that firing
    on a busy stream again.

    `PeerSender` is exercised directly (as `test_remote_sender.py`'s own
    T13 tests do) rather than through a real `RemoteController`/aiortc
    peer — the thing under test is `_check_stuck`'s clause ordering, which
    is decided synchronously against a fake clock, and nothing about ICE
    or a real SCTP association would make that proof any more honest."""
    print(f"\n{BOLD}the stuck-bulk detector stands down while SCTP has chunks queued{OFF}\n")
    from vori.remote.sender import PeerSender

    class Clock:
        def __init__(self) -> None:
            self.t = 1000.0

        def __call__(self) -> float:
            return self.t

    clock = Clock()
    timers: list[tuple[float, object]] = []
    bulk: list[dict] = []

    def send_bulk(frame: dict) -> bool:
        bulk.append(frame)
        return True             # list.append() returns None — _emit reads
                                 # a falsy send as "channel gone" otherwise

    def schedule(delay: float, fn) -> None:
        timers.append((clock.t + delay, fn))

    def tick(dt: float) -> None:
        clock.t += dt
        due = [t for t in timers if t[0] <= clock.t]
        timers[:] = [t for t in timers if t[0] > clock.t]
        for _, fn in due:
            fn()

    reopened: list = []
    chunks_now = [500]      # SCTP is busy: hundreds of chunks still queued
    sender = PeerSender(
        send_bulk=send_bulk, schedule=schedule, clock=clock,
        # buffered() pinned non-zero, same reason test_remote_sender.py's
        # T13 tests pin it: a real stuck channel never reports
        # bufferedAmount==0, and without pinning it the interim T7 ack
        # fallback would fake progress every REMOTE_BULK_DRAIN_S and
        # `inflight` would never actually read stuck.
        buffered=lambda: 999_999, ctl_alive=lambda: True,
        reopen=lambda: reopened.append(True),
        chunks=lambda: chunks_now[0])

    stuck_frame = {"type": "patch", "slice": "agents", "version": 0,
                   "data": {"agents": {"t": "s" * 60_000}}}
    sender.submit(dict(stuck_frame, version=0))
    sender.submit(dict(stuck_frame, version=1))   # stays queued, blocked by the window

    step = CFG.REMOTE_BULK_DRAIN_S + 0.1
    elapsed = 0.0
    while elapsed < CFG.REMOTE_BULK_STUCK_S + 3.0:
        tick(step)
        elapsed += step
    check(fails, reopened == [],
          "inflight stuck + bulk queued + live ctl pings + chunks still "
          "queued → no bulk_stuck, past the same deadline that would "
          "otherwise fire it",
          f"the detector fired with chunks={chunks_now[0]} still queued "
          f"(reopened={reopened!r})")

    chunks_now[0] = 0       # SCTP has actually drained: now it IS stuck
    elapsed = 0.0
    while elapsed < CFG.REMOTE_BULK_STUCK_S + 3.0 and not reopened:
        tick(step)
        elapsed += step
    check(fails, reopened == [True],
          "…and the same wedged stream is caught once chunks read zero",
          f"reopened={reopened!r} after chunks drained to 0")


SECRET = "stop-test-secret"


class _FakeRelayClient:
    """Stands in for RemoteClient: counts end_session() and can fail or hang."""

    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.ended = 0
        self.release = threading.Event()

    def end_session(self):
        self.ended += 1
        if self.mode == "raise":
            raise RuntimeError("relay exploded")
        if self.mode == "hang":
            self.release.wait(30.0)
        return None


def _live_controller(srv, td):
    controller = RemoteController(
        base_url=srv.base_url, secret_path=_write_secret(td, SECRET))
    result = controller.open(2700)
    assert result.ok, result
    return controller


def test_stop_ends_the_session(fails: list) -> None:
    """T12: stop() tells the relay the session is over — once, bounded, and
    never at the cost of hanging or raising out of shutdown."""
    print(f"\n{BOLD}stop() ends the relay session{OFF}")
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        c = _live_controller(srv, td)
        fake = _FakeRelayClient()
        c._client = fake
        c.stop()
        c.wait_stopped()
        check(fails, fake.ended == 1,
              "stop() on a live session calls end_session() exactly once",
              f"end_session() was called {fake.ended} times")

        idle = RemoteController(
            base_url=srv.base_url, secret_path=_write_secret(td, SECRET))
        idle_fake = _FakeRelayClient()
        idle._client = idle_fake
        idle.stop()
        check(fails, idle_fake.ended == 0,
              "stop() with no session makes no relay call",
              f"an idle stop() called end_session() {idle_fake.ended} times")

    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        c = _live_controller(srv, td)
        fake = _FakeRelayClient("raise")
        c._client = fake
        try:
            with mock.patch("vori.remote.controller.log.event") as ev:
                c.stop()
            raised = None
        except Exception as e:  # noqa: BLE001
            raised = e
            ev = None
        c.wait_stopped()
        check(fails, raised is None and fake.ended == 1,
              "a raising end_session() does not escape stop()",
              f"stop() raised {raised!r} (calls={fake.ended})")
        check(fails, ev is not None and any(
                  k.kwargs.get("step") == "stop_end_session"
                  for k in ev.call_args_list),
              "…and the failure is logged, not swallowed silently",
              "no stop_end_session log row after a raising end_session()")

    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        c = _live_controller(srv, td)
        fake = _FakeRelayClient("hang")
        c._client = fake
        c._STOP_END_TIMEOUT_S = 0.3
        t0 = time.monotonic()
        c.stop()
        took = time.monotonic() - t0
        fake.release.set()
        c.wait_stopped()
        check(fails, took < 2.0,
              f"a hanging end_session() is abandoned at its timeout "
              f"(stop() took {took:.2f}s)",
              f"stop() blocked {took:.2f}s on a hanging end_session()")


def main() -> int:
    fails: list = []
    test_duration_parser(fails)
    test_controller_happy_path(fails)
    test_status_reports_remaining_and_expiry(fails)
    test_extend_refuses_when_off(fails)
    test_stale_server_session_is_taken_over(fails)
    test_leading_zero_passcode_survives_the_controller(fails)
    test_setup_failures_are_values(fails)
    test_unexpected_failure_sheds_to_a_value(fails)
    test_wakelock(fails)
    test_controller_holds_the_wakelock(fails)
    test_controller_never_prints_or_logs(fails)
    test_bulk_stuck_respects_backlog_chunks(fails)
    test_stop_ends_the_session(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}duration and the controller both hold ruling 4's line{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
