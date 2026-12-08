#!/usr/bin/env python3
"""Muting the mic must stop transcription from ever reaching the composer, not
just stop it from being SENT once you unmute.
Speech captured under a mute is room noise: if it sits in the input box after
the unmute, the user has to delete it before they can speak.
Capture never stops while muted (rule 1 — it has to, so the wake word still
works), and every muted utterance still gets queued and transcribed for
that reason (`_on_utterance`). The bug was WHERE the mute got checked: the
worker that drains that queue asked `_mic_dictating()` fresh, at whatever
moment it got around to each item — and on a slow stretch (Whisper busy
with a backlog of a whole muted conversation) that moment can be well
after the user has already unmuted and started actually talking, so leftover
room-chatter from the muted stretch got judged by the WRONG state and sent
as if it were their first sentence.

The fix tags each utterance with the mic's state at the moment it was
CAPTURED (`_on_utterance`, on the listen thread, synchronously) and
`_process_utterance` — however late it runs — honours that tag instead of
asking again. This file drives the real capture-then-drain path and checks
what a person would actually see: the composer's `partial` field on the
wire, and whether a turn was sent — never the internal booleans
(`_mic_dictating_open` and friends), for the same reason test_mute_doors.py
gives: an assertion rewritten to match internal state is exactly what let
a real regression sit under a green suite before.

Run:  uv run scripts/test_mute_composer.py
"""
from __future__ import annotations

import json
import os
import queue
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-mutecomposer-"), "home")

import numpy as np

from vori import ui
from vori.config import CFG

CFG.STATE_STORE = True
CFG.ADDRESSING = False       # not the classifier's file — nothing here mocks it
CFG.LANDING = False          # start straight in voice mode, mic already open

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
    """A browser, as the state server sees one: `have`, an ack log, and
    whatever slice a test asks to read back — the same two methods
    `handle_message` needs that scripts/test_mute_doors.py uses."""

    is_remote = False

    def __init__(self) -> None:
        self.frames: list[dict] = []

    def send_frame(self, frame: dict) -> None:
        self.frames.append(frame)

    def try_send_bytes(self, payload: bytes) -> bool:
        return True

    def acks(self) -> list[dict]:
        return [f for f in self.frames if f.get("type") == "ack"]

    def slice_now(self, name: str) -> dict:
        """This client's own copy of one state slice — the hello snapshot
        with every patch since applied on top, i.e. what the browser is
        actually painting."""
        data: dict = {}
        for f in self.frames:
            if f.get("type") == "hello":
                data = dict((f.get("state") or {}).get(name) or {})
            elif f.get("type") == "patch" and f.get("slice") == name:
                data.update(f.get("data") or {})
        return data


def browser(server: StateServer) -> tuple[Client, object]:
    c = Client()
    handle = server.handle_message(
        c, ws.TEXT, json.dumps({"type": "have", "versions": {}}).encode())
    return c, handle


def settle(c: Client, name: str, quiet_s: float = 0.35,
           limit_s: float = 4.0) -> dict:
    """Wait for the relay to finish delivering, then read what the client
    holds — same wait scripts/test_mute_doors.py uses: the relay coalesces
    STREAM patches (partial updates among them) on a ~100 ms window of its
    own, so an ack is not proof one has landed, and this is about what the
    surface ends up showing, which is the later fact."""
    deadline = time.monotonic() + limit_s
    last, quiet_until = len(c.frames), time.monotonic() + quiet_s
    while time.monotonic() < deadline:
        time.sleep(0.02)
        if len(c.frames) != last:
            last, quiet_until = len(c.frames), time.monotonic() + quiet_s
        elif time.monotonic() >= quiet_until:
            break
    return c.slice_now(name)


def tap(server: StateServer, c: Client, handle, act: str, **params) -> dict:
    frame = {"type": "act", "act": act, "rid": f"r-{len(c.frames)}", **params}
    server.handle_message(c, ws.TEXT, json.dumps(frame).encode(), handle)
    return c.acks()[-1]


def new_session() -> tuple[VoiceSession, StateServer]:
    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)
    server = StateServer(rt, relay, port=0)
    sess = VoiceSession()
    sess._state_session = rt.claim("session", by="session")
    sess._state_conversation = rt.claim("conversation", by="conversation")
    # Wired at boot in the real session (`_state_conv_event` clears the
    # composer's partial in the same patch as the "you" line) — needed here
    # too, since a turn actually landing is exactly what the mute-mid-
    # utterance tests below check for.
    sess.ui.on_conversation = sess._state_conv_event
    sess._state_session.update(
        lambda d: d.update(mic_attention=sess.mode, landing=sess._landing,
                           mic_muted=not sess._mic_dictating()))
    sess._state_register_acts(server)
    sent: list[str] = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    # Keyed by a marker baked into the audio itself, not a shared lambda —
    # several utterances sit queued at once here (that's the whole point),
    # and Whisper reads its OWN buffer's content on each real call. A single
    # `transcribe = lambda audio: (transcript, ...)` rebound per `capture()`
    # would answer every still-queued item with whatever was captured LAST
    # by the time `drain()` actually got to them — an artifact of the mock,
    # not of the audio, and it would fail this file for the wrong reason.
    sess._test_transcripts: dict[float, str] = {}
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: (
            sess._test_transcripts.get(round(float(audio[0]), 6), ""), 0.0),
        input_level=0.0, echo_floor=0.0, rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None)
    return sess, server, sent


