#!/usr/bin/env python3
"""The mode rules, checked without a microphone or a model.

The interesting claims in docs/interface.md §1 are all about what *doesn't*
happen: speech stops creating turns, the mic doesn't close. Those are
invisible when it works, so they get asserted here rather than noticed later.

Run:  .venv/bin/python scripts/test_text_mode.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-textmode-"), "home")

from types import SimpleNamespace

import numpy as np

from vori import clock, ui
from vori.config import CFG
from vori.prompts import TEXT_MODE
from vori.session import VoiceSession

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

# This file is about mode rules, not ADDRESSING — off, so a real utterance
# doesn't pay for (or get judged by) the classifier this file never mocks.
CFG.ADDRESSING = False


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  text register content (response-modes §2.2.2)\n")

# The four asks, held directly against the prompt text rather than
# inferred from behaviour — the wording is the whole fix here, so the
# wording is what a regression would silently drop.
_text_mode_lower = TEXT_MODE.lower()
check("says concise and information-dense",
      "concise" in _text_mode_lower and "information-dense" in _text_mode_lower,
      True)
check("says short lines over talky paragraphs",
      "short lines" in _text_mode_lower and "talky paragraphs" in _text_mode_lower,
      True)
check("tells the model to use inline structure — heading, list, code block",
      all(w in _text_mode_lower for w in ("heading", "list", "code block")),
      True)
check("draws the line explicitly: inline structure vs. the scratchpad",
      "show-component" in TEXT_MODE, True)
check("frames text as TERSER than voice, not merely more precise",
      "terser" in _text_mode_lower, True)
check("does not use the old, backwards framing",
      "shifts from terse to precise" in _text_mode_lower, False)
check("keeps the no-spoken-filler rule", "filler" in _text_mode_lower, True)

print("\n  text mode\n")

# no_ears keeps the constructor away from any audio device.
# modeone: `--no-mic` is a fact about the MICROPHONE, so under the rule it
# has nothing to say about mode. A session with no ears still has a speaker,
# and a speaker that is on is voice mode — the user types, it speaks back.
s = VoiceSession(no_ears=True)
check("--no-mic starts in voice mode — the speaker still works", s.mode,
      ui.VOICE)
check("...with the mic closed, which is what --no-mic actually means",
      s._mic_dictating(), False)
check("interface agrees", s.ui.mode, ui.VOICE)
check("...because it reads the speaker rather than remembering a mode",
      s.ui.mode, ui.TEXT if s.mouth.muted else ui.VOICE)

# `--text` is the flag that means text mode, and it means it by turning the
# speaker off. Nothing else in the constructor can produce that state.
s_text_flag = VoiceSession(text_mode=True, no_ears=True)
check("--text starts in text mode", s_text_flag.mode, ui.TEXT)
check("...which IS the speaker being off", s_text_flag.mouth.muted, True)

audio = np.zeros(16000, dtype=np.float32)

# Voice mode: a finished utterance becomes a turn.
s._on_utterance(audio)
check("voice mode queues the utterance", s._utt_pending, 1)
check("...and it reached the worker queue", s._utt_q.qsize(), 1)

# Text mode: the utterance is queued too, not dropped before transcription.
# It has to be — the wake word can only be recognised once it's transcribed,
# and it's the one thing text mode has to let through (see below). What
# text mode still guarantees is that ordinary speech never becomes a turn;
# it no longer guarantees that ASR is never paid for, which is the same
# trade named-only has always made for the same reason.
s.ui.set_mode(ui.TEXT, announce=False)
before_q, before_pending = s._utt_q.qsize(), s._utt_pending
s._on_utterance(audio)
check("text mode also queues the utterance, for the wake check",
      s._utt_q.qsize(), before_q + 1)
check("...and counts it in flight", s._utt_pending, before_pending + 1)


def _run_utterance(sess: VoiceSession, transcript: str) -> list[str]:
    """Drive the real `_process_utterance` with a canned transcript — no
    audio device, no model, just the routing this file is about. Mirrors
    scripts/test_wake.py's `_woken_turn_is_acted_on`."""
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: (transcript, 0.0),
        input_level=0.0,
        echo_floor=0.0,
        rhythm=None,
        submit_owner_embed=lambda voice: None,
    )
    sent: list[str] = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    before_endpoint = CFG.SEMANTIC_ENDPOINT
    CFG.SEMANTIC_ENDPOINT = False
    try:
        sess._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32))
    finally:
        CFG.SEMANTIC_ENDPOINT = before_endpoint
    return sent

