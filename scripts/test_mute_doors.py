#!/usr/bin/env python3
"""The doors out of a muted session, driven the way a client drives them.
A session read as muted on a phone must be undoable from the phone, without
going to the Mac. The Start-conversation button must move too.

Both were one cause. state/micflag gave the mic its own door and made the
`mic_mute` act stop moving `mode`; before that, `mic_mute` moved mode, and
moving mode to VOICE is what ended the landing and published the change.
After micflag the act mutated two private flags and published nothing, so
every web surface — local browser and paired phone alike — pressed a button
that could not be seen to do anything, and the landing never ended.

So this file asserts what a PERSON SEES, never the flags underneath:

  - what the state slice says, because that is literally what the browser
    renders (`landing`, `mic_muted`, `mic_attention`, `speaker_muted`);
  - whether speech becomes a turn, because that is what "unmuted" means;
  - the frames the client gets back, because a control that acks and never
    patches is a control that looks dead.

An assertion rewritten to match the new internal state is what let a
speaker-mute regression sit under a green test_pause.py, so
`_mic_dictating_open` and friends are deliberately never named here — only
`run_utterance`, which reaches them the way the ears do.

Every act goes through `StateServer.handle_message`, which is the SAME entry
point `attach_remote_peer` gives a paired phone (remote-web-ui R1, design
assumption 5) — one act registry, one relay, both transports. The only thing
this file leaves out of the phone's path is WebRTC itself.

Run:  uv run scripts/test_mute_doors.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-mutedoors-"), "home")

import numpy as np

from vori import ui
from vori.config import CFG

CFG.STATE_STORE = True
# Not the classifier's file: a real utterance must not pay for (or be
# judged by) ADDRESSING, which nothing here mocks.
CFG.ADDRESSING = False

from vori.session import VoiceSession                       # noqa: E402
from vori.state import runtime, ws                          # noqa: E402
from vori.state.relay import Relay                          # noqa: E402
from vori.state.server import StateServer                   # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Client:
    """A browser or a paired phone, as the state server sees one: the two
    methods `handle_message` needs, and a record of every frame sent back
    so a test can ask what the surface would have been told."""

    is_remote = True            # the phone's own flag; nothing else reads it

    def __init__(self) -> None:
        self.frames: list[dict] = []

    def send_frame(self, frame: dict) -> None:
        self.frames.append(frame)

    def try_send_bytes(self, payload: bytes) -> bool:
        return True

    def acks(self) -> list[dict]:
        return [f for f in self.frames if f.get("type") == "ack"]

    def session_now(self) -> dict:
        """The session slice as THIS client currently holds it — the hello
        snapshot with every patch since applied on top. What the phone is
        painting, in other words, not what the Mac happens to know."""
        data: dict = {}
        for f in self.frames:
            if f.get("type") == "hello":
                data = dict((f.get("state") or {}).get("session") or {})
            elif f.get("type") == "patch" and f.get("slice") == "session":
                data = dict(f.get("data") or {})
        return data


def phone(server: StateServer) -> tuple[Client, object]:
    """A freshly connected client: `have`, which is answered with the hello
    and attaches the relay so patches actually flow to it."""
    c = Client()
    handle = server.handle_message(
        c, ws.TEXT, json.dumps({"type": "have", "versions": {}}).encode())
    return c, handle


def settle(c: Client, quiet_s: float = 0.35, limit_s: float = 4.0) -> dict:
    """Wait for the relay to finish delivering, then read what the client
    holds. The relay coalesces patches on a ~100 ms window in its own
    thread, so an ack is not proof the patch has landed — and this file is
    about what the surface ends up showing, which is the later fact."""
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
    """One tap on one control, as the wire carries it."""
    frame = {"type": "act", "act": act, "rid": f"r-{len(c.frames)}", **params}
    server.handle_message(c, ws.TEXT, json.dumps(frame).encode(), handle)
    return c.acks()[-1]


def run_utterance(sess: VoiceSession, transcript: str) -> list[str]:
    """Drive the real `_process_utterance` with a canned transcript — no
    audio device, no model. Same helper as scripts/test_text_mode.py."""
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: (transcript, 0.0),
        input_level=0.0, echo_floor=0.0, rhythm=None,
        submit_owner_embed=lambda voice: None)
    sent: list[str] = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    before = CFG.SEMANTIC_ENDPOINT
    CFG.SEMANTIC_ENDPOINT = False
    try:
        sess._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32))
    finally:
        CFG.SEMANTIC_ENDPOINT = before
    return sent


def landing_session() -> tuple[VoiceSession, StateServer, Relay]:
    """A session as it comes up with VORI_LANDING on: mic closed, greeting
    on screen, wired to a real state server the way `start()` wires it."""
    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)
    server = StateServer(rt, relay, port=0)
    # NOT `no_ears`: that is a session with no microphone at all, and it
    # switches the landing off (`__init__`), which is the whole subject
    # here. The constructor opens no device either way — `start()` does,
    # and nothing here calls it — and `run_utterance` supplies the ears.
    sess = VoiceSession()
    sess._state_session = rt.claim("session", by="session")
    # what `start()`'s own `_seed` publishes, for the two fields this file
    # is about
    sess._state_session.update(
        lambda d: d.update(mic_attention=sess.mode, landing=sess._landing,
                           mic_muted=not sess._mic_dictating()))
    sess._state_register_acts(server)
    return sess, server, relay


print("\n  the mute doors\n")

before_landing = CFG.LANDING
try:
    CFG.LANDING = True

    # ---- the landing, from a phone --------------------------------------
    sess, server, relay = landing_session()
    c, handle = phone(server)

    painted = settle(c)
    check("a landing session paints the greeting, not the conversation",
          painted.get("landing"), True)
    check("...with the mic shown closed", painted.get("mic_muted"), True)
    check("...and the speaker NOT muted — it still speaks the greeting",
          painted.get("speaker_muted"), False)

    # The start-conversation button goes to the landing (Landing.tsx door 1).
    ack = tap(server, c, handle, "mic_mute", on=False)
    check("Start conversation is acknowledged", ack.get("ok"), True)

    painted = settle(c)
    check("Start conversation ends the landing — on the phone's own copy",
          painted.get("landing"), False)
    check("...and the mic reads open there", painted.get("mic_muted"), False)
    check("...and the session is in voice mode", painted.get("mic_attention"),
          ui.VOICE)
    check("...the speaker was never touched on the way",
          painted.get("speaker_muted"), False)

    # The whole point of the button: the user can just talk.
    check("...and speaking now becomes a turn",
          run_utterance(sess, "what's on for today"),
          ["what's on for today"])
    server.stop()

    # ---- unmuting from the phone, after a mute --------------------------
    # Mute and unmute, both from the phone, both visible.
    sess, server, relay = landing_session()
    c, handle = phone(server)
    tap(server, c, handle, "mic_mute", on=False)          # start the session

    tap(server, c, handle, "mic_mute", on=True)
    painted = settle(c)
    check("muting the mic from the phone shows as muted",
          painted.get("mic_muted"), True)
    check("...and the phone's mute really is deaf to ordinary speech",
          run_utterance(sess, "just thinking out loud"), [])

    tap(server, c, handle, "mic_mute", on=False)
    painted = settle(c)
    check("unmuting from the phone shows as open again",
          painted.get("mic_muted"), False)
    check("...and speech becomes a turn again, with no trip to the terminal",
          run_utterance(sess, "carry on then"), ["carry on then"])
    # A toggle has to be a toggle. Closing the mic from voice mode is
    # named-only — the only mic gate the machine has — so reopening it must
    # undo exactly that, or muting the MIC would leave the SPEAKER silent.
    check("...back in voice mode, where the mute started",
          painted.get("mic_attention"), ui.VOICE)
    check("...with the speaker never touched by any of it",
          painted.get("speaker_muted"), False)
    server.stop()

    # ---- a speaker mute in between is never undone by the mic -----------
    # The mic may only reverse its OWN decision. Mute the mic, then mute
    # the speaker on top, then unmute the mic: the speaker stays off.
    sess, server, relay = landing_session()
    c, handle = phone(server)
    tap(server, c, handle, "mic_mute", on=False)          # start the session
    tap(server, c, handle, "mic_mute", on=True)           # mic off (text)
    tap(server, c, handle, "speaker_mute", on=True)       # speaker off too
    tap(server, c, handle, "mic_mute", on=False)          # mic back on
    painted = settle(c)
    check("unmuting the mic does not undo a speaker mute made after it",
          painted.get("speaker_muted"), True)
    check("...so the session is still in text mode",
          painted.get("mic_attention"), ui.TEXT)
    check("...with the mic open inside it, which is what was asked for",
          painted.get("mic_muted"), False)
    server.stop()

    # ---- the speaker is still the master switch (state/micflag) ---------
    # The phone must drive the SAME machine the terminal does, not a
    # parallel one: muting the speaker still takes the mic with it, and
    # the mic's own door still reopens it without waking the speaker.
    sess, server, relay = landing_session()
    c, handle = phone(server)
    tap(server, c, handle, "mic_mute", on=False)          # start the session

    tap(server, c, handle, "speaker_mute", on=True)
    painted = settle(c)
    check("the phone's speaker mute silences the speaker",
          painted.get("speaker_muted"), True)
    check("...and takes the mic with it", painted.get("mic_muted"), True)
    check("...which is text mode", painted.get("mic_attention"), ui.TEXT)

    tap(server, c, handle, "mic_mute", on=False)
    painted = settle(c)
    check("the mic's own door reopens it for dictation",
          painted.get("mic_muted"), False)
    check("...without waking the speaker", painted.get("speaker_muted"), True)
    check("...and without leaving text mode",
          painted.get("mic_attention"), ui.TEXT)
    check("...dictated speech is sent exactly as a typed line would be",
          run_utterance(sess, "note that down"), ["note that down"])

    tap(server, c, handle, "speaker_mute", on=False)
    painted = settle(c)
    check("unmuting the speaker returns to voice",
          painted.get("mic_attention"), ui.VOICE)
    check("...with the mic still open", painted.get("mic_muted"), False)
    server.stop()

    # ---- a mic muted BY HAND, entirely from the phone --------------------
    # micflag's memory (`mic_muted_by`) is not asserted here: it is a flag,
    # and test_text_mode.py already holds it. What this holds is the half a
    # person can see — a hand-mute from the phone is a real mute, deaf to
    # ordinary speech, and the phone is told so.
    #
    # Not asserted, deliberately, because it is not true today: unmuting
    # the speaker after a hand-mute says "Mic stays muted, as you set it"
    # while `_mic_dictating` returns True for every ginu mic, so the
    # mic is live again. That gap is micflag's, not this fix's — flagged,
    # not quietly pinned. `mic_muted` reports what is actually true there,
    # which is a mic that is open.
    sess, server, relay = landing_session()
    c, handle = phone(server)
    tap(server, c, handle, "mic_mute", on=False)          # start the session
    tap(server, c, handle, "speaker_mute", on=True)
    tap(server, c, handle, "mic_mute", on=False)          # dictate...
    tap(server, c, handle, "mic_mute", on=True)           # ...then by hand
    painted = settle(c)
    check("a hand-mute from the phone shows as muted",
          painted.get("mic_muted"), True)
    check("...and is deaf to ordinary speech",
          run_utterance(sess, "not for you"), [])
    check("...with the speaker still muted under it",
          painted.get("speaker_muted"), True)
    server.stop()

    # ---- the report: back from a remote drop ------------------
    # Working remotely, the connection dropped, the session fell into text
    # mode — correct, the speaker had genuinely gone away — and then
    # unmuting the speaker from the UI did nothing. Only typing `/voice`
    # worked, because the command set mode directly and the button set the
    # speaker: two routes to one state, and the button's route was the one
    # that had been left behind.
    #
    # Driven through the door a drop actually reaches — the absence park,
    # which fires when nothing has been heard since the last nudge — and
    # then asserted from the CLIENT's copy of the state, because "the
    # button did nothing" is a claim about what the browser was painting.
    sess, server, relay = landing_session()
    c, handle = phone(server)
    tap(server, c, handle, "mic_mute", on=False)          # start the session

    sess._set_speaker_mute(True, door="absence")          # the drop's park
    painted = settle(c)
    check("a park after the drop reads as text mode",
          painted.get("mic_attention"), ui.TEXT)
    check("...and paints the speaker as OFF, which is what makes the "
          "button pressable — it read ON before modeone",
          painted.get("speaker_muted"), True)
    check("...and is deaf to ordinary speech, as a park should be",
          run_utterance(sess, "anyone there"), [])

    # One press. Not two, not a trip to the terminal.
    ack = tap(server, c, handle, "speaker_mute", on=False)
    check("unmuting the speaker is acknowledged", ack.get("ok"), True)
    painted = settle(c)
    check("pressing unmute on the speaker returns the session to voice mode",
          painted.get("mic_attention"), ui.VOICE)
    check("...with the speaker on", painted.get("speaker_muted"), False)
    check("...and the mic reopened with it — the park muted it, so the "
          "park's undo unmutes it", painted.get("mic_muted"), False)
    check("...and the user can just talk again",
          run_utterance(sess, "right, where were we"),
          ["right, where were we"])
    server.stop()

    # ---- the same shape at the desk: the typed door ----------------------
    # The report came in from a phone, but the commonest way into text mode
    # is the first door — typing a line. It is not one of
    # the speaker's own doors, so it gets no chat line of its own; what it
    # must NOT do is what the park used to do, which is leave the browser
    # painting a speaker that no button can turn on.
    sess, server, relay = landing_session()
    c, handle = phone(server)
    tap(server, c, handle, "mic_mute", on=False)          # start the session

    sess.ui.set_mode(ui.TEXT, door="typed")               # the first keystroke
    painted = settle(c)
    check("typing a line puts the session in text mode",
          painted.get("mic_attention"), ui.TEXT)
    check("...and the speaker paints as off, so the button has work to do",
          painted.get("speaker_muted"), True)
    check("...with the mic muted alongside it, as rule 5 says",
          painted.get("mic_muted"), True)

    tap(server, c, handle, "speaker_mute", on=False)
    painted = settle(c)
    check("one press of unmute gets voice mode back after typing",
          painted.get("mic_attention"), ui.VOICE)
    check("...and the user can just talk again",
          run_utterance(sess, "so where were we"), ["so where were we"])
    server.stop()

    # ---- and the command is the same act, not a second route -------------
    # `/voice` and the button must be indistinguishable from outside. The
    # only way to guarantee that is for the command to have no route of its
    # own: it turns the speaker on, exactly as the button does.
    sess, server, relay = landing_session()
    c, handle = phone(server)
    tap(server, c, handle, "mic_mute", on=False)
    sess._register_commands()

    sess.ui.commands["text"].handler("")
    painted = settle(c)
    check("/text turns the speaker off", painted.get("speaker_muted"), True)
    check("...which is how the client learns it is in text mode",
          painted.get("mic_attention"), ui.TEXT)
    sess.ui.commands["voice"].handler("")
    painted = settle(c)
    check("/voice turns it back on", painted.get("speaker_muted"), False)
    check("...and the client is in voice mode",
          painted.get("mic_attention"), ui.VOICE)

    # The pin: whatever the door, the two fields the browser renders can
    # never contradict each other, because they are one field twice.
    disagreed = []
    for label, act in (
        ("the speaker button", lambda: tap(server, c, handle, "speaker_mute",
                                           on=True)),
        ("the mic button", lambda: tap(server, c, handle, "mic_mute",
                                       on=True)),
        ("the mic button again", lambda: tap(server, c, handle, "mic_mute",
                                             on=False)),
        ("/voice", lambda: sess.ui.commands["voice"].handler("")),
        ("the mute key", lambda: sess.ui.key_actions["f4"]()),
        ("the absence park", lambda: sess._set_speaker_mute(
            True, door="absence")),
        ("the wake word", lambda: sess._wake_to_voice("wake-word")),
        ("typing a line", lambda: sess.ui.set_mode(ui.TEXT, door="typed")),
        ("/voice after typing",
         lambda: sess.ui.commands["voice"].handler("")),
    ):
        act()
        p = settle(c)
        if (p.get("mic_attention") == ui.TEXT) != p.get("speaker_muted"):
            disagreed.append(f"{label}: {p.get('mic_attention')} / "
                             f"speaker_muted={p.get('speaker_muted')}")
    check("no door can paint a mode that disagrees with the speaker",
          disagreed, [])
    server.stop()
    # ---- F6: the ack carries the resulting state ---------------------------
    # The phone draws a tap optimistically and settles on the ack, so the
    # ack must say what the session slice will say — for all three switches.
    sess, server, relay = landing_session()
    c, handle = phone(server)
    settle(c)
    for act, params, want in (
        ("speaker_mute", {"on": True}, {"speaker_muted": True, "paused": False}),
        ("pause", {"on": True}, {"paused": True}),
        ("pause", {"on": False}, {"paused": False}),
        ("mic_mute", {"on": False}, {"mic_muted": False, "paused": False}),
        ("mic_mute", {"on": True}, {"mic_muted": True}),
    ):
        before = len(c.acks())
        tap(server, c, handle, act, **params)
        acks = c.acks()[before:]
        data = (acks[-1].get("data") or {}) if acks else {}
        check(f"{act} {params} acks ok with all three switches",
              bool(acks) and acks[-1].get("ok") is True
              and set(data) == {"paused", "mic_muted", "speaker_muted"}, True)
        check(f"{act} {params} acks the state it produced",
              {k: data.get(k) for k in want}, want)
        p = settle(c)
        check(f"{act} {params}: the ack agrees with the patch",
              {k: p.get(k) for k in data}, data)
    server.stop()
finally:
    CFG.LANDING = before_landing
    CFG.STATE_STORE = False

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