def capture(sess: VoiceSession, transcript: str) -> None:
    """One utterance, driven through the REAL listen-thread entry point
    (`_on_utterance`), so whatever the mic's mute state is RIGHT NOW gets
    baked into the queued item exactly the way a live utterance would —
    this is what lets the drain below simulate "still muted when captured,
    long since unmuted by the time it's processed"."""
    marker = float(len(sess._test_transcripts))
    sess._test_transcripts[marker] = transcript
    sess._on_utterance(np.full(CFG.SAMPLE_RATE, marker, dtype=np.float32))


def drain(sess: VoiceSession) -> None:
    """Everything currently queued, processed in order — the worker's own
    job (`_utterance_worker`), done here without a background thread so a
    test can control exactly when it happens relative to an unmute."""
    while True:
        try:
            item = sess._utt_q.get_nowait()
        except queue.Empty:
            break
        sess._process_utterance(*item)
        with sess._utt_lock:
            sess._utt_pending = max(0, sess._utt_pending - 1)


print("\n  mute must gate the write, not the send\n")

# ---- the ghost clears the moment you mute, not whenever the next turn is
# sent ---------------------------------------------------------------------
sess, server, sent = new_session()
c, handle = browser(server)
sess.ears.capturing = False   # the real ghost case: nothing is open when the user mutes
sess._on_chunk("so what I want is")
painted = settle(c, "conversation")
check("a live partial reaches the composer while unmuted",
      painted.get("partial"), "so what I want is")

tap(server, c, handle, "mic_mute", on=True)
painted = settle(c, "conversation")
check("muting clears whatever ghost was mid-word on screen — "
      "immediately, not whenever the next turn happens to send",
      painted.get("partial"), "")

# ---- nothing transcribed while muted ever reaches the composer -----------
capture(sess, "so anyway the kettle has a loose lid again")
capture(sess, "yeah the other one whistles better")
painted = settle(c, "conversation")
check("muted speech never touches the composer, even mid-conversation",
      painted.get("partial"), "")

drain(sess)
painted = settle(c, "conversation")
check("...nor once it's actually transcribed and judged",
      painted.get("partial"), "")
check("...and none of it became a message",
      sent, [])

# ---- the backlog bug itself: captured while muted, but not DRAINED until
# after the user has already unmuted and started talking --------------------------
sess, server, sent = new_session()
c, handle = browser(server)
tap(server, c, handle, "mic_mute", on=True)
capture(sess, "so the recipe wants two cups of barley")
capture(sess, "wait is that cups or bowls")
capture(sess, "no it says cups, look, on the packet")
# The user unmutes and starts talking BEFORE Whisper has worked through the
# backlog above — the exact ordering that leaked it.
tap(server, c, handle, "mic_mute", on=False)
capture(sess, "okay what's on my calendar today")
drain(sess)

check("only the sentence the user actually said after unmuting became a message",
      sent, ["okay what's on my calendar today"])
painted = settle(c, "conversation")
check("the composer shows nothing of the muted backlog",
      painted.get("partial"), "")

# ---- the wake word still wakes while muted, and only ITS OWN remainder
# becomes the message — nothing said before it rides along ------------------
sess, server, sent = new_session()
c, handle = browser(server)
tap(server, c, handle, "mic_mute", on=True)
capture(sess, "anyway so the soup needs salt")
capture(sess, "a pinch, maybe two")
capture(sess, f"hey {CFG.WAKE_WORD}, what's on my calendar today")
drain(sess)

check("the wake word still fires from inside a muted stretch",
      sent, ["what's on my calendar today"])
painted = settle(c, "conversation")
check("...with the composer still empty — the wake utterance became a "
      "turn directly, it was never staged there",
      painted.get("partial"), "")
mic = settle(c, "session")
check("...and the session is unmuted, the same as any other wake",
      mic.get("mic_attention"), ui.VOICE)