# Rule 5 at BOOT, not just on a live transition: text mode carries the mic
# with it, so a session that comes up with the speaker off comes up
# named-only. `_adopt_mode` — where the rule is enforced — never runs at
# boot, so a session started with `--text`/`--mute` used to come up
# dictating: ordinary room speech became turns in the one mode whose whole
# promise is that it doesn't. Asserted through the ears' own path, not off
# the flag that records it.
s_boot_mic = VoiceSession(text_mode=True, no_ears=True)
check("a session booted into text mode is deaf to ordinary speech",
      _run_utterance(s_boot_mic, "someone else in the room, mid-sentence"),
      [])
check("...and says so, rather than painting an open mic",
      s_boot_mic._mic_dictating(), False)
check("...while the wake word still gets in, as it must",
      _run_utterance(s_boot_mic, "hey ginu, what's the status"),
      ["what's the status"])
check("...which is also the way back to voice", s_boot_mic.mode, ui.VOICE)

# The deadlock this exists to close: typing switches to text, /unmute clears
# CFG.MUTE but leaves mode at TEXT, and from there voice had no way back in
# — ordinary speech in text mode never becomes a turn, so the one utterance
# that's supposed to undo the trap (the wake word) needs its own path out.
sess_text = VoiceSession(no_ears=True)
sess_text.ui.set_mode(ui.TEXT, announce=False)
sent = _run_utterance(sess_text, "hey ginu, what's the status")
check("the wake word heard in text mode switches to voice",
      sess_text.mode, ui.VOICE)
check("...and the rest of the same utterance is acted on as a turn",
      sent, ["what's the status"])

# Ordinary text-mode speech — not the wake word — still never becomes a
# turn, and mode does not move just because words were transcribed.
sess_quiet = VoiceSession(no_ears=True)
sess_quiet.ui.set_mode(ui.TEXT, announce=False)
sent = _run_utterance(sess_quiet, "what's for dinner tonight")
check("ordinary text-mode speech still never becomes a turn", sent, [])
check("...and mode stays text", sess_quiet.mode, ui.TEXT)

# The live partial renders in voice mode. In text mode it no longer does —
# text mode is named-only now (`_adopt_mode` mirrors `CFG.MUTE`), and
# named-only has always withheld the partial: it's content, same as the
# words themselves, and a room conversation typing itself into the input
# bar is the addendum's §A failure in miniature (`_on_chunk`). That applies
# just as much to your own voice heard while typing as to someone else's.
s._on_chunk("this is a reasonably long partial transcript of speech")
check("text mode withholds the live partial — it's named-only now",
      s._partial, "")
s.ui.set_mode(ui.VOICE, announce=False)
s._on_chunk("and voice mode shows it")
check("voice mode shows it", s._partial, "and voice mode shows it")

# Only the SEND is queued. Sending inline would freeze the box for the length
# of the model turn — but the echo must not wait for the worker with it. It
# used to: the worker's first act was `ui.speaker`, and the worker spends whole
# turns inside `_send_turn`, so a line typed into a long turn stayed invisible
# until that turn closed. Pasted into a 44-second tool-heavy turn that read as
# a message which never landed, and got pasted twice more. Nothing here starts
# the worker thread, so a line on screen at this point can only have come from
# `_on_typed_line` itself.
before = len(s.ui.lines)
s._on_typed_line("what does the retry loop do?")
check("typed line queued for the worker", s._typed_q.qsize(), 1)
check("...and echoed at enqueue, not at dequeue",
      any("retry loop" in line for _, line in s.ui.lines[before:]), True)


