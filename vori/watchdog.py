"""Notice when the microphone dies, out loud.
The AEC helper can deliver pure zeros while every layer above it carries on as
if listening. The session runs, the
status line said "listening", and nothing anyone said was ever heard. The
helper has since learned to die loudly at *startup* — this covers everything
after that: a helper that crashes mid-session, a graph that wedges, a device
that leaves, a permission revoked while running.

The design decision is *what* to watch. Not the helper process — a process can
be alive and deliver nothing, and the non-AEC path has no process at all. Not
the device list — it can be correct while the stream is dead. What is watched
is the one thing that cannot lie: **whether audio frames are arriving, and
whether they carry signal**. Every failure mode above collapses into one of
those two symptoms, and both survive an architecture swap — an in-process
canceller would be watched by exactly this code.

Pure logic, no threads, no audio: the session owns the thread and the clock,
this owns the decisions. That is what makes it testable from a script.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

# What a tick concluded. Strings rather than an enum: they go straight into
# log lines and test assertions.
OK = "ok"
STALLED = "stalled"          # no frames at all — restart-worthy
SILENT = "silent"            # frames arriving, all zeros — warn, don't thrash
RESTARTED = "restarted"
GAVE_UP = "gave-up"


@dataclass
class AudioWatchdog:
    """Decides, once a second or so, whether the microphone is still real.

    `frames_at` / `signal_at` read Ears' health timestamps. `restart` is
    whatever brings the audio path back in the current mode — the AEC helper's
    restart, or reopening the input stream. `report(kind, text)` prints.
    `restart` returns three-valued: `True` for a successful restart, `False`
    for one that was attempted and failed, and `None` for one that was
    *declined* — a remote or browser transport owns capture right now and its
    own reconnect engine owns the stall, not PortAudio (this
    watchdog used to count a declined restart as a strike like any other, burn
    both strikes in twenty seconds, and latch `_dead` over a connection issue
    that was never its job to fix). Only `False` is a strike.
    """

    frames_at: Callable[[], float]
    signal_at: Callable[[], float]
    restart: Callable[[], bool | None]
    report: Callable[[str, str], None]
    # Optional: "is a remote (phone) transport holding capture right now".
    # `restart()` already refuses under an adopted remote transport — that
    # is correct (a stalled *connection* is the reconnect engine's problem,
    # not a reason to tear down PortAudio) — but the give-up message below
    # used to blame a revoked mic permission regardless of why restarting
    # kept failing. When a remote transport is the reason, the permission
    # is fine; the mic is just pointed at a peer this watchdog can't fix.
    remote_active: Callable[[], bool] | None = None
    # Optional: "should frames be arriving at all". False on an engine
    # booted with `VORI_LOCAL_AUDIO=0` and no remote transport — nothing is
    # bound, so a frame gap is the declared state, not a stall, and judging
    # it would spend both restarts and latch `_dead` before voice was ever
    # turned on (VS Code design §2.3, T35). The clocks are re-dated by
    # whatever binds audio later (`Ears.mark_alive`, `resume`).
    expecting_audio: Callable[[], bool] | None = None

    # No frames for this long means the path is dead, not slow. The largest
    # legitimate gap observed is a device swap mid-restart (~2 s); doubled.
    stall_after: float = 4.0
    # Exact-zero frames for this long means a dead path pretending to work.
    # Long on purpose: Apple's noise suppressor can gate a silent room hard,
    # and a false "mic lost" that restarts the graph *causes* a real gap.
    # Raised from 30.0 to 120.0 (docs/decisions/0029): 30s is
    # routinely reached by a user who is simply waiting — for a reply, for a
    # background task — not a symptom of anything wrong, and the warning at
    # this threshold is cosmetic (SILENT never restarts; see below) rather
    # than actionable, so firing it early only trains the user to ignore it.
    silence_after: float = 120.0
    # Wait this long after a restart before judging again — the graph needs
    # time to come back, and judging it mid-rebuild reads as still-dead.
    cooldown: float = 10.0
    # Restarts that failed to bring frames back before this stops trying.
    # Two is deliberate: one covers a transient, two covers a slow device,
    # and a third would just be the same failure on a loop, out loud.
    max_restarts: int = 2

    _restarts: int = field(default=0, init=False)
    _cooldown_until: float = field(default=0.0, init=False)
    # Latches once SILENT has been reported, so a quiet session earns exactly
    # one warning rather than one per silent stretch (docs/decisions/0029):
    # a room that gates repeatedly — the ordinary case, not a fault — used to
    # re-fire the identical alarm on every return to silence. Only cleared by
    # `pause()` or a successful restart, both of which mean the stream on the
    # other side is not the one the warning was about.
    _silence_warned: bool = field(default=False, init=False)
    _dead: bool = field(default=False, init=False)

    @property
    def dead(self) -> bool:
        """Has this watchdog stopped trying?

        `_dead` latches when the restarts are spent, and from that moment the
        audio path is declared down until something clears it (`pause()`, a
        device change, a `/remeasure`). Read by `Mouth.is_delivering` — a
        speaker cannot be assumed to be working while the component whose job
        is to notice dead audio has given up on it — so it is a real part of
        the surface rather than a private flag for outsiders to reach into.
        False is weak evidence and must never be read as "audio is fine":
        this latches only if someone is calling `tick()`, and
        the watchdog thread had left the process entirely. A flag nobody is
        updating says whatever it last said.
        """
        return self._dead

    def pause(self, now: float, seconds: float) -> None:
        """Don't judge the stream for a while — something is rebuilding it.

        The same grace a restart of our own gets, exposed for the events we
        don't perform ourselves. Waking from sleep is the one that needs it:
        the wake handler tears the whole audio path down and re-measures the
        room, and a watchdog ticking through that sees no frames and starts
        restarting the thing that is already being restarted.

        Also wipes the strike counter AND an earlier give-up, because none of
        that is evidence about the stream that exists on the other side of
        this pause — it is evidence about one that has since been rebuilt
        against, quite possibly, different hardware. A watchdog that gave up
        before the lid closed gets its two attempts back after it opens.
        """
        self._cooldown_until = max(self._cooldown_until, now + seconds)
        self._restarts = 0
        self._silence_warned = False
        self._dead = False

    def resume(self, now: float) -> None:
        """End an active pause early — the rebuild it was covering finished.

        `pause()`'s duration is necessarily a worst-case bound (see
        `DEVICE_REPROBE_WATCHDOG_PAUSE_S` in config.py — a 120s guess to
        cover `_start_aec`'s slowest path), and the common case is a cached
        coupling verdict that reconnects in well under a second. Leaving the
        watchdog blind for the rest of a worst-case budget after a fast
        rebuild means a second, *unrelated* failure inside that window goes
        unwatched too. Only lowers the cooldown — never call this to shorten
        a pause set by someone else's still-active rebuild; the caller that
        started the pause is the only one that knows the rebuild is done.
        """
        self._cooldown_until = min(self._cooldown_until, now)

    def _say(self, kind: str, text: str) -> None:
        """`report`, which belongs to the caller and can therefore fail.

        Every report in this file goes through here. The watchdog's state
        machine — the strike counter, the cooldown, the `_dead` latch — must
        never be left half-advanced because printing a line didn't work: this
        is the component that notices audio is dead, and the failure it is
        least able to afford is its own.
        """
        try:
            self.report(kind, text)
        except Exception:
            pass

    def tick(self, now: float) -> str:
        verdict = self._tick(now)
        if verdict != getattr(self, "_last_verdict", OK):
            self._last_verdict = verdict
            from .state import machinepen
            machinepen.note_audio_health("watchdog", verdict)
        return verdict

    def _tick(self, now: float) -> str:
        if self._dead or now < self._cooldown_until:
            return OK
        if self.expecting_audio is not None and not self.expecting_audio():
            return OK

        frame_gap = now - self.frames_at()
        if frame_gap > self.stall_after:
            return self._on_stall(now, frame_gap)

        # Frames are flowing again: a stall that healed clears the strike
        # counter. Signal returning does NOT clear the silence warning —
        # see `_silence_warned`'s docstring at its declaration; only a
        # restart or a `pause()` does that.
        self._restarts = 0
        if now - self.signal_at() > self.silence_after:
            if not self._silence_warned:
                self._silence_warned = True
                self._say(
                    "error",
                    f"  ⚠ the room has been digitally silent for "
                    f"{now - self.signal_at():.0f}s — if you're speaking "
                    f"and I'm not hearing you, try /remeasure",
                )
            return SILENT
        return OK

    def _on_stall(self, now: float, gap: float) -> str:
        if self._restarts >= self.max_restarts:
            self._dead = True
            if self.remote_active is not None and self.remote_active():
                self._say(
                    "error",
                    "  ✗ audio input is gone and restarting did not bring "
                    "it back — voice is down. A remote (phone) transport "
                    "owns the mic and speaker right now, so this is not a "
                    "permission problem: check the phone's connection, or "
                    "end the remote session (`/remote off`) to bring audio "
                    "back to the Mac. The prompt still works throughout; "
                    "/quit if none of that helps.",
                )
            else:
                self._say(
                    "error",
                    "  ✗ audio input is gone and restarting did not bring it "
                    "back — voice is down. This is the failure a revoked "
                    "permission produces, so check System Settings > Privacy "
                    "& Security > Microphone; failing that, unplugging and "
                    "replugging a device, or /remeasure, gets another two "
                    "attempts. The prompt still works throughout; /quit if "
                    "none of that helps.",
                )
            return GAVE_UP

        result: bool | None = False
        try:
            result = self.restart()
        except (KeyboardInterrupt, SystemExit):
            raise                       # the process is leaving; let it
        except BaseException as e:      # noqa: BLE001 — see below
            # `restart` is the session's, and on the earphones path it opens
            # a PortAudio stream on this very thread. Whatever it raises —
            # including the BaseExceptions a C extension can surface — is a
            # failed restart and nothing more. A watchdog that can be killed
            # by the thing it is restarting is a watchdog that stops watching
            # exactly when it is needed.
            self._say("error", f"    restart failed: {e}")
            result = False
        finally:
            # Armed whether the restart worked, failed, declined or
            # exploded: without it the next tick judges a path that is
            # still coming back (or a transport that is still down) and
            # spins every tick instead of waiting out the cooldown.
            self._cooldown_until = now + self.cooldown

        if result is None:
            # Declined, not attempted — see `restart`'s docstring. Nothing
            # was tried, so nothing failed; the strike counter stays put and
            # this stall is judged again next cooldown, for as long as the
            # transport keeps declining.
            return STALLED

        self._restarts += 1
        self._say(
            "error",
            f"  ⚠ no audio for {gap:.0f}s — restarting the audio path "
            f"({self._restarts}/{self.max_restarts})",
        )
        if result:
            self._say("system", "    audio path restarted")
            # A rebuilt path is not the one any earlier silence warning was
            # about — same reasoning as `pause()`, see `_silence_warned`.
            self._silence_warned = False
            return RESTARTED
        return STALLED