# ---- muting mid-utterance finishes the open turn instead of dropping it —
# only audio after the click is judged by the new state
# ------------------------------------------------
sess, server, sent = new_session()
c, handle = browser(server)
sess.ears.capturing = True                       # the user is mid-sentence
sess._on_speech_start()
sess._on_chunk("so what I want is")
tap(server, c, handle, "mic_mute", on=True)      # clicks mute before the endpoint
check("muting mid-utterance keeps the user's words on screen",
      settle(c, "conversation").get("partial"), "so what I want is")

sess.ears.capturing = False
capture(sess, "so what I want is the calendar")  # the endpoint lands after the click
drain(sess)
check("...and the open turn is sent, not dropped",
      sent, ["so what I want is the calendar"])
check("...and the partial clears when the line lands",
      settle(c, "conversation").get("partial"), "")

sess._on_speech_start()                          # refusal side: the NEXT utterance
capture(sess, "anyway, as the packet says")
drain(sess)
check("speech that starts after the click is still named-only",
      sent, ["so what I want is the calendar"])

# ---- the same straddle through the speaker's door, which carries the mic
# down with it ---------------------------------------------------------------
sess, server, sent = new_session()
c, handle = browser(server)
sess.ears.capturing = True
sess._on_speech_start()
sess._on_chunk("so what I want is")
tap(server, c, handle, "speaker_mute", on=True)  # text mode, mid-sentence
check("speaker mute mid-utterance keeps the user's words on screen too",
      settle(c, "conversation").get("partial"), "so what I want is")

sess.ears.capturing = False
capture(sess, "so what I want is the calendar")
drain(sess)
check("...and it's sent, not dropped, through the speaker's door",
      sent, ["so what I want is the calendar"])
check("...and the partial clears when the line lands",
      settle(c, "conversation").get("partial"), "")

sess._on_speech_start()
capture(sess, "anyway, as the packet says")
drain(sess)
check("speech that starts after the speaker mutes is still named-only",
      sent, ["so what I want is the calendar"])
server.stop()

print("\n  a UI unmute starts from a blank slate (unmute-flush)\n")

# ---- an utterance that began under the mute and is still open when the user
# unmutes from the UI: no partial, no turn ---------------------------------
sess, server, sent = new_session()
c, handle = browser(server)
tap(server, c, handle, "mic_mute", on=True)
sess.ears.capturing = True                       # room chatter, mid-sentence
sess._on_speech_start()
tap(server, c, handle, "mic_mute", on=False)     # unmute from the UI
sess._on_chunk("and then the shelf fell off the wall")
check("words begun under the mute never appear in the composer",
      settle(c, "conversation").get("partial"), "")
sess.ears.capturing = False
capture(sess, "and then the shelf fell off the wall in the shed")
drain(sess)
check("...and the straddling utterance is never sent to the model",
      sent, [])
sess._on_speech_start()                          # refusal side: fresh speech
sess._on_chunk("what's on my calendar")
check("speech after the unmute shows normally",
      settle(c, "conversation").get("partial"), "what's on my calendar")
capture(sess, "what's on my calendar")
drain(sess)
check("...and is sent",
      sent, ["what's on my calendar"])

# ---- a muted backlog, including a wake word, dies with the UI unmute ------
sess, server, sent = new_session()
c, handle = browser(server)
tap(server, c, handle, "mic_mute", on=True)
capture(sess, "so anyway the lid")
capture(sess, f"hey {CFG.WAKE_WORD}, set a timer")
tap(server, c, handle, "mic_mute", on=False)
drain(sess)
check("a wake word queued while muted does not fire after a UI unmute",
      sent, [])
check("...and nothing shows in the composer",
      settle(c, "conversation").get("partial"), "")

# ---- the speaker's own button is a UI door too ----------------------------
sess, server, sent = new_session()
c, handle = browser(server)
tap(server, c, handle, "speaker_mute", on=True)  # text mode, mic closed with it
capture(sess, "so anyway the lid")
sess.ears.capturing = True
sess._on_speech_start()
tap(server, c, handle, "speaker_mute", on=False)
sess._on_chunk("goes on sideways")
check("speaker unmute: muted-period words never appear",
      settle(c, "conversation").get("partial"), "")
sess.ears.capturing = False
capture(sess, "goes on sideways")
drain(sess)
check("...and nothing from the muted stretch is sent",
      sent, [])

# ---- the exception: wake-word unmute keeps its trailing sentence ----------
sess, server, sent = new_session()
c, handle = browser(server)
tap(server, c, handle, "mic_mute", on=True)
capture(sess, "unrelated room chatter")
capture(sess, f"hey {CFG.WAKE_WORD}, what's the weather tomorrow")
drain(sess)
check("wake-word unmute: the sentence after the name is kept and sent",
      sent, ["what's the weather tomorrow"])
check("...and the earlier room chatter is not",
      "unrelated room chatter" in " ".join(sent), False)
server.stop()

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
