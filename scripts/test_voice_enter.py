#!/usr/bin/env python3
"""`voice_enter` (onboarding 1.12) — the landing's one door into voice.

Nothing exercised this act before this file: not the mode switch, not the
landing exit, not the greeting's position ahead of the fingerprint. Driven
the way the
browser drives it — through `StateServer.handle_message`, same entry point
a paired phone gets — following the shape of `scripts/test_mute_doors.py`.

Building the fixture is what actually found the bug here. A landing
session's speaker is never muted (LANDING is a mic state, not a speaker
one — see `VoiceSession.__init__`'s note above `self._landing`), so on the
very first "Start conversation" press `self.mode` already read `voice`
before this test existed. `_voice_enter`'s old idempotency check —
`already = self.mode == ui.VOICE` — read that as "nothing to do" and
returned before the greeting thread was ever started, and before the mic
(closed by the landing, `mic_muted_by == "system"`) was ever reopened.
Every ordinary launch hit this: the button ended the landing page but
never said hello, never took the voice fingerprint, and left the room
listening to a microphone that was still shut — the same class of report
`test_mute_doors.py` was written for, just on the newer door. Fixed in
`session.py`'s `_voice_enter` by keying the idempotency check off whether
landing was actually still open (`was_landing`), and by opening the mic
directly on that path, mirroring what `_adopt_mode`'s door="start" branch
does when a real mode flip lets it run.

CFG.MUTE no longer exists (removed by modeone) — the design's clause about
mirroring it is answered here by testing the thing that replaced it: mute
state reaching the UI through `ui.set_mode` / `Mouth.muted`, read off the
published state slice exactly as a browser or phone would. Whether that
satisfies the letter of the design clause, or the clause itself needs
rewording, is not this file's call.

Run:  python3 scripts/test_voice_enter.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()` —
# scratch it before any vori import can resolve a path off of it, same as
# every other script that builds one (scripts/test_home_is_scratched.py).
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-voiceenter-"), "home")

from vori import ui
from vori.config import CFG

CFG.STATE_STORE = True
CFG.ADDRESSING = False

from vori import cli_discovery                               # noqa: E402
from vori.session import VoiceSession                       # noqa: E402
from vori.state import runtime, ws                          # noqa: E402
from vori.state.relay import Relay                          # noqa: E402
from vori.state.server import StateServer                   # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

# R finding D added a real check ahead of every `voice_enter` in this file:
# is the chosen engine's CLI confirmed signed out? Left alone, that would
# make every test below spawn a real `claude auth status` and depend on
# THIS machine's actual sign-in state — deterministic on nobody's box but
# by accident. None of these tests are about that door; it gets its own
# coverage further down, with its own fake.
_real_auth_for = cli_discovery.auth_for
cli_discovery.auth_for = lambda *a, **kw: {"auth": "authenticated"}


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Client:
    """A browser or a paired phone, as the state server sees one — copied
    from test_mute_doors.py's fixture of the same name."""

    is_remote = True

    def __init__(self) -> None:
        self.frames: list[dict] = []

    def send_frame(self, frame: dict) -> None:
        self.frames.append(frame)

    def try_send_bytes(self, payload: bytes) -> bool:
        return True

    def acks(self) -> list[dict]:
        return [f for f in self.frames if f.get("type") == "ack"]

    def session_now(self) -> dict:
        data: dict = {}
        for f in self.frames:
            if f.get("type") == "hello":
                data = dict((f.get("state") or {}).get("session") or {})
            elif f.get("type") == "patch" and f.get("slice") == "session":
                data = dict(f.get("data") or {})
        return data


def phone(server: StateServer) -> tuple[Client, object]:
    c = Client()
    handle = server.handle_message(
        c, ws.TEXT, json.dumps({"type": "have", "versions": {}}).encode())
    return c, handle


def settle(c: Client, quiet_s: float = 0.35, limit_s: float = 4.0) -> dict:
    deadline = time.monotonic() + limit_s
    last, quiet_until = len(c.frames), time.monotonic() + quiet_s
    while time.monotonic() < deadline:
        time.sleep(0.02)
        if len(c.frames) != last:
            last, quiet_until = len(c.frames), time.monotonic() + quiet_s
        elif time.monotonic() >= quiet_until:
            break
    return c.session_now()


def tap(server: StateServer, c: Client, handle, act: str, **params) -> dict:
    frame = {"type": "act", "act": act, "rid": f"r-{len(c.frames)}", **params}
    server.handle_message(c, ws.TEXT, json.dumps(frame).encode(), handle)
    return c.acks()[-1]