# Typing is an instruction, so it gets a spoken interruption's priority: it
# stops the mouth and ends the turn in flight, through the same `_on_keystroke`
# the terminal has always called on your first keystroke. Only the browser
# lacked this — voice preempted, typing waited its turn.
class _FakeBridge:
    alive = True

    def __init__(self) -> None:
        self.interrupts = 0

    def interrupt(self) -> None:
        self.interrupts += 1


s.bridge = _FakeBridge()
s._turn_active.set()
s._interrupted.clear()
s._on_typed_line("no, stop — do this instead")
check("a typed line interrupts the turn in flight", s.bridge.interrupts, 1)
check("...and the turn is marked interrupted", s._interrupted.is_set(), True)
check("...and it still reached the queue", s._typed_q.qsize(), 2)

# Machine-composed text is not an instruction. An attachment note tells the
# NEXT turn a file exists; cutting a running reply off for it would be a
# surprise nobody asked for.
s._interrupted.clear()
s._on_typed_line("[file attached from the browser: notes.md]", preempt=False)
check("an attachment note does not preempt", s.bridge.interrupts, 1)
check("...but is still echoed and queued", s._typed_q.qsize(), 3)


# The browser's `say` is the same door, not a quieter one — that asymmetry was
# the whole defect: `_on_keystroke` was wired to the terminal alone, so voice
# preempted and browser typing waited. Driven through the REAL act closure the
# state server calls, with the conversation callback the browser is pushed
# from, so nothing about the wiring is taken on trust.
pushed: list[str] = []
s.ui.on_conversation = lambda kind, payload: pushed.append(str(payload.get("text", "")))
acts: dict = {}
# The uploads wipe at the end of registration is real, and this process shares
# a home directory with a live session — point it somewhere disposable first.
from vori.state import server as state_server                        # noqa: E402
state_server.UPLOAD_DIR = tempfile.mkdtemp(prefix="vori-test-uploads-")
s._state_register_acts(SimpleNamespace(register_act=acts.__setitem__))

s._interrupted.clear()
s.bridge.interrupts = 0
ok, why = acts["say"]({"text": "the report you asked for, pasted"})
check("say acks immediately", (ok, why), (True, "queued"))
check("...having already pushed the line to the browser",
      any("pasted" in line for line in pushed), True)
check("...and interrupted the turn it was typed into", s.bridge.interrupts, 1)

s.ui.on_conversation = None

# Typing must not teach the SPOKEN pause floor. Cut a turn inside the
# continuation window and `_note_for_interruption` penalises the floor — the
# evidence being that we called the end of a sentence too early. A keystroke
# is not that evidence, and it arrives far more often than a spoken barge
# does, so left unguarded a fast typist would lengthen the user's own voice endpoint
# one message at a time, from a channel that has no endpoint in it at all.
penalties: list = []
s._cutoff_rhythm = lambda token=0, **kw: penalties.append(token)
s._last_turn_at = clock.now()          # squarely inside CONTINUATION_GRACE_MS
s._first_text_at = None
s._pending_interruption = None
s._interrupted.clear()
s._on_typed_line("and one more thing")
check("a typed interrupt leaves the spoken pause floor alone", penalties, [])

s._pending_interruption = None
s._interrupted.clear()
s._preempt_turn()
check("...while a spoken one in the same window still learns from it",
      len(penalties), 1)

s._turn_active.clear()
s.bridge = None

# The mic is never closed by a mode change. This is the two-way-flow rule, and
# it is the difference between this design and the one it replaced.
check("no close_input on the ears path", s.ears, None)   # no_ears: nothing to close
s.ui.set_mode(ui.TEXT, announce=False)
check("still nothing torn down on switching to text", s.ears, None)

