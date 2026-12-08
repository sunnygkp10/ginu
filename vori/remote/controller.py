"""The Mac's remote-control surface: `/remote`, and the `remote` verb.

remote-build-plan.md remote/9: wires remote/5's signalling client and
remote/6's lifecycle machine into something a command can actually drive.
No WebRTC yet (remote/12+) — `open()` registers the session with the server
and hands back the pairing material to show; a phone cannot complete a
connection until remote/13 lands the peer.

"The rule that overrides everything" (remote-build-plan.md) says remote
code never runs on the prompt thread. `open()`/`off()` are called from
exactly that thread (a typed `/remote`, or the `remote` verb off the
model's shell tool), so the actual work — the blocking HTTP call, the
lifecycle mutation — is submitted to this controller's own one-worker
thread and the caller blocks on the *result*, never runs the work itself.
That is also why the lifecycle object is only ever touched from that one
thread: nothing here needs a lock, because nothing but the executor's
single worker ever mutates it.

Ruling 3 (remote-build-plan.md, "Rulings") is absolute: "the pairing token
must never reach any log file." `open()`'s success case is the only place
in this module that ever produces the token or passcode, and it hands them
back only inside `OpenResult.pairing` — a field its own docstring calls out
as display-only. `OpenResult.message` is deliberately a *different* string,
safe to speak, log, or hand to the model over the `remote` verb (whose
reply becomes text in a conversation with an LLM — not a log file by any of
the plan's named examples, but exactly the kind of place a secret must
never land either). See docs/decisions/0026 for why the split exists.
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from .. import clock
from ..config import CFG, RemoteSecretError, load_remote_secret
from . import enrol, log
from .client import RemoteClient, RemoteClientError
from .duration import format_duration
from .lifecycle import (
    Pairing, RemoteLifecycle, SessionAlreadyActive, State, Window,
)


@dataclass(frozen=True)
class OpenResult:
    ok: bool
    # Always safe to speak, print through the normal event path, or send
    # back over the `remote` verb to the model. Never the token or passcode.
    message: str
    # Set only on success. Display-only — see the module docstring.
    pairing: Pairing | None = None


@dataclass(frozen=True)
class RemoteState:
    """Everything this process believes about one remote session, read once.

    There is exactly one of these per question and it is `snapshot()`'s to
    build: `status()` renders it, `_off()` acts on it, and neither is
    allowed a second opinion. The split this closes was not subtle once you
    looked — the window's bookkeeping was read raw by one verb and after a
    transition by the other, so the same field gave "dropped, 54 minutes
    left" to `remote status` and "already off" to `remote off` in the same
    minute, and neither was lying about the thing it had asked.

    `live` is deliberately the union, not the window: **if any half still
    holds something, a session exists.** A window that has ended while the
    peer object, or the wake assertion, is still in hand is not "off" — it
    is a session that still owes a teardown, and `off` is the verb that owes
    it.
    """

    window: Window
    peer_attached: bool
    wake_held: bool
    loop_running: bool

    @property
    def state(self) -> State:
        """The window's state with time applied — the same value `status()`
        prints and `off()` acts on. Never the raw field."""
        return self.window.state

    @property
    def live(self) -> bool:
        return bool(self.window.live or self.peer_attached or self.wake_held)


def _over_cap_phrase(err: RemoteClientError, asked_s: int) -> str:
    """`max_session_seconds`, said as a person would: what the relay allows,
    against what was asked. An older relay sends the bare code without the
    ceiling, and then only the fact of the ceiling can be said."""
    cap = err.max_session_seconds
    if cap is None:
        return (f"{format_duration(asked_s)} is longer than the relay allows "
                f"for one session")
    return (f"the relay allows at most {format_duration(cap)} per session "
            f"(asked for {format_duration(asked_s)})")


def _reregister_may_retry(err: RemoteClientError) -> bool:
    """Is a refused re-register worth asking again in 30 s? Only when the
    relay never answered, answered with a 5xx, or said 429 — a rate or
    capacity limit that lifts by itself. Every other answer is final."""
    status = err.status
    return status is None or status == 429 or status >= 500


class RemoteController:
    """One session's worth of open/off/status, for the life of the process.

    Constructed once behind `CFG.REMOTE`; `stop()` at shutdown, the same
    start/stop shape as the janitor and the device watcher.
    """

    # The reason string this controller holds the shared wake assertion
    # under (vori/wakelock.py). remote/10: the session owns the lock; a
    # remote session is one reason among several to stay awake.
    _WAKE_REASON = "remote session"

    # How often `_reregister` may talk to a server that has forgotten this
    # session. The offer poll runs every 2 s and every one of those polls
    # fails the same way, so without a floor a forgotten session would turn
    # into a `/api/session/open` every two seconds for the rest of its
    # window. Half a minute is the same order as the ICE consent freshness
    # the rest of this file waits out; nothing here is urgent, because the
    # window is not going anywhere.
    _REREGISTER_INTERVAL_S = 30.0

    # The longest `stop()` waits on the relay's `/api/session/end`. Shutdown
    # must never hang on the network (a wedged teardown is the known trap:
    # off says already-off, open says still-ending), so the call runs on a
    # daemon thread and is abandoned at this bound.
    _STOP_END_TIMEOUT_S = 2.0

    def __init__(self, *, base_url: str, secret_path: str,
                 now=clock.now,
                 lifecycle: RemoteLifecycle | None = None,
                 wakelock=None,
                 offer_poll_s: float | None = None,
                 duration_tick_s: float | None = None,
                 preflight: Callable[[], str | None] | None = None) -> None:
        # Injectable for the same reason `now` is (lifecycle.py's own
        # docstring): a test that wants a specific passcode, or a specific
        # token, should not have to monkeypatch `secrets`.
        self._lifecycle = lifecycle if lifecycle is not None else RemoteLifecycle()
        self._now = now
        self._base_url = base_url.rstrip("/")
        self._secret_path = secret_path
        self._setup_error: str | None = None
        self._client: RemoteClient | None = None
        if not self._base_url:
            self._setup_error = "REMOTE_URL isn't set — nothing to register with"
        elif os.path.exists(os.path.expanduser(secret_path)):
            try:
                secret = load_remote_secret(secret_path)
            except RemoteSecretError as e:
                self._setup_error = str(e)
            else:
                self._client = RemoteClient(self._base_url, secret)
        # else: no secret file yet. Construction stays the one quiet,
        # network-free line the module docstring promises (config.py's own
        # comment: "NOTHING contacts the server until /remote actually opens
        # a session") — `_open` is where the enrolment client (design.md
        # §11) gets its one chance to mint the file, the first time a
        # session is actually asked to open.
        self._wakelock = wakelock
        # selftest.preflight, bound to its cache: proves the native DTLS
        # stack in a child process before the first open, because a crash
        # in it on this thread is a crash of the whole session (the Surface).
        # None (every test) skips it.
        self._preflight = preflight
        self._executor = ThreadPoolExecutor(max_workers=1,
                                             thread_name_prefix="remote")

        # -- the remote thread (remote/13) --------------------------------
        # One dedicated thread carrying an asyncio loop for the WebRTC and
        # signalling stack — "the rule that overrides everything": remote
        # code never runs on a voice-loop thread. Started lazily on the
        # first successful open; the loop outlives sessions, its tasks
        # don't.
        self._offer_poll_s = (offer_poll_s if offer_poll_s is not None
                              else CFG.REMOTE_OFFER_POLL_S)
        self._protocol_version = CFG.REMOTE_PROTOCOL_VERSION
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None
        self._loop_ready = threading.Event()
        # The live peer, if any. Written only on the loop thread; read
        # elsewhere the same tolerate-one-repaint-of-staleness way every
        # other cheap read here is.
        self._peer: Any = None
        self._session_task: Any = None      # concurrent.futures.Future
        # Wakes the session loop out of its poll sleep early — an `/remote
        # off` shouldn't wait out the tail of a 2 s cadence to take effect.
        self._kick: asyncio.Event | None = None
        # When `_reregister` last asked the server to take this session
        # back; None until it has had to. Loop-thread only.
        self._reregistered_at: float | None = None
        # relay design §5.5: the last generation and health this process
        # has seen, from the offer poll's own response — never a second
        # request. Loop-thread-written; read elsewhere the same
        # tolerate-one-repaint-of-staleness way every other cheap read
        # here is. None until the first successful poll (or forever, on
        # an older relay that predates the fields).
        self._relay_generation: str | None = None
        self._relay_health: dict | None = None
        # The Mac's own view of RTP loss on the audio leg (remote audio
        # starvation analysis B2), refreshed by `_refresh_rtp_loss` and
        # read back into the next `peer_backlog` row. Loop-thread only,
        # same tolerate-one-tick-of-staleness rule as `_relay_health`.
        self._rtp_loss: dict = {}
        self._rtp_loss_pending = False
        #: The previous tick's cumulative `packets_sent`/`packets_lost`
        #: (remote-state-transport design §3.4, build L8) — what
        #: `_note_rtp_delta` diffs the next fetch against to get
        #: Δpackets_lost/Δpackets_sent for THIS tick, the loss loop's
        #: primary input. Loop-thread only, same as `_rtp_loss` above.
        self._rtp_loss_prev: dict = {}

        # Hooks, all optional, wired by the session (remote/16/17/20) —
        # called on the remote thread, so implementations enqueue rather
        # than work. `debug` is the module's one mouth: this file still
        # contains no printing/logging primitive of its own (ruling 3's
        # static check), and the default stays silent.
        # -- session/control state (remote/17) ----------------------------
        # The Mac's mute truth, read at burst time and never cached — the
        # session wires this to its MIC gate, because the phone's button is
        # a mic button (modeone). Default False so a controller wired
        # without a session (tests) still bursts sanely.
        self.mute_state: Callable[[], bool] = lambda: False
        # (state/26, ruling R1: the write-only phone_speaker_muted flag that
        # lived here was deleted — the phone's toggle now flips the real
        # output gate on Mouth, one mute machine for output.)
        self._duration_tick_s = (duration_tick_s if duration_tick_s is not None
                                 else CFG.REMOTE_DURATION_TICK_S)
        self._duration_sent_at: float | None = None

        # -- the frame painter (remote/20) --------------------------------
        # `views` is one RemoteViews per remote session, created lazily by
        # `views_factory` (session wiring) the first time a display-capable
        # phone connects, and kept across drops/re-pairs so scroll
        # positions survive a walk through a tunnel. `panels_provider`
        # supplies the live `[(label, tail)]` list the views reconcile
        # against just before every paint.
        self.views: Any = None
        self.views_factory: Callable[[], Any] | None = None
        self.panels_provider: Callable[[], list] | None = None
        self._frame_dirty: asyncio.Event | None = None
        # The event-driven-with-a-cap rule (wire §4.1 / ui.py's "animation,
        # not instrumentation"): new content marks dirty, the painter
        # repaints the showing view at most this often, and an unchanged
        # screen is never repainted by a timer.
        self._frame_min_interval_s = 0.25

        self.debug: Callable[[str], None] = lambda line: None
        # Called after a peer is constructed and before it answers — the
        # one window in which outbound tracks can still join the SDP
        # (remote/14: the sink track attaches here).
        self.on_peer_built: Callable[[Any], None] = lambda peer: None
        # remote-web-ui R1: the state server a state-dialect peer hands its
        # messages to (session wiring, same shape as views_factory). None
        # means no such server exists; with REMOTE_STATE_CLIENT on that is
        # a configuration error the debug line names, never a silent
        # fallback to the frame dialect.
        self.state_server: Any | None = None
        self.on_peer_connected: Callable[[Any], None] = lambda peer: None
        self.on_peer_closed: Callable[[Any], None] = lambda peer: None
        # Once per session-loop tick while a peer is attached. This
        # controller stays audio-blind — it does not know what a microphone
        # is — but it owns the only clock that runs for the whole life of a
        # peer, and the session needs one to ask "is this phone actually
        # audible" on a cadence rather than once at connect time. Guarded at
        # the call site like every other hook: a session that raises in here
        # must not take the session loop down with it.
        self.on_peer_tick: Callable[[Any], None] = lambda peer: None
        self.on_session_end: Callable[[str], None] = lambda reason: None
        # `/remote extend` pushes `expires_at` out but changes no lifecycle
        # state a peer hook would fire on — without this, the session slice's
        # `remaining_s` stayed frozen at whatever the last connect/drop
        # computed, however many minutes an extend just added.
        self.on_extended: Callable[[], None] = lambda: None
        # `_reregister` fires this on success, and only on success: the
        # relay just forgot the session, which means any paired phone is
        # holding a credential the relay will refuse forever. There is
        # nothing this controller can do about the phone directly — the
        # session is told instead, the same way `on_session_end` is, so
        # whoever is at the Mac knows to have the phone scan again.
        self.on_reregistered: Callable[[], None] = lambda: None

    def _end_session_bounded(self) -> None:
        """Tell the relay the session is over so a paired phone is refused
        at once and fails fast to the scanner, rather than retrying into a
        void after a quit (resume design §5). Bounded and never raises: a
        relay that errors, hangs or is unreachable is logged and shutdown
        carries on — the window ages out server-side on its own."""
        client = self._client
        if client is None:
            return
        outcome: list = []

        def _call() -> None:
            try:
                outcome.append(client.end_session())
            except Exception as e:
                outcome.append(e)

        t = threading.Thread(target=_call, name="remote-stop-end", daemon=True)
        t.start()
        t.join(self._STOP_END_TIMEOUT_S)
        if t.is_alive():
            log.event("end_cleanup_failed", step="stop_end_session",
                      error=f"no answer in {self._STOP_END_TIMEOUT_S}s")
        elif outcome and isinstance(outcome[0], Exception):
            log.event("end_cleanup_failed", step="stop_end_session",
                      error=str(outcome[0]))
        elif outcome and outcome[0] is not None:
            log.event("end_cleanup_failed", step="stop_end_session",
                      error=outcome[0].message)

    def stop(self) -> None:
        try:
            # Only a session that exists owes the relay a goodbye; a quit
            # with remote never opened makes no network call.
            if self.snapshot().live:
                self._end_session_bounded()
        except Exception as e:
            log.event("end_cleanup_failed", step="stop_end_session",
                      error=str(e))
        if self._wakelock is not None:
            self._wakelock.release(self._WAKE_REASON)
        if self._loop is not None:
            loop = self._loop

            async def _teardown() -> None:
                # Cancel and wait the session task all the way to done —
                # its own `finally` (`_session_loop`) is what actually
                # awaits `_close_peer()`/`peer.close()`. A fixed sleep-then-
                # stop used to stand in for that wait, which was fine at
                # zero contention and let the loop stop while native
                # aiortc/av teardown was still mid-flight under load — the
                # loop thread would exit with the coroutine still pending,
                # and collecting it later (interpreter shutdown) could hit
                # a lock aiortc's C extension was still holding
                # (`recursive_mutex lock failed`). `loop.stop()` only runs
                # once nothing is left pending, so `wait_stopped()` joining
                # the thread is sufficient again.
                #
                # `self._session_task` is read here, on the loop thread,
                # rather than captured at `stop()`'s call site — it is
                # `_session_loop`'s own first line that sets it (loop-thread
                # only, like every other field this class only touches from
                # one thread), and the real asyncio Task is what must be
                # cancelled and awaited directly. The concurrent.futures
                # .Future `run_coroutine_threadsafe` used to hand back for
                # this is the wrong handle: calling `.cancel()` on THAT
                # marks it done in the calling thread immediately, before
                # the real task underneath has cancelled at all — awaiting
                # it (even via `asyncio.wrap_future`) returns right away and
                # proves nothing.
                task = self._session_task
                if task is not None:
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
                loop.stop()

            try:
                asyncio.run_coroutine_threadsafe(_teardown(), loop)
            except RuntimeError:
                pass    # loop already stopped
        self._executor.shutdown(wait=False)

    def wait_stopped(self, timeout: float = 5.0) -> None:
        """Block until the loop thread `stop()` tore down has actually
        exited. `stop()` itself stays fire-and-forget — a caller on a UI
        thread must never block on `peer.close()` reaching into aiortc/av's
        native teardown — but a process that is about to exit needs the
        opposite: if the interpreter starts tearing down its own globals
        while that native teardown is still mid-flight on this thread, the
        two races and can abort the process (`recursive_mutex lock failed`,
        seen only under enough CPU contention to widen the window). Tests
        that build a real peer connection call this after `stop()`; nothing
        else needs to."""
        if self._loop_thread is not None:
            self._loop_thread.join(timeout)

    # -- the two commands that talk to the server -----------------------------

    def open(self, duration_seconds: int) -> OpenResult:
        """`/remote <duration>` / `remote open <duration>`. Never raises —
        setup problems, an already-open session, and a server refusal are
        all `OpenResult(ok=False, ...)`, the same "come back as a value"
        posture `RemoteClient` itself holds to."""
        t0 = time.monotonic()
        if self._setup_error is not None:
            return self._logged("open", t0, OpenResult(
                False, f"remote isn't set up: {self._setup_error}"),
                seconds=duration_seconds)
        try:
            result = self._executor.submit(self._open, duration_seconds).result()
        except Exception as e:
            # "The rule that overrides everything": every remote failure
            # sheds to local. `_open`/`RemoteClient` already turn every
            # failure they know about into an `OpenResult`; this is the
            # thread boundary's own backstop for the one they didn't.
            result = OpenResult(False, f"remote couldn't open: {e}")
        return self._logged("open", t0, result, seconds=duration_seconds)

    def _logged(self, cmd: str, t0: float, result: "OpenResult", **extra) -> "OpenResult":
        """One `command` row per remote command, whichever door it came in
        by (UI act, `/remote`, taskctl, phone): what was asked, whether it
        worked, what it answered and how long it took. A Mac
        Disconnect vanished without a trace and the log could not say
        whether it had ever arrived. The message is credential-free by
        construction (see `OpenResult`); `log.event` strips the rest."""
        log.event("command", cmd=cmd, ok=bool(result.ok),
                  message=result.message,
                  ms=int((time.monotonic() - t0) * 1000), **extra)
        return result

    def _open(self, duration_seconds: int) -> OpenResult:
        if self._preflight is not None:
            # Before enrolment and before the server hears of a session: a
            # stack that cannot shake hands must never show a QR code.
            fault = self._preflight()
            if fault is not None:
                return OpenResult(False, f"remote can't run on this machine: "
                                  f"{fault}. Your session is unaffected.")
        if self._client is None:
            # No secret file at construction (`_setup_error` is None, or
            # `open()` above would already have refused) — this thread, not
            # the prompt thread, is where the enrolment client is allowed to
            # make its two blocking calls. Success builds the client this
            # session (and every one after) uses; a refusal here — signed
            # out, or the relay saying no — never writes anything and is
            # never retried automatically, only the next time `/remote` is
            # asked to open.
            try:
                secret = enrol.enrol(remote_base_url=self._base_url,
                                     secret_path=self._secret_path)
            except enrol.EnrolError as e:
                return OpenResult(False, str(e))
            self._client = RemoteClient(self._base_url, secret)
        try:
            pairing = self._lifecycle.open(self._now(), duration_seconds)
        except SessionAlreadyActive as e:
            return OpenResult(False, str(e))
        assert self._client is not None  # set above, or at construction
        err = self._client.open_session(
            pairing.token, pairing.passcode, int(duration_seconds))
        if err is not None and err.status == 409:
            # A session is already open server-side — and it can only be
            # OURS gone stale (one Mac, one server, and this lifecycle just
            # said OFF): a crash or a kill that never sent /end. The server
            # deliberately refuses to replace (spec §4.3), so the
            # authenticated owner does the explicit thing it asks for: end
            # the corpse, open fresh. Once — a second 409 is a real fault,
            # not staleness. A killed vm-remote left
            # the server holding WAITING forever and every re-open failed.
            end_err = self._client.end_session()
            if end_err is None:
                err = self._client.open_session(
                    pairing.token, pairing.passcode, int(duration_seconds))
        if err is not None:
            self._lifecycle.end("open_failed", self._now())
            self._lifecycle.close(self._now())
            if err.message == "max_session_seconds":
                return OpenResult(False, "remote couldn't open: "
                                  + _over_cap_phrase(err, duration_seconds))
            return OpenResult(False, f"remote couldn't open: {err.message}")
        # Ruling 1 / remote/10: hold sleep off for exactly the life of the
        # session — acquired here, released wherever the session ends. A
        # re-open after a crash lands here again, which is the re-acquire
        # path the plan asks for (WakeLock.acquire respawns a dead child).
        if self._wakelock is not None:
            self._wakelock.acquire(self._WAKE_REASON)
        # remote/13: the session loop — offer polling, peer lifecycle,
        # expiry — starts the moment the session is registered. Its failure
        # to start sheds like everything else: the session stays WAITING
        # and ages out; the voice loop never hears about it.
        self._reregistered_at = None     # a fresh window, a fresh patience
        try:
            self._start_session_loop()
        except Exception as e:
            # Session loop failed to start: end the lifecycle and release the
            # wake lock, then report failure. The phone never gets the QR.
            error_msg = str(e)
            log.event("session_loop_start_failed", error=error_msg)
            self._lifecycle.end("loop_start_failed", self._now())
            self._lifecycle.close(self._now())
            if self._wakelock is not None:
                try:
                    self._wakelock.release(self._WAKE_REASON)
                except Exception:
                    pass
            return OpenResult(False,
                              f"remote: session loop failed to start: {error_msg}")
        # Duration and the retried-409 fact, never the credential: `log.event`
        # drops `token`/`passcode` at the choke point, and neither is passed.
        log.event("open", duration_s=int(duration_seconds))
        return OpenResult(
            True,
            f"remote access open for {format_duration(duration_seconds)} — "
            f"check the screen to pair",
            pairing=pairing,
        )

    def extend(self, duration_seconds: int) -> OpenResult:
        """`/remote extend <duration>` / `remote extend <duration>`. Tops up
        the expiry of a session that is WAITING/CONNECTED/DROPPED — unlike
        `open()`, this never touches the token, the peer, or the wake lock,
        so a phone mid-call stays exactly as attached as it was. Refuses
        (never raises) when there is nothing live to extend."""
        t0 = time.monotonic()
        try:
            result = self._executor.submit(self._extend, duration_seconds).result()
        except Exception as e:
            result = OpenResult(False, f"remote couldn't extend: {e}")
        return self._logged("extend", t0, result, seconds=duration_seconds)

    def _extend(self, duration_seconds: int) -> OpenResult:
        """The relay first, then the Mac — never the Mac alone.
        This used to move only the local expiry. That turned a
        one-hour session into a Mac-side promise of twelve: the relay still
        expired it at one hour, and a phone away from the desk was locked
        out for the day. So the relay is
        asked, and the local window moves only when it says yes — and then
        to the `remaining_seconds` it granted, the number it will enforce.
        Every refusal leaves the window exactly where it was and says when
        it really ends."""
        now = self._now()
        self._lifecycle.tick(now)
        if self._lifecycle.state in (State.OFF, State.ENDING) \
                or self._client is None:
            return OpenResult(
                False,
                "no remote session is open to extend — use `remote open "
                "<duration>` to start one")
        granted, err = self._client.extend_session(int(duration_seconds))
        if err is not None:
            log.event("extend_refused", duration_s=int(duration_seconds),
                      status=err.status or 0, message=err.message)
            return OpenResult(False, self._extend_refusal(err, duration_seconds))
        if not self._lifecycle.extend(self._now(), granted):
            # The window ran out between asking and hearing back. The relay
            # holds a deadline the Mac is about to tear down anyway; the
            # session loop's own ENDING handling ends it on both sides.
            return OpenResult(
                False, "the remote session ended before the extension landed")
        log.event("extend", duration_s=int(granted))
        self.on_extended()
        return OpenResult(
            True,
            f"remote access extended — {format_duration(granted)} left, "
            f"until {self._ends_at()}")

    def _extend_refusal(self, err: RemoteClientError,
                        duration_seconds: int) -> str:
        """What a refused extend says: why, in words, and when the session
        really ends — which is when it ended before the ask."""
        still = (f"still {format_duration(self._remaining_seconds())} left, "
                 f"until {self._ends_at()}")
        if err.message == "max_session_seconds":
            return (f"remote not extended: {_over_cap_phrase(err, duration_seconds)}"
                    f" — {still}")
        if err.status == 404:
            return ("remote not extended: this relay can't extend a session "
                    f"yet — {still}")
        if err.status == 409:
            return ("remote not extended: the relay no longer has this "
                    "session, so no phone can reach it — open a new one")
        return f"remote not extended ({err.message}) — {still}"

    def _ends_at(self) -> str:
        """The window's end as a local clock time — `status()`'s own
        conversion (monotonic remaining → wall clock)."""
        wall = clock.wall() + self._remaining_seconds()
        return time.strftime("%H:%M", time.localtime(wall))

    def off(self) -> OpenResult:
        """`/remote off` / `remote off`. Ending a session that's already off
        is reported the same as success (`ok=True`) — the caller's goal
        state ("nothing open") holds either way, the same idempotent
        posture `RemoteClient.end_session` has server-side.

        "Already off" is a claim about `snapshot()` and nothing else now:
        it may only be said when the window is shut *and* this controller
        holds nothing — no peer, no wake assertion. Every other answer tears
        the session down and says what it found."""
        t0 = time.monotonic()
        try:
            result = self._executor.submit(self._off).result()
        except Exception as e:
            result = OpenResult(False, f"remote off failed: {e}")
        return self._logged("off", t0, result)

    def _off(self) -> OpenResult:
        # One read, and every branch below is decided from it. Note what
        # this replaces: `if not self._lifecycle.end(...)`, which conflated
        # two very different answers into one boolean. `end()` returns False
        # both for a session that was already OFF *and* for one sitting in
        # ENDING — and for a DROPPED window whose time had run out it could
        # take the expiry transition itself and then report the state it had
        # just created as "already off". That last one is the wedge, whole:
        # `open()` refuses ("a remote session is already ending"), nothing
        # finishes the ENDING once the session loop is gone, and the one
        # verb whose job is to clear it answered "already off" and returned
        # without touching a thing.
        before = self.snapshot()
        if not before.live:
            return OpenResult(True, "remote is already off")
        found = before.window.state
        # Unconditional, and the return value deliberately ignored. It is
        # False both for a window already at OFF (nothing to move) and for
        # one already at ENDING — and the state it leaves behind is the part
        # that matters, because `close()` at the end of this method only
        # moves ENDING. Reading it raw here instead (`if found is not
        # ENDING`) would skip the transition on exactly the case this
        # method exists to fix: a window whose time ran out with nobody
        # ticking it reads as ENDING from `snapshot()` while the field is
        # still DROPPED, and `end()`'s own `_apply_time` is what takes it
        # the rest of the way.
        self._lifecycle.end("takeover", self._now())
        # wire §4.2: the goodbye is the Mac's job over the data channel,
        # while it is still open — the server's part is bookkeeping.
        # Scheduled before the kick, so the loop delivers it before its
        # teardown closes the peer.
        self._send_ending_threadsafe("takeover")
        # remote/16 → the remote-disconnect design §2.4: the audio
        # comes home FIRST, ahead of the wake release, the blocking
        # `end_session()` round trip and the lifecycle write. This hook used
        # to be the LAST statement of this method, behind all three, which
        # is the ordering that let a `/remote off` leave the mic and speaker
        # pointed at a peer that no longer existed. The goodbye above is a
        # threadsafe schedule, not a send, so nothing here delays it.
        # `_finish_end` fires the same hook for the loop-side ends; each end
        # path fires it exactly once.
        self._come_home("takeover")
        # And the cleanup behind it, each step guarded on its own (§2.4):
        # the audio is already home, and no failure out here may stop the
        # session from finishing its own end — a raise used to skip the
        # `close()` below and leave the lifecycle stuck in ENDING.
        note = ""
        try:
            if self._wakelock is not None:
                self._wakelock.release(self._WAKE_REASON)
        except Exception as e:
            log.event("end_cleanup_failed", step="wakelock", error=str(e))
        try:
            if self._client is not None:
                err = self._client.end_session()
                if err is not None:
                    # Local state still closes below regardless — a session
                    # that can't confirm its own end server-side ages out on
                    # its own duration rather than staying stuck in ENDING.
                    note = f" (server didn't confirm: {err.message})"
        except Exception as e:
            note = f" (server call failed: {e})"
            log.event("end_cleanup_failed", step="end_session", error=str(e))
        self._lifecycle.close(self._now())
        # Wake the session loop so it notices OFF now, closes the peer and
        # exits — rather than at the tail of its current poll sleep.
        self._kick_loop()
        # ...and if there is no loop left to wake, make one. The peer is
        # closed by `_session_loop`'s own `finally` and by nothing else, so
        # a session whose loop died — the same death that stranded the
        # ENDING above — leaves a phone object this controller can never
        # let go of. Off is the verb that clears a wedged session, so it
        # has to be able to give the loop a body to run its teardown in.
        # Safe to do unconditionally here: `close()` has just put the
        # window at OFF, so a restarted loop breaks on its first read
        # without polling or adopting anything, and closes the peer on the
        # way out. Nothing is live to be reselected.
        restarted = False
        if before.peer_attached:
            restarted = self._restart_loop_if_dead()
        log.event("end", reason="takeover", note=note,
                  was=found.value, peer=before.peer_attached,
                  loop_restarted=restarted)
        return OpenResult(True, "remote off"
                          + self._found_note(found, before, restarted) + note)

    def _found_note(self, found: State, before: RemoteState,
                    restarted: bool) -> str:
        """What `off` actually had to clear, or "" for the ordinary case.

        An `/remote off` on a healthy WAITING or CONNECTED session says just
        that. Everything else is a shape the verb is not supposed to meet,
        and the reply says which one it met — the whole cost of the wedge
        was that the answer ("already off") described a session that was
        still there.
        """
        if found is State.WAITING or found is State.CONNECTED:
            return ""               # the ordinary shapes; nothing to explain
        if found is State.ENDING:
            parts = ["was stranded in ending"]
        elif found is State.OFF:
            parts = ["the window was already shut"]
        else:
            parts = ["was dropped"]
        held = []
        if before.peer_attached:
            held.append("a phone")
        if before.wake_held:
            held.append("the wake assertion")
        if held:
            parts.append("still holding " + " and ".join(held))
        if restarted:
            parts.append("the session loop was gone, so it was restarted "
                         "to let go")
        return " (" + ", ".join(parts) + ")"

    def _come_home(self, reason: str) -> None:
        """Hand the audio back to the Mac, then carry on with the cleanup.
        The one call every ending makes, and the only one that is not
        allowed to matter whether it succeeded — the session's
        `come_home` is itself total, and this wrapper exists so a hook that
        somehow still raises is a durable row rather than a teardown that stops
        half way.
        """
        try:
            self.on_session_end(reason)
        except Exception as e:
            self.debug(f"remote: on_session_end failed: {e}")
            log.event("session_end_hook_failed", reason=reason, error=str(e))

    def phone_disconnect(self) -> None:
        """The phone's `control`/`disconnect` (wire §4.5): same shape as
        `/remote off`, reason `"phone_disconnect"`. Called from the remote
        thread (a message handler); the actual teardown is the loop's
        ENDING branch, which also sends the goodbye with this reason.

        Also the Mac's own Disconnect, through the `remote_disconnect` act:
        it only queues, so it is safe on the socket's reader thread.
        Logged as queued — the `end` row says when the teardown finished."""
        log.event("command", cmd="disconnect", ok=True, message="queued",
                  state=self.snapshot().state.value)
        self._executor.submit(self._lifecycle.end, "phone_disconnect", self._now())
        self._kick_loop()

    # -- the remote thread and its session loop (remote/13) -------------------

    def _start_session_loop(self) -> None:
        """Called on the executor thread from `_open`. Idempotent per
        session: a fresh task per open, one loop thread for the process.

        `_session_task` is set here to the `run_coroutine_threadsafe`
        handle only as a placeholder until the coroutine itself starts and
        overwrites it with the real `asyncio.Task` (see `_session_loop`) —
        `stop()`'s teardown needs that real task, not this cross-thread
        wrapper, to cancel and await it."""
        self._ensure_loop()
        assert self._loop is not None
        self._session_task = asyncio.run_coroutine_threadsafe(
            self._session_loop(), self._loop)

    def _ensure_loop(self) -> None:
        if self._loop is not None and self._loop_thread is not None \
                and self._loop_thread.is_alive():
            return
        self._loop_ready.clear()

        def _run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._kick = asyncio.Event()
            self._frame_dirty = asyncio.Event()
            self._loop_ready.set()
            loop.run_forever()

        self._loop_thread = threading.Thread(
            target=_run, name="remote-rtc", daemon=True)
        self._loop_thread.start()
        self._loop_ready.wait(timeout=5.0)

    def _kick_loop(self) -> None:
        loop, kick = self._loop, self._kick
        if loop is None or kick is None:
            return
        try:
            loop.call_soon_threadsafe(kick.set)
        except RuntimeError:
            pass

    async def _submit(self, fn, *args):
        """Run a lifecycle mutation on the executor — the single-mutator
        invariant from the class docstring, kept even now that a second
        thread exists."""
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, fn, *args)

    async def _sleep_or_kick(self, seconds: float) -> None:
        assert self._kick is not None
        try:
            await asyncio.wait_for(self._kick.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        self._kick.clear()

    async def _session_loop(self) -> None:
        """One session's life on the remote thread: tick the clock, poll
        for an offer while nobody is attached, hand a landed offer to a
        peer, and clean up on ENDING/OFF however the end arrived."""
        # Overwrites the `run_coroutine_threadsafe` handle `_start_session_
        # loop` set with the real task — `stop()`'s teardown cancels and
        # awaits this one directly, on this same loop thread.
        self._session_task = asyncio.current_task()
        painter = asyncio.ensure_future(self._paint_loop())
        seen = self._lifecycle.state
        try:
            while True:
                await self._submit(self._lifecycle.tick, self._now())
                state = self._lifecycle.state
                if state is not seen:
                    # Every WAITING/CONNECTED/DROPPED/ENDING transition, in
                    # order, with the reason the lifecycle recorded. This is
                    # the spine of the whole log: `lifecycle.py` deliberately
                    # has no file handle (it holds the token), so the state
                    # machine gets written down here, by its driver.
                    log.event("lifecycle", state=state.value, was=seen.value,
                              reason=self._lifecycle.end_reason or "",
                              peer=self._peer is not None)
                    # A peer reaching this ENDING with `unclaimed_timeout`
                    # means an offer landed, a `MacPeer` was built and
                    # answered — but `on_connected` never fired for it, so
                    # `connect()` never moved the lifecycle out of WAITING.
                    # That combination used to read as a bare timeout; the live
                    # pairing that fell into exactly this hole took real
                    # reconstruction (cross-referencing `peer_state` against
                    # `lifecycle`) to explain. One row states it outright instead.
                    if state is State.ENDING \
                            and self._lifecycle.end_reason == "unclaimed_timeout" \
                            and self._peer is not None:
                        peer = self._peer
                        log.event(
                            "handshake_incomplete",
                            transport_state=peer.transport_state,
                            channel_state=peer.channel_state,
                            dialect="state" if peer.state_mode else "frame",
                            hello_received=peer.hello is not None)
                    seen = state
                if state is State.OFF:
                    break                    # `_off` already did the I/O
                if state is State.ENDING:
                    await self._finish_end()
                    break
                if self._peer is not None:
                    self._tick_peer()
                    await self._check_peer_idle()
                if self._peer is None:
                    if state in (State.WAITING, State.DROPPED):
                        await self._poll_once()
                elif CFG.REMOTE_OFFER_PREEMPTS and state in (
                        State.WAITING, State.DROPPED, State.CONNECTED):
                    # Polling WITH a peer already attached is the fix. A phone
                    # posts an offer from exactly one place — a fresh
                    # `establish()` — so an offer sitting on the server IS the
                    # paired device saying it has torn its side down and
                    # rebuilt. The Mac used to refuse to look while it held a
                    # peer, and its own peer takes ~30 s of consent freshness
                    # to die; the phone's `pollAnswer` gives up after 30 s (30
                    # attempts x 1 s). Those two numbers are within a second of
                    # each other, which is why one reconnect landed on its thirtieth and
                    # final poll and the next never landed at all. This
                    # removes the race rather than tuning it.
                    await self._poll_once()
                self._maybe_send_duration()
                await self._sleep_or_kick(self._offer_poll_s)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # The thread-boundary backstop: log the failure, end the session,
            # and bring audio home. The session may still be registered
            # server-side; it ages out on its own duration.
            error_msg = str(e)
            log.event("session_loop_died", error=error_msg)
            self._lifecycle.end("loop_exception", self._now())
            self._come_home("loop_exception")
        finally:
            painter.cancel()
            try:
                await painter
            except asyncio.CancelledError:
                pass
            try:
                await self._close_peer()
            except Exception:
                pass
            await self._submit(self._lifecycle.close, self._now())

    def _tick_peer(self) -> None:
        """Hand the attached peer to the session, once per loop tick.

        Synchronous on the loop thread on purpose: the hook's whole job is
        to compare two timestamps and, rarely, to start a hand-off on a
        thread of its own (`_adopt_now`, `come_home`, both of which return
        promptly and do their slow work elsewhere). Wrapped, because this
        runs inside the loop that also polls for offers and finishes ends,
        and none of that may be lost to a hook.
        """
        peer = self._peer
        if peer is None:
            return
        self._log_peer_backlog(peer)
        try:
            self.on_peer_tick(peer)
        except Exception as e:
            self.debug(f"remote: on_peer_tick failed: {e}")
            log.event("peer_tick_hook_failed", error=str(e))

    #: How often `peer_backlog` is written. Once a second is the cadence
    #: the phone's own `audiotel` sample uses, so the two read side by side.
    _BACKLOG_PERIOD_S = 1.0

    def _log_peer_backlog(self, peer) -> None:
        """How much the Mac has handed SCTP and not yet put on the wire
        (state-sync T1, design §4.1), and — since the remote audio
        starvation analysis (brief B2) — what the Mac's own RTP stack has seen
        lost on the audio leg in the same second.

        Diagnostic ONLY — nothing decides on these numbers, and two of the
        three SCTP fields are private aiortc attributes read through
        `getattr` so an upgrade that renames them costs a `None` in a log
        row and nothing else. They are here because the one measurement
        that separates "the link died" from "we buried the pong under a
        megabyte" is the depth of `_outbound_queue`, and no code on this
        machine had ever looked at it before T1.

        `bufferedAmount` is logged beside them precisely because it is
        WRONG on this stack: aiortc decrements it when a message is
        chunked, not when the chunks leave, so it reads 0 with a thousand
        chunks still queued. Having both in the same row is what makes that
        legible instead of a trap the next reader falls into.

        `packets_sent`/`packets_lost`/`fraction_lost` are what turn this
        from a post-mortem curiosity into the metric B1 (pacing bulk
        emission) is graded on: before B2, nothing on the Mac could see a
        dropped RTP packet at all, only its SCTP-side correlates (`cwnd`
        collapsing). They come from `_refresh_rtp_loss`, which is async
        (`RTCPeerConnection.getStats()` is a coroutine) and fire-and-forget
        — so they lag this row by up to one tick rather than holding up
        the tick that also drives `on_peer_tick`.
        """
        now = time.monotonic()
        if now - getattr(self, "_backlog_logged_at", 0.0) < self._BACKLOG_PERIOD_S:
            return
        self._backlog_logged_at = now
        self._refresh_rtp_loss(peer)
        try:
            sctp = getattr(getattr(peer, "_pc", None), "sctp", None)
            channel = getattr(peer, "_channel", None)
            log.event(
                "peer_backlog",
                # `peer.chunks` (build L10): the same read this row always
                # made, now the one place it happens — `PeerSender._check_
                # stuck` reads the identical property to tell a busy SCTP
                # association apart from a wedged one (design §9.3).
                chunks=getattr(peer, "chunks", None),
                flight=getattr(sctp, "_flight_size", None),
                cwnd=getattr(sctp, "_cwnd", None),
                buffered=getattr(channel, "bufferedAmount", None),
                channel_state=peer.channel_state,
                packets_sent=self._rtp_loss.get("packets_sent"),
                packets_lost=self._rtp_loss.get("packets_lost"),
                fraction_lost=self._rtp_loss.get("fraction_lost"))
        except Exception:
            pass                # a diagnostic never costs a loop tick

    def _refresh_rtp_loss(self, peer) -> None:
        """Kick off one `RTCPeerConnection.getStats()` read and cache the
        audio leg's loss figures for the next `_log_peer_backlog` row
        (remote audio starvation analysis B2).

        aiortc's sender processes the phone's RTCP receiver reports into
        `remote-inbound-rtp` stats as a side effect of `getStats()` — this
        is the Mac's own corroboration of what the phone already reports
        as `concealedSamples`, from the RTP layer rather than NetEq's
        concealment guess. `outbound-rtp.packetsSent` rides along as the
        denominator. aiortc 1.15.0's `RTCOutboundRtpStreamStats` has no
        `retransmittedPacketsSent` field — Opus over RTP has no
        retransmission to count in the first place, so there is nothing
        this field could report even in principle; it is left out rather
        than faked.

        Fire-and-forget, guarded against overlap: `getStats()` is a
        coroutine, this method is called from the synchronous tick, and a
        slow read must never stack a second one behind it or stall
        `on_peer_tick`. No running loop (a peer driven by hand in a test)
        is exactly the case `RuntimeError` catches — silently a no-op,
        the same as `peer._pc` being absent.
        """
        pc = getattr(peer, "_pc", None)
        if pc is None or not hasattr(pc, "getStats") or self._rtp_loss_pending:
            return
        self._rtp_loss_pending = True

        async def _fetch() -> None:
            try:
                report = await pc.getStats()
                packets_sent = packets_lost = fraction_lost = None
                for stat in report.values():
                    if getattr(stat, "kind", None) != "audio":
                        continue
                    stype = getattr(stat, "type", None)
                    if stype == "outbound-rtp":
                        packets_sent = getattr(stat, "packetsSent", None)
                    elif stype == "remote-inbound-rtp":
                        packets_lost = getattr(stat, "packetsLost", None)
                        fraction_lost = getattr(stat, "fractionLost", None)
                self._rtp_loss = {"packets_sent": packets_sent,
                                   "packets_lost": packets_lost,
                                   "fraction_lost": fraction_lost}
                self._note_rtp_delta(peer, packets_sent, packets_lost)
            except Exception:
                pass                # a diagnostic never costs a connection
            finally:
                self._rtp_loss_pending = False

        try:
            asyncio.ensure_future(_fetch())
        except RuntimeError:
            self._rtp_loss_pending = False

    def _note_rtp_delta(self, peer, packets_sent, packets_lost) -> None:
        """Δ`packets_lost` / Δ`packets_sent` since the last successful
        fetch — the loss loop's primary input (design §3.4), fed straight
        to this peer's sender if it has one (`peer.remote_sender`, set by
        `vori/state/server.py` only for a state-dialect peer; a
        frame-dialect one has nothing here to feed).

        The cumulative figures `getStats()` hands back are exactly what
        B2 already logs — this is the one thing B2 left undone: turning
        them into a per-tick rate rather than a running total. The first
        sample after a peer is built (or after either counter goes
        backwards — a rebuilt audio leg's own counters restart) has
        nothing to diff against yet and is stored, not acted on.
        """
        prev = self._rtp_loss_prev
        prev_sent, prev_lost = prev.get("packets_sent"), prev.get("packets_lost")
        self._rtp_loss_prev = {"packets_sent": packets_sent,
                               "packets_lost": packets_lost}
        if not isinstance(packets_sent, (int, float)) \
                or not isinstance(packets_lost, (int, float)) \
                or not isinstance(prev_sent, (int, float)) \
                or not isinstance(prev_lost, (int, float)):
            return
        delta_sent = packets_sent - prev_sent
        delta_lost = packets_lost - prev_lost
        if delta_sent <= 0 or delta_lost < 0:
            return          # nothing new sent this tick, or a reset leg
        sender = getattr(peer, "remote_sender", None)
        if sender is not None:
            sender.note_rtp_loss(min(1.0, delta_lost / delta_sent))

    async def _check_peer_idle(self) -> None:
        """Close a peer that has stopped speaking, before consent freshness
        gets round to it ~30 s later.

        Only the state dialect: vori-web pings every 10 s
        (`Connection.startPing`), so silence there is real. A frame-dialect
        phone has no such heartbeat and would be killed for being quiet.
        Armed only once the phone has sent something — `idle_s` is None
        until then, so a connection still coming up is never the target.
        """
        peer = self._peer
        deadline = CFG.REMOTE_PEER_IDLE_S
        if peer is None or not peer.state_mode or deadline <= 0:
            return
        idle = peer.idle_s
        if idle is None or idle < deadline:
            return
        log.event("peer_idle_timeout", idle_s=round(idle, 3),
                  deadline_s=deadline, state=peer.transport_state,
                  channel_state=peer.channel_state)
        # `_close_peer` clears `_peer` and closes the connection, which runs
        # the `closed()` hook: DROPPED, the revert timer, the poll resumes.
        await self._close_peer()

    async def _poll_once(self) -> None:
        result = await asyncio.get_running_loop().run_in_executor(
            None, self._client.poll_offer)
        if isinstance(result, RemoteClientError):
            self.debug(f"remote: offer poll failed: {result.message}")
            log.event("poll_failed", status=getattr(result, "status", 0),
                      message=result.message)
            # Cause 7, and the separate change it asked for. A 409 here is
            # the server saying it has no record of this session; until now
            # that was written down and otherwise ignored, and the loop
            # polled a corpse every two seconds for the rest of the window
            # in long runs of such rows. Nothing could reach the Mac for any of
            # them.
            if getattr(result, "status", 0) == 409:
                await self._reregister()
            return
        sdp, turn, relay_generation, relay_health = result
        self._note_relay_generation(relay_generation)
        self._relay_health = relay_health
        if sdp is None:
            return
        await self._adopt_offer(sdp, turn)

    def _note_relay_generation(self, relay_generation: str | None) -> None:
        """relay design §5.5: minted once per relay process, so a changed
        value between two successful polls (no 409 in between — that branch
        never reaches here) means the relay restarted and this session
        survived it — the working row of the three-row table. `None` means
        an older relay that predates the field (guarded read, `AGENTS.md`'s
        standing rule) — never treated as a change."""
        if relay_generation is None:
            return
        if self._relay_generation is not None \
                and relay_generation != self._relay_generation:
            log.event("relay_restarted", previous=self._relay_generation,
                      current=relay_generation)
        self._relay_generation = relay_generation

    async def _reregister(self) -> None:
        """The server forgot a window this Mac still owns. Give it back.
        The remote session's lifetime is owned by the WINDOW THAT WAS OPENED,
        not by a connected peer. That cuts both ways. A phone going quiet is an
        empty room —
        already true here, the lifecycle sits in DROPPED and keeps polling.
        But a SERVER going quiet used to end the session in every way that
        matters while leaving it looking open: `status()` still counted down
        the hours, `indicator()` still said waiting, and not one phone on
        earth could get in, because the credential it holds is checked
        server-side against a session that no longer exists.

        Re-registering for the time this session actually has left is what
        "held for eight hours" means on the wire — under a FRESH token and
        passcode (Astra H3, security-fix plan §2): the relay lost the device
        binding, so the secrets that led to it must not come back with the
        session. Re-arming the old ones made any copy of the QR or passcode
        taken earlier in the window a working way in again.
        The causes it recovers from are all real and all observed: the
        server restarting (in-memory sessions), a second vori process whose
        own `open` hit 409 and ended the corpse — ours — on the way past.
        (A third, `remote extend` moving only the local expiry, is closed:
        `_extend` now goes through the relay first.)
        A DEFINITE refusal ends the session (`relay_lost`) rather than being
        retried every 30 s for the rest of the window — see the refusal
        branch below.

        Deliberately NOT a lifecycle transition. This is bookkeeping with
        the server, and a session that is CONNECTED stays CONNECTED through
        it. That is also why it does not widen the teardown wedge (`remote
        off` says already-off while `remote open` says still-ending, which
        is a lifecycle stranded in ENDING): it neither enters nor leaves
        ENDING, `_poll_once` is only ever reached from
        WAITING/CONNECTED/DROPPED, and the one call it adds is a 5 s-bounded
        `RemoteClient` post on a path that already makes one — so it cannot
        hold the loop away from its own ENDING branch any longer than the
        offer poll beside it already can.

        What it does NOT do is give a phone its credential back — the
        server issued that at pair time and has forgotten it, and no
        re-register restores it, so a phone already holding it is locked
        out until it pairs again from scratch. That used to be where this
        docstring stopped, on the theory that vori-web keeping the dead
        credential rather than deleting it (`connect.ts`) left "nothing
        unrecoverable while the window is open" — backwards: keeping the
        credential is exactly what kept the phone off the scanner, because
        the Mac's own QR had already vanished (`pairing_visible` only shows
        one from WAITING, and this method never moves the lifecycle there).
        So on success this now does the two things that actually make it
        recoverable: `commit_pairing` adopts the fresh token and passcode
        the relay was just re-registered with and re-arms the lifecycle's
        unclaimed window so they are showable, without moving `state` —
        `indicator()` must keep reading CONNECTED/DROPPED exactly as it did
        the instant before this ran — and `on_reregistered()` tells the
        session to say so, because a QR nobody is told to look at might as
        well not be there.
        """
        if self._client is None:
            return
        remaining = self._remaining_seconds()
        if remaining <= 0:
            return          # nothing left to hand back
        now = self._now()
        if self._reregistered_at is not None \
                and now - self._reregistered_at < self._REREGISTER_INTERVAL_S:
            return          # the poll runs every 2 s; this must not
        # A candidate, not yet the session's: committed only once the relay
        # has taken it, so a refusal leaves the lifecycle as it was and the
        # next attempt mints another.
        fresh = self._lifecycle.rotate_pairing(now)
        if fresh is None:
            return          # nothing live to hand back
        self._reregistered_at = now
        err = await asyncio.get_running_loop().run_in_executor(
            None, self._client.open_session, fresh.token, fresh.passcode,
            remaining)
        # Ruling 3: the duration and the outcome, never the credential.
        log.event("session_reregistered", remaining_s=remaining,
                  ok=err is None,
                  message=("" if err is None else err.message))
        if err is not None:
            if _reregister_may_retry(err):
                # No answer, a 5xx, or a 429 (a rate or capacity limit that
                # lifts by itself): the relay may yet take it back.
                self.debug(
                    f"remote: the server has no record of this session and "
                    f"couldn't take it back yet: {err.message}")
                return
            # No `token_burned` branch any more (security-fix plan §2, burn
            # option ii): a burn tombstones the OLD token's digest, and this
            # re-register never presents it — a fresh token is never
            # burned. So five wrong passcodes now end in a fresh QR rather
            # than a closed session; the guesser holds only the dead token,
            # and the new passcode is unrelated to the one they were
            # guessing. A relay that did answer `token_burned` anyway is a
            # definite refusal like any other and ends the session below.
            # Any definite refusal will be the same refusal in 30 s,
            # and in seven hours: this path asked 804 times
            # for more than the host's `max_session_seconds` while `status()`
            # counted down hours of a session no phone could reach. The
            # relay has answered; the session is over. End it here, so
            # every surface stops showing time left and the session says
            # why (`relay_lost`).
            self.debug(
                f"remote: the server has no record of this session and "
                f"won't take it back: {err.message}")
            self._lifecycle.end("relay_lost", now)
            return
        # The relay just re-learned this session, under the fresh secrets,
        # but not the phone paired to it (module docstring): adopt them, give
        # the new QR a way onto the screen, and tell whoever is at the Mac
        # why one showed up again.
        self._lifecycle.commit_pairing(fresh, now)
        self.on_reregistered()

    async def _adopt_offer(self, sdp: str, turn: dict | None) -> None:
        """A phone posted an offer: build a peer, answer non-trickle, and
        wire its hooks. A failure anywhere leaves us back at WAITING with
        no peer — the phone's own answer-poll gives up and re-pairs."""
        from .rtc import MacPeer

        if self._peer is not None:
            # An offer landed while we still hold a peer: the phone rebuilt.
            # Ours is the zombie — close it first, so the audio hand-off and
            # the lifecycle see drop-then-connect in that order rather than
            # two live peers.
            old = self._peer
            # `age_s` beside `state` is the whole diagnosis in one row:
            # `state=connecting, age_s=18.9` is a rebuild that landed on top of
            # a handshake still in progress — the retry killing the connection
            # it was retrying for, ten times running. `idle_s` could never say
            # it, because a peer that has not spoken has no idle time, and that
            # is exactly the peer this row is about.
            log.event("peer_superseded", idle_s=(round(old.idle_s, 3)
                                                 if old.idle_s is not None
                                                 else None),
                      age_s=round(old.age_s, 3),
                      state=old.transport_state,
                      channel_state=old.channel_state)
            await self._close_peer()

        # The dialect, decided here and never again for this peer (R1):
        # the state protocol vori-web speaks, or the frame protocol.
        state_mode = bool(CFG.REMOTE_STATE_CLIENT)
        peer = MacPeer(protocol_version=self._protocol_version, turn=turn,
                       debug=self.debug, state_mode=state_mode)
        self._wire_peer(peer)
        if state_mode:
            if self.state_server is not None:
                # Before the answer goes out, like on_peer_built: the
                # phone's first `have` must find the handler already there.
                peer.on_state_message = self.state_server.attach_remote_peer(peer)
            else:
                self.debug("remote: REMOTE_STATE_CLIENT is on but no state "
                           "server is wired — the phone's messages have "
                           "nowhere to go (STATE_SERVER off?)")
        try:
            self.on_peer_built(peer)
        except Exception as e:
            self.debug(f"remote: on_peer_built failed: {e}")
        try:
            answer_sdp = await peer.answer(sdp)
        except Exception as e:
            self.debug(f"remote: answering the offer failed: {e}")
            await peer.close()
            return
        err = await asyncio.get_running_loop().run_in_executor(
            None, self._client.post_answer, answer_sdp)
        if err is not None:
            self.debug(f"remote: posting the answer failed: {err.message}")
            await peer.close()
            return
        self._peer = peer

    def _wire_peer(self, peer: Any) -> None:
        def connected() -> None:
            # The hello passed the version check — the phone counts as
            # attached from this moment (wire §3), first pairing and silent
            # re-pair alike.
            self._executor.submit(self._lifecycle.connect, self._now())
            if peer.state_mode:
                # The state dialect has no hello burst, no views and no
                # frames — the phone's `have` gets the whole snapshot from
                # the state server. Only the lifecycle and the hooks apply.
                log.event("peer_connected", display=False, dialect="state")
                try:
                    self.on_peer_connected(peer)
                except Exception as e:
                    # `self.debug` alone lands at DEBUG verbosity (cause 7
                    # diagnosis) — invisible at normal volume. This hook is the
                    # session's own audio-adopt (session.py's
                    # on_peer_connected), so a raise here can mean the
                    # mic/speaker never actually followed the phone; that must
                    # survive in the durable log even when nobody was watching
                    # the screen.
                    self.debug(f"remote: on_peer_connected failed: {e}")
                    log.event("peer_connected_hook_failed", error=str(e))
                return
            self._send_hello_burst(peer)
            # remote/20: a display-capable phone gets its first frame right
            # after the burst — the current view, immediately (wire §4.1's
            # "when frames are sent"). The views object is per-session and
            # survives drops, so a re-pair resumes where the eyes were.
            if peer.capability.get("display", True) \
                    and self.views is None and self.views_factory is not None:
                try:
                    self.views = self.views_factory()
                except Exception as e:
                    self.debug(f"remote: views_factory failed: {e}")
            self._send_frame()
            log.event("peer_connected",
                      display=bool(peer.capability.get("display", True)))
            try:
                self.on_peer_connected(peer)
            except Exception as e:
                # See the state-dialect branch above: durable, not just the
                # DEBUG-level line, because this is the audio hand-off.
                self.debug(f"remote: on_peer_connected failed: {e}")
                log.event("peer_connected_hook_failed", error=str(e))

        def closed() -> None:
            was_live = self._peer is peer
            # `was_live: false` is the commonest kind of `peer_closed` row, and
            # without this the row could not say WHY — a peer the Mac had
            # already let go of, or
            # one that a newer peer had taken over from. It is always the
            # first (`_close_peer` clears `_peer` before it closes anything,
            # so a supersede arrives here with nothing installed), and this
            # field is what says so out loud rather than leaving the next
            # reader to re-derive it from the source. If it is ever true,
            # the ordering assumption below has changed and everything after
            # this line — DROPPED, the revert countdown, the audio going
            # home — is being run against a session that has a live phone on
            # it.
            log.event("peer_closed", was_live=was_live,
                      superseded=self._peer is not None and not was_live,
                      state=self._lifecycle.state.value)
            if was_live:
                self._peer = None
            # From CONNECTED this is a drop (the re-pair loop takes over:
            # state DROPPED, poll resumes); from WAITING (a version-mismatch
            # close, a failed handshake) `drop()` correctly refuses and the
            # state stays put.
            try:
                self._executor.submit(self._lifecycle.drop, self._now())
            except RuntimeError:
                # `stop()` shut the executor and the loop is now closing its
                # peer on the way out. Bookkeeping for a session that is
                # already over, and this file's posture is that bookkeeping
                # never raises — least of all onto a hook thread at
                # shutdown, where it prints a traceback and nothing else.
                pass
            try:
                self.on_peer_closed(peer)
            except Exception as e:
                self.debug(f"remote: on_peer_closed failed: {e}")
            self._kick_loop()

        peer.on_connected = connected
        peer.on_closed = closed
        # Rotation (wire §3): a re-hello with new columns re-renders the
        # showing view at the new width, immediately — a frame whose
        # `columns` no longer match is the phone's to discard, so there is
        # no Mac-side race handling beyond echoing the width used.
        peer.on_columns = lambda columns: self._send_frame()

    async def _finish_end(self) -> None:
        """ENDING reached by time alone (expiry, the unclaimed timeout) or
        by a phone-side disconnect — the ends `_off` didn't already
        handle. Same steps as `_off`, loop-side."""
        reason = self._lifecycle.end_reason or "ended"
        self._send_ending(reason)
        # The audio hand-off does not belong behind closing the peer
        # connection or the blocking `end_session()` round-trip to
        # remote.vori.dev — the mic and speaker come home the moment the
        # end is known, not after network I/O that has nothing to do with
        # where they point.
        self._come_home(reason)
        # Everything from here is CLEANUP, and §2.4's rule for it is that
        # no step may be able to strand the audio that is already home:
        # each one is guarded on its own, so a peer that will not close
        # does not skip the server call, and a server that will not answer
        # does not skip the wake release or the lifecycle write.
        try:
            await self._close_peer()
        except Exception as e:
            self.debug(f"remote: closing the peer failed: {e}")
            log.event("end_cleanup_failed", step="close_peer", error=str(e))
        note = ""
        try:
            err = await asyncio.get_running_loop().run_in_executor(
                None, self._client.end_session)
            if err is not None:
                note = f" (server didn't confirm: {err.message})"
                self.debug(
                    f"remote: server didn't confirm the end: {err.message}")
        except Exception as e:
            note = f" (server call failed: {e})"
            log.event("end_cleanup_failed", step="end_session", error=str(e))
        try:
            if self._wakelock is not None:
                self._wakelock.release(self._WAKE_REASON)
        except Exception as e:
            log.event("end_cleanup_failed", step="wakelock", error=str(e))
        await self._submit(self._lifecycle.close, self._now())
        # §1.4: `log.event("end", ...)` lived in exactly one place — `_off`
        # — so every `end` row read
        # `reason: takeover`, and an expiry, an unclaimed timeout or the
        # phone's own disconnect wrote no `end` row at all. The OFF
        # transition went unwritten too, because the loop breaks on ENDING
        # without ever re-reading the state. Both cost hours;
        # both are one line.
        log.event("end", reason=reason, note=note)
        log.event("lifecycle", state=self._lifecycle.state.value,
                  was=State.ENDING.value, reason=reason,
                  peer=self._peer is not None)

    # -- frames and gestures (remote/20, wire §4.1/§4.3/§5) --------------------

    def handle_gesture(self, msg: dict) -> None:
        """One inbound `gesture`, on the remote thread (a MacPeer message
        handler — the session registers this on each peer). The phone never
        renders speculatively: its latency IS this method's answer, so the
        fresh frame goes out immediately, never through the debounce."""
        views = self.views
        if views is None:
            return
        kind = msg.get("kind")
        if kind == "swipe":
            views.swipe(str(msg.get("direction", "")))
        elif kind == "scroll":
            try:
                views.scroll(int(msg.get("delta", 0)))
            except (TypeError, ValueError):
                return
        else:
            self.debug(f"remote: unknown gesture {kind!r} dropped")
            return
        self._send_frame()

    def mark_display_dirty(self) -> None:
        """New content landed in the tap or a worker tail. Thread-safe
        enqueue — this is what `LineBuffer.on_append` points at, and it
        fires on whatever thread printed the line. The painter coroutine
        turns any number of these into at most ~4 frames a second."""
        loop, dirty = self._loop, self._frame_dirty
        if loop is None or dirty is None:
            return
        try:
            loop.call_soon_threadsafe(dirty.set)
        except RuntimeError:
            pass

    async def _paint_loop(self) -> None:
        """Event-driven with a cap: wait for dirt, paint once, then hold
        the floor for the minimum interval however much more dirt arrives —
        never a timer repainting an unchanged screen."""
        assert self._frame_dirty is not None
        while True:
            await self._frame_dirty.wait()
            self._frame_dirty.clear()
            self._send_frame()
            await asyncio.sleep(self._frame_min_interval_s)

    def _send_frame(self) -> None:
        """Render the showing view at the phone's width and send it. Loop
        thread only. Silently nothing without a connected, display-capable
        peer and a views object — every caller is fire-and-forget."""
        peer, views = self._peer, self.views
        if peer is None or not peer.connected or views is None or peer.state_mode:
            return
        if not peer.capability.get("display", True):
            return
        try:
            if self.panels_provider is not None:
                entries = self.panels_provider()
                views.sync_workers(entries)
                # New panels' tails join the dirty feed as they appear.
                for _, tail in entries:
                    if getattr(tail, "on_append", None) is None:
                        tail.on_append = self.mark_display_dirty
            from .frames import to_frame_message

            message = to_frame_message(views.render(peer.columns or 40))
            peer.send(message)
        except Exception as e:
            # A paint failure (an oversized frame, a torn buffer read) is
            # one honest debug line, never a dead message pump.
            self.debug(f"remote: frame paint failed: {e}")

    # -- session messages (remote/17, wire §4.2) ------------------------------

    def send_threadsafe(self, obj: dict) -> None:
        """Enqueue one data-channel message from any thread — the shape the
        `_adopt_mode` hook needs: one line, never blocking, silently a
        no-op with no live peer (a phone mid-drop just doesn't get it,
        same as a phone mid-drop doesn't hear speech)."""
        loop, peer = self._loop, self._peer
        if loop is None or peer is None:
            return
        try:
            loop.call_soon_threadsafe(peer.send, obj)
        except RuntimeError:
            pass

    def _remaining_seconds(self) -> int:
        expires = self._lifecycle.expires_at
        if expires is None:
            return 0
        return max(0, int(expires - self._now()))

    def _send_hello_burst(self, peer: Any) -> None:
        """wire §3: right after the handshake — mute state, remaining
        duration, capability confirmation — so the phone's first paint
        reflects reality rather than a default guess. Loop thread only."""
        try:
            muted = bool(self.mute_state())
        except Exception:
            muted = False
        peer.send({"type": "session", "kind": "mute_ack", "muted": muted})
        peer.send({"type": "session", "kind": "duration",
                   "remaining_seconds": self._remaining_seconds()})
        # Ruling 5 / wire §4.2: echo what the phone declared, confirming
        # the value that will actually govern the model's behaviour.
        peer.send({"type": "session", "kind": "capability",
                   "display": bool(peer.capability.get("display", True))})
        self._duration_sent_at = self._now()

    def _maybe_send_duration(self) -> None:
        """wire §9.2's adopted cadence: every REMOTE_DURATION_TICK_S while
        a phone is attached, on the session loop's own clock."""
        peer = self._peer
        if peer is None or not peer.connected or peer.state_mode:
            return
        now = self._now()
        if self._duration_sent_at is not None \
                and now - self._duration_sent_at < self._duration_tick_s:
            return
        peer.send({"type": "session", "kind": "duration",
                   "remaining_seconds": self._remaining_seconds()})
        self._duration_sent_at = now

    def _send_ending(self, reason: str) -> None:
        peer = self._peer
        # A frame-protocol message on the state wire would be the mixed
        # dialect R1 forbids; a state-mode phone learns the end from the
        # channel closing, the same way its localhost socket would.
        if peer is not None and not peer.state_mode:
            peer.send({"type": "session", "kind": "ending", "reason": reason})

    def _send_ending_threadsafe(self, reason: str) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._send_ending, reason)
        except RuntimeError:
            pass

    async def _close_peer(self) -> None:
        peer, self._peer = self._peer, None
        if peer is not None:
            if peer.connected:
                # A goodbye may be sitting in SCTP's queue — give the
                # transport one beat to deliver it before the close tears
                # the association down. Teardown is human-scale; barge-in
                # never waits on this path.
                await asyncio.sleep(0.2)
            try:
                await peer.close()
            except Exception:
                pass

    def remote_fact(self) -> str:
        """The marker's raw material (remote/22): `"phone, display"`,
        `"phone, audio only"`, or `""` with nobody attached. Capability is
        fixed per session as declared in the hello (ruling 5) — a locked
        phone produces a reconnect, not a capability change."""
        peer = self._peer
        if peer is None or not peer.connected:
            return ""
        return ("phone, display" if peer.capability.get("display", True)
                else "phone, audio only")

    @property
    def display_active(self) -> bool:
        """Is the remote display the active surface right now — a phone
        attached, declaring a screen, with a live view-set? Read by the
        component guard (remote/21) and the panel refusals (remote/23);
        the same cheap cross-thread read as every other status fact."""
        peer = self._peer
        return bool(peer is not None and peer.connected
                    and peer.capability.get("display", True)
                    and self.views is not None)

    @property
    def audio_only_active(self) -> bool:
        """A phone is attached and declared NO display (spec §7.4's
        walking mode) — the state under which panel offers are refused and
        every visual is held (remote/23)."""
        peer = self._peer
        return bool(peer is not None and peer.connected
                    and not peer.capability.get("display", True))

    @property
    def peer(self) -> Any:
        """The live MacPeer, or None. Loop-thread-owned; other threads read
        it only for cheap facts (capability, columns)."""
        return self._peer

    def _restart_loop_if_dead(self) -> bool:
        """Give a session whose loop is gone a body to run its teardown in.

        `_session_loop`'s `finally` is the only thing in this file that ever
        closes a peer, and the loop gets exactly one pass at ENDING. A loop
        that died — an exception in the poll path, a wedged `peer.close()`,
        a session whose loop never started — leaves the peer object and the
        window both held with nothing left to release them. `off` is the
        verb that clears a wedged session, so it is also the one that has to
        be able to put the loop back. Caller must have already closed the
        window, or an OFF-breaking loop is not guaranteed.

        False when a loop is already running (the ordinary case — `_off`'s
        `_kick_loop` has just told it to look) or when one could not be
        started at all.
        """
        task = self._session_task
        try:
            if task is not None and not task.done():
                return False
        except Exception:
            pass                    # a handle that won't answer is not alive
        try:
            self._start_session_loop()
        except Exception as e:
            self.debug(f"remote: couldn't restart the session loop: {e}")
            return False
        return True

    def snapshot(self) -> RemoteState:
        """What this controller believes about the remote session, read once.

        **The** read, and the only one `status()` and `off()` are allowed:
        one call, both halves, one answer. The window half comes from
        `RemoteLifecycle.snapshot()` (time already applied, nothing
        mutated); the other half is what this object is still physically
        holding — the peer and the wake assertion — because a window that
        says OFF is not the same thing as a session that is over.

        Cheap and lock-free, in the same posture as every other cross-thread
        read here: `_peer` and `_session_task` are written on the loop thread
        and read from anywhere, and the worst case is one repaint of
        staleness. Unlike `status()` it never renders anything, so the paint
        thread and the executor thread can both afford it.
        """
        window = self._lifecycle.snapshot(self._now())
        wake_held = False
        if self._wakelock is not None:
            try:
                wake_held = self._WAKE_REASON in self._wakelock.reasons
            except Exception:
                pass                # a lock that won't answer holds nothing
        task = self._session_task
        loop_running = False
        try:
            loop_running = task is not None and not task.done()
        except Exception:
            pass
        return RemoteState(window=window, peer_attached=self._peer is not None,
                           wake_held=wake_held, loop_running=loop_running)

    # -- read-only -----------------------------------------------------------

    def status(self) -> str:
        """A cheap in-memory read — no I/O, safe from any thread, never
        needs the executor. Never mentions the token or passcode (ruling 3);
        those are `open()`'s to hand back once, nowhere else.

        Rendered from `snapshot()`, the same read `off()` acts on — which is
        the whole point. It used to render the lifecycle's raw `state` field,
        so it would report a session as live for as long as nobody had
        ticked the window, and `off` would act on a different value.

        WAITING/CONNECTED/DROPPED carry the remaining time and the absolute
        expiry — 'how long have I got' needs both: a duration to reason
        about, and a clock time that still means something after the phone
        stops checking. The expiry is real wall-clock time (`clock.wall()`),
        converted from the monotonic deadline `_remaining_seconds()` reads —
        `expires_at` itself is `clock.now()`-based (clock.py) and would be
        meaningless printed as a time of day."""
        now_state = self.snapshot()
        state = now_state.state
        if state in (State.OFF, State.ENDING):
            # A window that has shut while this process still holds the
            # phone or the wake assertion is NOT "off", whatever the window
            # says — that is the half `off` acts on and this read now sees.
            # Saying "remote is off" over the top of it is exactly the lie
            # that made the wedge unreadable from the outside.
            if not now_state.window.live:
                held = []
                if now_state.peer_attached:
                    held.append("a phone")
                if now_state.wake_held:
                    held.append("the wake assertion")
                if held:
                    return ("remote is off — still holding "
                            + " and ".join(held) + " (run `remote off`)")
            # docs/bugs.md #3: distinguishable from every other end reason
            # on purpose — a burned window is not coming back on its own,
            # the way `remote is off` after a plain `/remote off` might
            # read as. `end_reason` survives the ENDING->OFF transition
            # (lifecycle.py's `close()`), so this still reads correctly
            # after the session loop finishes tearing down.
            if now_state.window.end_reason == "token_burned":
                return "remote window burned — five wrong passcodes ended it"
            if now_state.window.end_reason == "relay_lost":
                return ("remote is off — the relay lost the session and "
                        "wouldn't take it back; open a new one")
            return f"remote is {state.value}"
        remaining = now_state.window.remaining_s
        expiry_wall = clock.wall() + remaining
        expiry_str = time.strftime("%H:%M", time.localtime(expiry_wall))
        return (f"remote is {state.value} — {format_duration(remaining)} "
                f"left, expires {expiry_str}")

    def indicator(self) -> str:
        """The status bar's remote field (remote/11, spec §5.3): `""` when
        off — absence is information — `"waiting"` while a session is open
        with nobody attached (WAITING, and DROPPED too: a dropped walk is
        the Mac back to waiting for the silent re-pair, which is the honest
        reading of "no client attached"), `"connected"` while a phone is.
        The same `snapshot()` read as `status()` — a status bar that still
        says "waiting" over a window that has run out is the same two-source
        disagreement in a smaller font."""
        state = self.snapshot().state
        if state in (State.WAITING, State.DROPPED):
            return "waiting"
        if state is State.CONNECTED:
            return "connected"
        return ""

    @property
    def token_burned(self) -> bool:
        """docs/bugs.md #3: true once `_reregister` has learned this
        window's token was burned server-side (five wrong passcodes,
        ADR 0007) — cleared the moment a fresh `/remote open` starts a new
        window (`lifecycle.open()` resets `end_reason`). Same `snapshot()`
        read as `indicator()`."""
        reading = self.snapshot().window
        return (reading.state in (State.OFF, State.ENDING)
                and reading.end_reason == "token_burned")

    @property
    def relay_health(self) -> dict | None:
        """The last `relay_health` the offer poll carried (relay design
        §5.5) — `{"state": "ok"|"degraded"|"unchecked", "reason", ...}`,
        or `None` before the first successful poll (or on an older relay
        that predates the field). Loop-thread-written; same tolerant read
        as `indicator()`."""
        return self._relay_health

    def pairing_display(self) -> dict | None:
        """What the live prompt region should paint right now: `{"url",
        "passcode"}` while the session is inside an unclaimed window —
        ordinarily WAITING for its first pairing, or CONNECTED/DROPPED with
        that window re-armed by `_reregister` after the relay forgot this
        session — else None. Display-only, like `Pairing` itself — the one
        consumer is `ui._pairing_fragments`, which never records what it
        paints (ruling 3: the token exists on screen and in memory, nowhere
        else). A cheap unlocked read from the paint thread: worst case is
        one repaint of staleness, the same tolerance every other `_status`
        field already accepts."""
        pairing = self._lifecycle.pairing_visible(self._now())
        if pairing is None:
            return None
        return {"url": self.pairing_url(pairing), "passcode": pairing.passcode}

    def pairing_url(self, pairing: Pairing) -> str:
        """wire-protocol.md §2.2: the QR encodes a URL of this shape. Kept
        display-only, same as `Pairing` itself — nothing calls this except
        the code that is about to print the result straight to the screen.
        Built on the PHONE'S base (`REMOTE_PUBLIC_URL`, falling back to the
        one shared base) — in LAN testing the Mac's API base is loopback
        http, which is a door the phone cannot open."""
        base = (CFG.REMOTE_PUBLIC_URL or self._base_url).rstrip("/")
        return f"{base}/r/{pairing.token}"