def wait_for(pred, timeout: float = 4.0, step: float = 0.02) -> bool:
    """Poll for the greeting thread (`_voice_enter`'s `_greet`) to have run
    — it fires on its own daemon thread, so a synchronous call proves
    nothing about whether it ever executed."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(step)
    return pred()


GREETING = "hello — this is the test's own greeting line"


def rigged_session(*, paused=False) -> tuple[VoiceSession,
                                                              StateServer,
                                                              Relay,
                                                              list]:
    """A landing session wired the way `start()` wires it (state server,
    acts), but built directly the way `test_mute_doors.py`'s
    `landing_session()` is — nothing here calls `start()`, so the two
    things only `start()` sets (`_greeting_line`, `ears`) are supplied by
    hand, same as any other script in this suite that stops short of a
    full boot.

    `order` records, in call order, everything the greet thread does —
    that ordering is the whole point of `_calibrate_own_timbre` moving
    behind the greeting rather than beside it.
    """
    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)
    server = StateServer(rt, relay, port=0)
    sess = VoiceSession()
    sess._greeting_line = GREETING
    sess._paused = paused
    # A stand-in for `Ears` — `_voice_enter` only ever asks `is not None`
    # of it before deciding whether to calibrate; the calibration itself
    # is stubbed below so no real audio device is needed.
    sess.ears = SimpleNamespace(submit_owner_embed=lambda voice: None)
    order: list[tuple] = []
    sess.mouth.say = lambda line: order.append(("say", line))
    sess._calibrate_own_timbre = lambda: order.append(("calibrate",))
    sess._state_session = rt.claim("session", by="session")
    sess._state_session.update(
        lambda d: d.update(mic_attention=sess.mode, landing=sess._landing,
                           mic_muted=not sess._mic_dictating()))
    sess._state_register_acts(server)
    return sess, server, relay, order


print("\n  voice_enter — the landing's door into voice\n")

before_landing = CFG.LANDING
try:
    CFG.LANDING = True

    # ---- the ordinary launch: landing open, speaker already on ----------
    # This is the shape every real session boots in (no --text, no --mute)
    # — and the one the act's own `already` check used to misread as "we
    # are already in a conversation, there is nothing to do".
    print("the ordinary first press")
    sess, server, relay, order = rigged_session()
    c, handle = phone(server)

    painted = settle(c)
    check("boots on the landing", painted.get("landing"), True)
    check("...mic shown closed", painted.get("mic_muted"), True)
    check("...speaker not muted — landing is a mic state, not a speaker one",
          painted.get("speaker_muted"), False)
    check("...and mode already reads voice, the exact trap the old check "
          "fell into", painted.get("mic_attention"), ui.VOICE)

    ack = tap(server, c, handle, "voice_enter")
    check("the act acknowledges", ack.get("ok"), True)
    check("...and does not report itself a no-op",
          "already" in ack.get("why", ""), False)

    painted = settle(c)
    check("Start conversation ends the landing", painted.get("landing"), False)
    check("...opens the mic that landing had shut",
          painted.get("mic_muted"), False)
    check("...stays in voice mode", painted.get("mic_attention"), ui.VOICE)
    check("...never touches the speaker", painted.get("speaker_muted"), False)

    check("the greeting thread ran (say, then calibrate)",
          wait_for(lambda: len(order) >= 2), True)
    check("...the greeting line was actually spoken",
          order[:1], [("say", GREETING)])
    check("...and the fingerprint is taken AFTER the greeting, never before",
          order[1:2], [("calibrate",)])
    server.stop()

    # ---- idempotency: a reconnect replays queued acts --------------------
    print("\nreplayed after a reconnect")
    sess, server, relay, order = rigged_session()
    c, handle = phone(server)
    tap(server, c, handle, "voice_enter")
    wait_for(lambda: len(order) >= 2)
    first_len = len(order)

    ack = tap(server, c, handle, "voice_enter")
    check("a second tap still acknowledges", ack.get("ok"), True)
    check("...and says so, rather than re-greeting silently",
          "already" in ack.get("why", ""), True)
    time.sleep(0.3)
    check("...without a second greeting or a second fingerprint",
          len(order), first_len)

    painted = settle(c)
    check("...and the mic stays open, not re-asserted",
          painted.get("mic_muted"), False)

    # A deliberate hand-mute afterward must survive a stale replay of this
    # same act — the mic-open fix must not become a mic that can never be
    # muted again.
    tap(server, c, handle, "mic_mute", on=True)
    tap(server, c, handle, "voice_enter")
    painted = settle(c)
    check("a hand-mute after entering voice is not undone by a stale replay",
          painted.get("mic_muted"), True)
    server.stop()

    # ---- a session that booted already paused says nothing ---------------
    print("\na session that booted already paused (pause spec §3.2)")
    sess, server, relay, order = rigged_session(paused=True)
    c, handle = phone(server)
    tap(server, c, handle, "voice_enter")
    time.sleep(0.5)

    check("not even the greeting is said while paused",
          [o for o in order if o[0] == "say"], [])
    settle(c)
    check("...but the landing still ends — Start conversation still works",
          sess._landing, False)
    check("...and the mic still opens", sess.mic_muted_by, "none")
    server.stop()
finally:
    CFG.LANDING = before_landing
    CFG.STATE_STORE = False

# ---- the non-landing path: a real speaker flip still works ---------------
# `--text`/`--mute` boots (landing off, or landing off entirely) move the
# speaker for real, so `_adopt_mode` runs and its door="start" branch (not
# in SPEAKER_DOORS, the same club as the wake word) opens the mic on its
# own. This is the path the act's ordering guarantee already worked on
# before this file existed — pinned here so the landing-specific fix above
# cannot regress it.
print("\nthe non-landing path: booted muted, a real mode flip")
before_landing2 = CFG.LANDING
CFG.LANDING = False
try:
    sess = VoiceSession(text_mode=True)
    sess._greeting_line = GREETING
    sess.ears = SimpleNamespace(submit_owner_embed=lambda voice: None)
    order2: list[tuple] = []
    sess.mouth.say = lambda line: order2.append(("say", line))
    sess._calibrate_own_timbre = lambda: order2.append(("calibrate",))

    check("boots in text mode, mic closed by the system",
          (sess.mode, sess.mic_muted_by), (ui.TEXT, "system"))
    ok, why = sess._voice_enter()
    check("voice_enter succeeds", ok, True)
    check("...and reports a real entry, not a no-op", why, "voice mode")
    check("...mode actually flips", sess.mode, ui.VOICE)
    check("...the mic opens via _adopt_mode's own door=\"start\" branch",
          sess.mic_muted_by, "none")
    check("greeting reaches the thread here too",
          wait_for(lambda: len(order2) >= 2), True)
    check("...in the same order: say, then calibrate",
          order2, [("say", GREETING), ("calibrate",)])
finally:
    CFG.LANDING = before_landing2

# ---- R finding D: a signed-out CLI refuses up front -----------------------
# The crash this fixes happened deeper — a signed-out CLI reaching a real
# turn before failing there, bouncing the whole session back to the
# landing with nothing on screen to say why. This is the one door that
# now asks first, before the mic opens or a word is said.
print("\nR finding D: a signed-out CLI refuses Start conversation up front")


def _voice_enter_probe(auth: str | None):
    """A fresh text-mode session, `_voice_enter` called once, with
    `cli_discovery.auth_for` answering `auth` (or never called at all when
    `auth` is None — for the "no probe exists" case)."""
    sess = VoiceSession(text_mode=True)
    sess._greeting_line = GREETING
    sess.ears = SimpleNamespace(submit_owner_embed=lambda voice: None)
    said: list[str] = []
    sess.mouth.say = lambda line: said.append(line)
    ok, why = sess._voice_enter()
    return sess, ok, why, said


cli_discovery.auth_for = lambda *a, **kw: {"auth": "unauthenticated"}
sess, ok, why, said = _voice_enter_probe("unauthenticated")
check("refuses rather than opening the mic and finding out mid-turn",
      ok, False)
check("...with a plain reason naming being signed out and the fix",
      ("signed out" in why and "sign in" in why), True)
check("...mode never flips — the refusal is truly up front",
      sess.mode, ui.TEXT)
check("...and no greeting was ever spoken", said, [])

print("\n...but an inconclusive or unavailable answer is let through")
for auth_answer in ("unknown", "unavailable"):
    cli_discovery.auth_for = lambda *a, _a=auth_answer, **kw: {"auth": _a}
    _sess, ok, _why, _said = _voice_enter_probe(auth_answer)
    check(f"'{auth_answer}' auth still lets Start conversation through",
          ok, True)

print("\n...and a platform cli_discovery has no auth probe for is never asked")
real_cli = cli_discovery.cli


def _no_auth_probe(_platform):
    return SimpleNamespace(label="Some CLI", auth=None)


def _must_not_be_called(*a, **kw):
    raise AssertionError("auth_for must not be called for a CLI with no auth probe")


cli_discovery.cli = _no_auth_probe
cli_discovery.auth_for = _must_not_be_called
_sess, ok, _why, _said = _voice_enter_probe(None)
check("a CLI cli_discovery cannot probe is waved through, never asked",
      ok, True)
cli_discovery.cli = real_cli

cli_discovery.auth_for = _real_auth_for

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