# The collapsed key (docs: mute/unmute — voice/text, either way): one action,
# flips whatever the current state is. There is nothing beside mode for it to
# remember to also flip — the key IS the speaker's switch (modeone).
s_key = VoiceSession(no_ears=True)
s_key._register_commands()
s_key.ui.set_mode(ui.VOICE, announce=False)
toggle = s_key.ui.key_actions["f4"]

toggle()
check("the key flips voice → text", s_key.mode, ui.TEXT)
check("...by turning the speaker off, which is all that happened",
      s_key.mouth.muted, True)
toggle()
check("...and the same key flips text → voice", s_key.mode, ui.VOICE)
check("...speaker back on", s_key.mouth.muted, False)


# state/58 (docs/decisions/0034): text mode stops reaching Kokoro at all,
# and the reply commits to the transcript whole and unhighlighted instead
# of queuing as a forecast to be lit against playback that will never
# happen — see `_display_reply_sentences`.
sess_reply = VoiceSession(no_ears=True)
sess_reply.ui.set_mode(ui.TEXT, announce=False)
said_to_mouth: list[str] = []
# `muted=True`, and it has to be: mode is READ off this object now, so a
# stub mouth handed to a text-mode session while claiming an unmuted
# speaker would not be a stub, it would be a different session.
sess_reply.mouth = SimpleNamespace(
    say=lambda text: said_to_mouth.append(text), stop=lambda *a, **k: None,
    is_speaking=False, muted=True, delivery_fault=lambda: "")
sess_reply._emit("The build finished cleanly.")
check("text mode never hands the reply to Kokoro", said_to_mouth, [])
check("...and it never sits in the forecast queue either",
      sess_reply.ui.pending, [])
check("...it lands straight in the transcript",
      any("build finished cleanly" in text
          for kind, text in sess_reply.ui.lines if kind == "claude"),
      True)

# The same reply in voice mode is untouched by any of this — text mode's
# shortcut must not leak into the mode it doesn't apply to.
sess_voice = VoiceSession(no_ears=True)
sess_voice.ui.set_mode(ui.VOICE, announce=False)
said_to_mouth2: list[str] = []
sess_voice.mouth = SimpleNamespace(
    say=lambda text: said_to_mouth2.append(text), stop=lambda *a, **k: None,
    is_speaking=False, muted=False, delivery_fault=lambda: "")
sess_voice._emit("The build finished cleanly.")
check("voice mode still hands the reply to Kokoro",
      said_to_mouth2 != [], True)
check("...and still queues it as a forecast first",
      any("build finished cleanly" in p for p in sess_voice.ui.pending),
      True)

# The browser can't tell a text-mode line from a spoken one without a flag
# on the wire — a text-mode reply renders as markdown, a spoken one renders
# as the sentence-joined spoken paragraph (Conversation.tsx). `mark_spoken`
# is the one call `_display_reply_sentences` makes for the ordinary
# text-mode path, and it must stamp the wire entry.
check("a text-mode reply is stamped markdown on the wire",
      any(e.get("markdown") for e in sess_reply.ui.conversation.lines
          if e["kind"] == "claude"),
      True)
check("a spoken reply carries no markdown stamp",
      any(e.get("markdown") for e in sess_voice.ui.conversation.lines
          if e["kind"] == "claude"),
      False)

# speakable() is TTS enforcement (speech_filter.py's own words): it exists
# to stop a stray heading or fenced block from being read character by
# character, and it deletes fences/tables outright rather than merely
# de-marking them. The text-mode prompt tells the model directly that
# inline structure is fine there ("Voice's ban on all of that is lifted
# here") — so `_emit` must not run that filter against a text-mode turn, or
# the structure the model was just told it could use is destroyed before it
# ever reaches the wire.
sess_structured = VoiceSession(no_ears=True)
sess_structured.ui.set_mode(ui.TEXT, announce=False)
sess_structured.mouth = SimpleNamespace(
    say=lambda text: None, stop=lambda *a, **k: None,
    is_speaking=False, muted=True, delivery_fault=lambda: "")
sess_structured._emit("## Findings\n\n- first item\n- second item")
claude_text = " ".join(e["text"] for e in sess_structured.ui.conversation.lines
                        if e["kind"] == "claude")
check("text mode keeps the heading marker", "## Findings" in claude_text, True)
check("...and the bullet markers", "- first item" in claude_text, True)

sess_structured_voice = VoiceSession(no_ears=True)
sess_structured_voice.ui.set_mode(ui.VOICE, announce=False)
sess_structured_voice.mouth = SimpleNamespace(
    say=lambda text: None, stop=lambda *a, **k: None,
    is_speaking=False, muted=False, delivery_fault=lambda: "")
sess_structured_voice._emit("## Findings\n\n- first item\n- second item")
check("voice mode still strips the heading marker, exactly as before",
      any("##" in p for p in sess_structured_voice.ui.pending), False)
check("...and the bullet marker",
      any("- first item" in p for p in sess_structured_voice.ui.pending), False)
check("...though the words survive, de-marked",
      any("first item" in p for p in sess_structured_voice.ui.pending), True)


# response-modes §2.3.1/§2.3.3/§2.3.4: a mid-turn switch, in both
# directions. `_marker_mode`/`_turn_render_mode` are set up by hand to
# stand in for a turn `_send_turn` already started — no bridge or model is
# needed to drive `_emit` directly.

# Voice → text mid-turn: speech stops on the very next sentence (§2.3.1,
# already covered above via live `self.mode` — this pins the SAME
# behaviour now that the gate reads the latched `_turn_render_mode`), the
# turn is marked mixed for the dreamer (§2.3.3), and flipping the speaker
# back ON before the turn ends does NOT resume speech — the switch latches
# for the rest of the turn rather than tracking the speaker live.
sess_v2t = VoiceSession(no_ears=True)
sess_v2t.ui.set_mode(ui.VOICE, announce=False)
said_v2t: list[str] = []
sess_v2t.mouth = SimpleNamespace(
    say=lambda text: said_v2t.append(text), stop=lambda *a, **k: None,
    is_speaking=False, muted=False, delivery_fault=lambda: "")
sess_v2t._marker_mode = ui.VOICE
sess_v2t._turn_render_mode = ui.VOICE
sess_v2t._turn_mixed_mode = False

sess_v2t._emit("First sentence, said before any switch.")
check("voice turn, no switch yet: spoken", said_v2t, ["First sentence, said before any switch."])
check("...and not marked mixed yet", sess_v2t._turn_mixed_mode, False)

sess_v2t.ui.set_mode(ui.TEXT, announce=False)   # mid-turn switch
sess_v2t._emit("Second sentence, after switching to text.")
check("voice-to-text mid-turn: the new sentence is not spoken",
      said_v2t, ["First sentence, said before any switch."])
check("...it lands in the transcript as text instead",
      any("Second sentence" in text for kind, text in sess_v2t.ui.lines
          if kind == "claude"), True)
check("...and the turn is now marked mixed", sess_v2t._turn_mixed_mode, True)

sess_v2t.ui.set_mode(ui.VOICE, announce=False)  # speaker back on, same turn
sess_v2t._emit("Third sentence, after the speaker came back on.")
check("flipping the speaker back on mid-turn does not resume speech",
      said_v2t, ["First sentence, said before any switch."])
check("...the third sentence still renders as text",
      any("Third sentence" in text for kind, text in sess_v2t.ui.lines
          if kind == "claude"), True)

# Text → voice mid-turn: the OPPOSITE of the above (§2.3.4). The turn
# started text and must finish as text even once the speaker comes back on
# — nothing is spoken until the NEXT turn — and because the output never
# actually mixed registers, this is not marked mixed the way the
# voice-to-text case is.
sess_t2v = VoiceSession(no_ears=True)
sess_t2v.ui.set_mode(ui.TEXT, announce=False)
said_t2v: list[str] = []
sess_t2v.mouth = SimpleNamespace(
    say=lambda text: said_t2v.append(text), stop=lambda *a, **k: None,
    is_speaking=False, muted=True, delivery_fault=lambda: "")
sess_t2v._marker_mode = ui.TEXT
sess_t2v._turn_render_mode = ui.TEXT
sess_t2v._turn_mixed_mode = False

sess_t2v._emit("First sentence, written before any switch.")
check("text turn, no switch yet: not spoken", said_t2v, [])
check("...lands as text", any("First sentence" in text
                              for kind, text in sess_t2v.ui.lines
                              if kind == "claude"), True)

sess_t2v.ui.set_mode(ui.VOICE, announce=False)  # speaker comes on mid-turn
sess_t2v._emit("Second sentence, after the speaker came on mid-turn.")
check("§2.3.4: text-to-voice mid-turn is NOT spoken this turn",
      said_t2v, [])
check("...it still renders as text, same as before the switch",
      any("Second sentence" in text for kind, text in sess_t2v.ui.lines
          if kind == "claude"), True)
check("...and this is NOT marked mixed — the output never actually split",
      sess_t2v._turn_mixed_mode, False)

# The way back: a fresh turn (as `_send_turn` would start it) picks up the
# now-current mode and speaks normally — "next turn speaks."
sess_t2v._marker_mode = sess_t2v.mode
sess_t2v._turn_render_mode = sess_t2v._marker_mode
sess_t2v._turn_mixed_mode = False
check("the mode a fresh turn would latch onto is voice, now that the "
      "speaker is on", sess_t2v._turn_render_mode, ui.VOICE)
sess_t2v._emit("Third sentence, a new turn, speaker already on.")
check("...and that next turn speaks normally", said_t2v,
      ["Third sentence, a new turn, speaker already on."])


# The mixed-mode flag is only ever load-bearing at the point it gets
# written to the dreamer's record — `_log_turn` forwarding it to
# `session_log.record_turn` as `mixed_mode`, and the storage layer writing
# it out (or not) exactly the way `cut` already does. Nothing in this
# codebase reads the field back; this pins the write, not a reader.
import vori.session as _session_mod                                   # noqa: E402
from vori.storage import sessions as _session_log                     # noqa: E402

_recorded: list[dict] = []
_real_record_turn = _session_mod.session_log.record_turn
_session_mod.session_log.record_turn = (
    lambda *a, **k: _recorded.append(k) or _real_record_turn(*a, **k))
try:
    sess_v2t._log_turn("vori", "a mixed reply", cut=False, mixed=True)
    sess_v2t._log_turn("vori", "an ordinary reply", cut=False, mixed=False)
finally:
    _session_mod.session_log.record_turn = _real_record_turn
check("_log_turn forwards mixed=True as mixed_mode=True",
      _recorded[0].get("mixed_mode"), True)
check("_log_turn forwards mixed=False as mixed_mode=False",
      _recorded[1].get("mixed_mode"), False)

import json as _json                                                   # noqa: E402
from vori.storage import paths as _paths                              # noqa: E402
_rows = []
_path = _paths.logs() / _session_log.path_for()
with open(_path) as _f:
    for _line in _f:
        _line = _line.strip()
        if _line:
            _rows.append(_json.loads(_line))
check("the mixed turn's row has mixed_mode: true on disk",
      any(r.get("text") == "a mixed reply" and r.get("mixed_mode") is True
          for r in _rows), True)
check("the ordinary turn's row has no mixed_mode key at all — "
      "refusal side, same as cut",
      any(r.get("text") == "an ordinary reply" and "mixed_mode" not in r
          for r in _rows), True)


# modeone: the speaker IS the mode. Not "a door into" it — the same fact
# spelled two ways, which is why no sequence of calls can make them
# disagree. A real Mouth is fine here: `_set_speaker_mute` only ever
# touches `.muted`, never `.say`.
sess_spk = VoiceSession(no_ears=True)
sess_spk.ui.set_mode(ui.VOICE, announce=False)
sess_spk._set_speaker_mute(True)
check("muting the speaker IS text mode", sess_spk.mode, ui.TEXT)
check("...and the interface reads the same thing", sess_spk.ui.mode, ui.TEXT)
sess_spk._set_speaker_mute(False)
check("unmuting the speaker IS voice mode", sess_spk.mode, ui.VOICE)
check("...and the interface reads the same thing", sess_spk.ui.mode, ui.VOICE)

# The strong form, driven through every door the program has. Whatever the
# door, whatever the order, `mode` and the speaker agree — because there is
# only one of them. This is the assertion the old design could not make.
sess_inv = VoiceSession(no_ears=True)
sess_inv._register_commands()
disagreed: list[str] = []


def _pin(label: str) -> None:
    if (sess_inv.mode == ui.TEXT) != sess_inv.mouth.muted:
        disagreed.append(f"{label}: mode={sess_inv.mode} "
                         f"speaker_muted={sess_inv.mouth.muted}")
    if sess_inv.ui.mode != sess_inv.mode:
        disagreed.append(f"{label}: interface says {sess_inv.ui.mode}")


for label, act in (
    ("/text", lambda: sess_inv.ui.commands["text"].handler("")),
    ("/voice", lambda: sess_inv.ui.commands["voice"].handler("")),
    ("/mute", lambda: sess_inv._set_mute("on")),
    ("/unmute", lambda: sess_inv._set_mute("off")),
    ("the mute key", sess_inv.ui.key_actions["f4"]),
    ("the mute key again", sess_inv.ui.key_actions["f4"]),
    ("the speaker button", lambda: sess_inv._set_speaker_mute(True)),
    ("the mic button", lambda: sess_inv._set_mic_mute(True)),
    ("the mic button again", lambda: sess_inv._set_mic_mute(False)),
    ("the absence park", lambda: sess_inv._set_speaker_mute(
        True, door="absence")),
    ("the wake word", lambda: sess_inv._wake_to_voice("wake-word")),
    ("typing a line", lambda: sess_inv.ui.set_mode(ui.TEXT, door="typed")),
    ("typing a second one", lambda: sess_inv.ui.set_mode(ui.TEXT,
                                                         door="typed")),
    ("/voice after typing",
     lambda: sess_inv.ui.commands["voice"].handler("")),
):
    act()
    _pin(label)
check("no door can make mode and the speaker disagree", disagreed, [])


# state/micflag: the speaker is the master switch; the mic remembers who
# muted it. `mic_muted_by` in {none, system, user} — and the four chat
# lines are system/status lines only, never spoken (nothing here ever
# touches `mouth.say`).

def _last_line(sess: VoiceSession) -> str:
    return next(t for k, t in reversed(sess.ui.lines) if k == ui.KIND_MARK)


LINE_TEXT_ON = ("   Text mode on. Mic muted with it. Unmute it, or hold "
                "to talk, to dictate.")
LINE_VOICE_SYSTEM = ("   Voice mode on. Mic back on with the speaker. "
                      "Mute it if you need to.")
LINE_VOICE_USER = ("   Voice mode on. Mic stays muted, as you set it. "
                    "Unmute it to speak.")
LINE_VOICE_OPEN = "   Voice mode on."

# 1. Speaker off: mode -> text, mic system-muted, line 1.
sess1 = VoiceSession(no_ears=True)
sess1.ui.set_mode(ui.VOICE, announce=False)
sess1._set_speaker_mute(True)
check("speaker off flips mode to text", sess1.mode, ui.TEXT)
check("...and mutes the mic BY THE SYSTEM", sess1.mic_muted_by, "system")
check("...with the exact line 1", _last_line(sess1), LINE_TEXT_ON)

# 2. In text mode, the mic's own door opens it for dictation: the speaker
# stays muted, mode stays text, and ordinary speech becomes a turn sent
# exactly as a typed line would be — no chat line beyond the toggle itself.
before_lines = len(sess1.ui.lines)
sess1._set_mic_mute(False)
check("unmuting the mic opens it", sess1.mic_muted_by, "none")
check("...and dictation is live", sess1._mic_dictating(), True)
check("...the speaker stays muted", sess1.mouth.muted, True)
check("...mode stays text", sess1.mode, ui.TEXT)
check("...no chat line beyond the toggle itself",
      len(sess1.ui.lines), before_lines)
sent = _run_utterance(sess1, "what's the weather like")
check("dictated speech is sent exactly as a typed line would be",
      sent, ["what's the weather like"])
check("...still in text mode", sess1.mode, ui.TEXT)
check("...the speaker is still muted", sess1.mouth.muted, True)

# 3. Speaker on with a system-muted mic: both come back, line 2.
sess1._set_speaker_mute(False)
check("speaker on returns mode to voice", sess1.mode, ui.VOICE)

sess3 = VoiceSession(no_ears=True)
sess3.ui.set_mode(ui.VOICE, announce=False)
sess3._set_speaker_mute(True)
check("...system-muted going in", sess3.mic_muted_by, "system")
sess3._set_speaker_mute(False)
check("speaker on unmutes a system-muted mic too", sess3.mic_muted_by, "none")
check("...mode is voice", sess3.mode, ui.VOICE)
check("...with the exact line 2", _last_line(sess3), LINE_VOICE_SYSTEM)

# 4. Speaker on with a user-muted mic: the mic stays muted, line 3. Also
# the "unless already muted by the user" half of rule 1: muting the
# speaker again must not overwrite "user" back to "system".
sess4 = VoiceSession(no_ears=True)
sess4.ui.set_mode(ui.VOICE, announce=False)
sess4._set_speaker_mute(True)
sess4._set_mic_mute(False)              # dictate...
sess4._set_mic_mute(True)               # ...then mute it back, by hand
check("a hand-mute is tagged user", sess4.mic_muted_by, "user")
sess4._set_speaker_mute(False)
check("speaker on: a user-muted mic is untouched", sess4.mic_muted_by, "user")
check("...with the exact line 3", _last_line(sess4), LINE_VOICE_USER)
sess4._set_speaker_mute(True)
check("...and muting the speaker again does not relabel it system",
      sess4.mic_muted_by, "user")
check("...still the exact line 1 (mic already muted by the user)",
      _last_line(sess4), LINE_TEXT_ON)

# 5. Speaker on with the mic already open (dictating): left alone, line 4.
sess5 = VoiceSession(no_ears=True)
sess5.ui.set_mode(ui.VOICE, announce=False)
sess5._set_speaker_mute(True)
sess5._set_mic_mute(False)
sess5._set_speaker_mute(False)
check("speaker on leaves an already-open mic open", sess5.mic_muted_by, "none")
check("...dictation was never interrupted", sess5._mic_dictating(), True)
check("...with the exact line 4", _last_line(sess5), LINE_VOICE_OPEN)

# 6. Hold-to-talk: opens the mic only while held, and never marks
# `mic_muted_by` — releasing it must restore exactly what was there.
sess6 = VoiceSession(no_ears=True)
sess6.ui.set_mode(ui.VOICE, announce=False)
sess6._set_speaker_mute(True)
before_flag = sess6.mic_muted_by
check("system-muted before the hold", before_flag, "system")
sess6._set_mic_mute(False, hold=True)   # press
check("holding opens dictation", sess6._mic_dictating(), True)
check("...without touching mic_muted_by", sess6.mic_muted_by, before_flag)
held_sent = _run_utterance(sess6, "quick thing while held")
check("speech during the hold is sent", held_sent, ["quick thing while held"])
sess6._set_mic_mute(True, hold=True)    # release
check("releasing closes dictation again", sess6._mic_dictating(), False)
check("...mic_muted_by is exactly as it was", sess6.mic_muted_by, before_flag)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
