#!/usr/bin/env python3
"""Named-only, the wake word, and the absence detector.
The addendum in test form: muted means
named-only — one state, several doors in, two ways out — and the failure
modes to guard are exactly the ones §E names: a false wake is cheap, a false
reject is you calling a machine's name at it twice, and the absence detector
going quiet while you WERE addressing it is the bug to make auditable.

Run:  .venv/bin/python scripts/test_wake.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-wake-"), "home")

import numpy as np

from vori import addressing, clock, drops, voice_id, wake
from vori.config import CFG
from vori.ears import Ears
from vori.prompts import WAKE_RESUME, advance_active, mode_marker, session_fact
from vori.session import VoiceSession
from vori import ui

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

# Most of this file is about the wake word and the absence door, not
# ADDRESSING — off by default here, so an ordinary utterance doesn't pay
# for (or get judged by) the classifier most of these tests never mock.
# The absence-grace section below arms it deliberately, with a mock.
CFG.ADDRESSING = False


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  wake / named-only / absence\n")

# -- the matcher: addressed, fuzzily, accept-biased ---------------------------
check('the canonical call matches', wake.match("hey ginu"), "")
check('bare name matches — greeting optional', wake.match("Ginu?"), "")
check('waking and asking is one breath',
      wake.match("Hey Ginu, what's the status?"), "what's the status?")
check('the name alone carries a question too',
      wake.match("ginu, are you there"), "are you there")
check("an okay-prefix reads as an address",
      wake.match("okay ginu run the tests"), "run the tests")

# Whisper's renderings, accept-biased per §E: false rejects are the annoying
# direction.
for heard in ("hey genu", "hey gino", "hey jino", "Hey Ginu."):
    check(f"a mangled rendering still wakes: {heard!r}",
          wake.match(heard) is not None, True)

# The renderings that killed it live. These share no STEM with "vori" — the
# recogniser swapped the consonants, not the vowels — so every one of them was
# refused by the prefix match that shipped, and every one of them is a real
# line from a real transcript ("Hey Wori") or a real session ("Woody"). A
# spelling-based matcher cannot be tuned into catching these; that is why the
# test is phonetic. See wake._code.
for heard in ("hey genu", "Hey Genu", "hey jino", "Jino", "hey gino",
              "hey geno", "hey jinu", "hey ginoo", "hey ginu"):
    check(f"the recogniser's mangling still wakes: {heard!r}",
          wake.match(heard) is not None, True)

check("a mangled name carries its question too",
      wake.match("Hey Genu, what's the status?"), "what's the status?")
check("...and so does the flap rendering",
      wake.match("hey Jino run the tests"), "run the tests")
check("a hesitation before a mangled name still wakes",
      wake.match("um, hey genu") is not None, True)

# The third mangling in the log: the leading consonant eaten entirely, "hey
# vori" back as "hey Ori". Nothing phonetic bridges that on its own, so it is
# allowed only in the position right after a greeting — where the next word is
# effectively always the name — and the looseness is confined there.
check("a name with its first sound eaten still wakes after a greeting",
      wake.match("hey inu"), "")
check("...and carries its question", wake.match("Hey Inu, status?"), "status?")
check("...even through a hesitation", wake.match("um, hey inu"), "")
check("but the same truncation with NO greeting stays asleep",
      wake.match("inu"), None)

# The one wake-matcher failure: "hey vori" transcribed as "A worry", refused
# only because
# the article "a" wasn't in _PRE_NAME.
check("the one measured matcher failure: 'A genu' now wakes",
      wake.match("A genu") is not None, True)
check("...same for the lowercase spelling", wake.match("a genu"), "")
check("...and it still carries a question", wake.match("a genu, status?"),
      "status?")
# The bounded false-accept surface: only words that already coded the same
# as the name (§4's "price") pick up one more opener, not a new class of
# word.
check("'a word' does not wake it — 'word' never coded as the name",
      wake.match("a word for it"), None)
check("an ordinary sentence starting with 'a' stays asleep",
      wake.match("a very good idea"), None)
check("...and does not fire on a sentence that opens that way",
      wake.match("inu is a dog breed"), None)
for awake in ("hey already done", "hey early", "hey our plan",
              "hey or something", "hey orange"):
    check(f"the greeting slot is not a free pass: {awake!r}",
          wake.match(awake), None)

# The other half of a fuzzy matcher: it has to stay asleep through ordinary
# speech. These are the near neighbours the sound-classes deliberately do NOT
# merge — every one of them puts a FRONT vowel where the name has a back one,
# or carries a consonant the name does not have. If someone widens _CLASSES,
# this is the list that should stop them.
for awake in ("going home now", "gonna be late", "gene therapy", "genie in a bottle",
              "keen to start", "genuine article", "genius idea", "genre of music",
              "junior dev", "jonah said", "guinea pig", "gin and tonic",
              "ginger beer", "jenny called", "gun control", "join the call",
              "the genome project is done", "generous people agree"):
    check(f"ordinary speech does not wake it: {awake!r}",
          wake.match(awake), None)

# But a mention is not an address, and vocabulary is not the name.
check("a sentence ABOUT ginu does not wake it",
      wake.match("and then the ginu config broke"), None)
check("the name deep in an utterance is a mention, not a call",
      wake.match("I was explaining to them how ginu works"), None)
check("ordinary words sharing the stem stay asleep",
      wake.match("the genome project is done"), None)
check("...even as the first word", wake.match("generous people agree"), None)
check("empty text never wakes", wake.match(""), None)

# -- door 2: the spoken quiet-request ----------------------------------------
for phrase in ("give me a minute", "Hold on.", "stay quiet", "one sec"):
    check(f"a whole-turn request goes quiet: {phrase!r}",
          wake.is_quiet_request(phrase), True)
check("the phrase inside a real sentence is NOT a request",
      wake.is_quiet_request("hold on, that number is wrong"), False)
check("...and neither is a request with a topic attached",
      wake.is_quiet_request("give me a minute on the auth thing"), False)

# -- the muted paths through a session ---------------------------------------
# Mute is the SPEAKER's switch now (modeone), and mode is a read of it —
# there is no flag left to poke. `no_ears=True` starts a session in voice
# mode with the mic closed, so this block opens the mic explicitly first:
# it's about the transition INTO named-only, which needs an open starting
# point to mean anything.
s = VoiceSession(no_ears=True)
before_mode = s.mode
try:
    s.ui.set_mode(ui.VOICE, announce=False)
    s._set_mic_mute(False)

    # The named-only announcement names BOTH ways out — §A's two doors.
    s._set_mute("on")
    check("muting flips mode to text", s.mode, ui.TEXT)
    check("...which is the speaker going off, and nothing else",
          s.mouth.muted, True)
    check("...and it takes the mic with it", s._mic_dictating(), False)
    said = next(t for _, t in reversed(s.ui.lines) if "named-only" in t)
    check("muting says how to come back by voice", CFG.WAKE_WORD in said, True)
    check("...and by key", ui.MUTE_KEY in said, True)

    # While muted, the partial never reaches the screen: content is content.
    s._on_chunk("someone talking in the room")
    check("a muted partial never lands", s._partial, "")
    s._set_mute("off")
    s._on_chunk("you, unmuted")
    check("an open partial still streams", s._partial, "you, unmuted")

    # The hint bar offers the wake word as a way out, pinned like EXIT.
    s._set_mute("on")
    hint = "".join(t for _, t in s.ui._hints(200))
    check('the muted hint bar names the wake word', "hey Ginu" in hint, True)
finally:
    s.ui.set_mode(before_mode, announce=False)

# -- the audio path: not just the matcher --------------------------------------
#
# 148 tests passed the day named-only shipped and the wake word still did not
# work live. Every one of them exercised `wake.match()` on a string that was
# already sitting in a variable — none asked whether a muted mic still hands
# the recogniser anything to match against, or whether a matched transcript
# actually turns into an unmuted, acted-on turn. A green suite that never asks
# those questions is worse than no suite: it says the feature works.
#
# Two seams, same as `test_barge_gate.py` and `test_turntaking.py`: the frame
# source and the models. Everything else — the VAD loop, named-only's effect
# on `busy`, `_process_utterance`'s wake check — is the real code.

import threading as _threading

from vori.ears import Ears


def _muted_utterance_reaches_recogniser() -> bool:
    """Drive the REAL `Ears._listen_loop` with the mic named-only. If frames
    were being dropped, or the endpoint gate never opened while muted, no
    utterance would ever be produced — this is the failure `busy = is_busy()
    and not self.named_only()` (ears.py) exists to prevent."""
    import numpy as np

    frame_ms = CFG.VAD_FRAME / CFG.SAMPLE_RATE * 1000
    rng = np.random.default_rng(0)

    def tone(rms: float) -> "np.ndarray":
        x = rng.standard_normal(CFG.VAD_FRAME).astype(np.float32)
        return (x / float(np.sqrt(np.mean(x**2))) * rms).astype(np.float32)

    quiet, voice = tone(0.002), tone(0.12)
    # warm the noise floor, then speak, then let the gate close on silence.
    need_ms = CFG.END_OF_TURN_SILENCE_MS + 400
    script = (
        [("quiet", quiet)] * 60
        + [("voice", voice)] * 40
        + [("quiet", quiet)] * int(need_ms / frame_ms + 5)
    )
    by_rms = {round(0.002, 6): 0.02, round(0.12, 6): 0.95}

    heard = {"n": 0}
    ears = Ears(
        on_utterance=lambda *a, **k: heard.__setitem__("n", heard["n"] + 1),
        is_output_active=lambda: False,
        is_busy=lambda: False,
        named_only=lambda: True,
        coupled=False,
    )
    ears._speech_prob = lambda frame: by_rms.get(  # type: ignore[assignment]
        round(float(np.sqrt(np.mean(frame.astype(np.float32) ** 2))), 6), 0.0
    )
    ears.transcribe = lambda audio: ("hey ginu", 0.0)  # type: ignore[assignment]

    stream = iter(script)

    def next_frame():
        item = next(stream, None)
        return None if item is None else item[1]

    ears._next_frame = next_frame  # type: ignore[assignment]

    # The learned end-of-turn floor is a live, session-scoped number: a
    # rhythm estimate carried in from anywhere else makes the gate need more
    # trailing silence than the script above supplies, and the utterance
    # never closes. That is a broken harness, not a broken mute gate — the
    # question here is only whether frames flow while muted.
    before = (CFG.RHYTHM, CFG.INCREMENTAL_ASR, CFG.ASR_TAIL)
    CFG.RHYTHM = CFG.INCREMENTAL_ASR = CFG.ASR_TAIL = False
    try:
        ears._running.set()
        t = _threading.Thread(target=ears._listen_loop, daemon=True)
        t.start()
        t.join(timeout=15)
        ears._running.clear()
    finally:
        CFG.RHYTHM, CFG.INCREMENTAL_ASR, CFG.ASR_TAIL = before
    return heard["n"] > 0


check("a muted mic still hands the recogniser a finished utterance",
      _muted_utterance_reaches_recogniser(), True)


def _woken_turn_is_acted_on() -> tuple:
    """Drive the REAL `Session._process_utterance` with a transcript that IS
    the wake word, starting muted. Returns (unmuted, sent_text) — None,
    None if the utterance never made it to a turn at all (dropped before the
    matcher, per the addendum's own routing rule)."""
    import numpy as np
    from types import SimpleNamespace

    # no_ears=True already starts a session in text mode — named-only,
    # since mute is a mirror of it now — so no separate mute step is needed
    # here; this is that same starting point, just under its other name.
    sess = VoiceSession(no_ears=True)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: ("hey ginu, what's the status", 0.0),
        input_level=0.0,
        echo_floor=0.0,
        rhythm=None,
        submit_owner_embed=lambda voice: None,
    )
    sent: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)

    before_endpoint = CFG.SEMANTIC_ENDPOINT
    CFG.SEMANTIC_ENDPOINT = False
    try:
        sess._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32))
        unmuted, said = sess.mode == ui.VOICE, (sent[0] if sent else None)
    finally:
        CFG.SEMANTIC_ENDPOINT = before_endpoint
    return unmuted, said


_unmuted, _said = _woken_turn_is_acted_on()
check("the wake word, heard while muted, unmutes the session", _unmuted, True)
check("...and the remainder is acted on as a real turn",
      _said, "what's the status")

# -- absence: parked only when ignored in an audible room --------------------
def absence_round(*, voiced_after_nudge: bool, nudged: bool = True,
                  absence: bool = True) -> bool:
    """Run one loop pass worth of the absence condition and report whether
    it parked into named-only — asked of `mode`, which is a read of the
    speaker, rather than of a boolean the loop might no-op past."""
    before_absence = CFG.ABSENCE
    sess = VoiceSession(no_ears=True)
    # no_ears starts in voice mode with the mic closed; this round is
    # about the transition INTO named-only, so the mic starts open.
    sess._set_mic_mute(False)
    now = clock.now()
    sess._last_nudge_at = (now - 10) if nudged else 0.0
    sess.ears = SimpleNamespace(
        _last_voiced_at=(now - 5) if voiced_after_nudge else (now - 60),
        quiet_for=0.0,
        # A live (non-dead) capture delivers frames — silence is still
        # frames. The absence detector's gate reads this to
        # tell "audio arrived and was quiet" from "no audio at all".
        frames_since_bind=1, submit_owner_embed=lambda voice: None)
    sess._pacing._unanswered = CFG.OUTBOUND_IGNORED_LIMIT
    CFG.ABSENCE = absence
    t = threading.Thread(target=sess._outbound_loop, daemon=True)
    t.start()
    time.sleep(1.0)
    parked = sess.mode == ui.TEXT
    sess._shutdown.set()
    t.join(timeout=2)
    CFG.ABSENCE = before_absence
    return parked


check("ignored in a talking room → parked into named-only",
      absence_round(voiced_after_nudge=True), True)
check("a silent room stays open — you stepped away, nobody to mishear",
      absence_round(voiced_after_nudge=False), False)
check("never parked before a nudge was ever sent",
      absence_round(voiced_after_nudge=True, nudged=False), False)
check("the whole detector sits behind CFG.ABSENCE",
      absence_round(voiced_after_nudge=True, absence=False), False)

# Unmuting resets the detector's evidence, so waking cannot instantly re-park.
# `text_mode=True` is the starting point: the speaker off, which is the only
# thing named-only can start from now.
s2 = VoiceSession(text_mode=True, no_ears=True)
s2._last_nudge_at = clock.now() - 10
s2._pacing._unanswered = CFG.OUTBOUND_IGNORED_LIMIT
s2._set_mute("off")
check("coming back voids the being-ignored evidence", s2._last_nudge_at, 0.0)
check("...and the unanswered count too", s2._pacing.muted, False)

# -- docs/decisions/0026: the wake word clears the mute for good -------------
# The regression it closes: "hey vori"
# wakes and answers, but the mute stayed on in every sense that mattered — the user
# had to unmute by hand. The shape: the wake succeeds, `CFG.MUTE` genuinely
# clears, and then the room goes named-only again within under a second —
# indistinguishable, from the chair, from the wake never having worked.
#
# The cause was `_set_mute`'s reset (voiding the absence detector's stale
# evidence on the way back to voice) only running for the mute key's own
# door. The wake word flips mode through `ui.set_mode` directly, so if the
# absence detector had already tripped once, `Pacing.muted` — driven by
# `_unanswered`, never touched by the wake path — was STILL true the instant
# the wake matched, and the outbound loop's next 0.4s tick re-parked the mic
# before a second word could land. `_clear_absence_evidence` (called from
# `_adopt_mode`, so every door earns it, not just the mute key) is the fix.


def _wake_voids_stale_absence_evidence_too() -> bool:
    """The exact pre-state of the failure: already named-only, and
    the absence detector had already tripped (two unanswered nudges) before
    the user ever said the wake word. Returns whether the pacing considers itself
    answered — not still primed to re-park — right after the wake lands."""
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.TEXT, announce=False)
    sess._pacing._unanswered = CFG.OUTBOUND_IGNORED_LIMIT
    sess._last_nudge_at = clock.now() - 5
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: ("hey ginu", 0.0),
        echo_floor=0.0, rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None)
    sess._send_turn = lambda text, *a, **k: None
    before = CFG.SEMANTIC_ENDPOINT
    CFG.SEMANTIC_ENDPOINT = False
    try:
        sess._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32))
    finally:
        CFG.SEMANTIC_ENDPOINT = before
    return not sess._pacing.muted


check("a bare wake voids stale absence evidence, not just the mute key",
      _wake_voids_stale_absence_evidence_too(), True)


def _next_utterance_after_a_bare_wake() -> tuple:
    """The actual regression, driven directly rather than inferred from
    state: 'hey ginu' alone unmutes and sends WAKE_RESUME — a
    system-generated turn (`from_user=False`) that deliberately does not
    itself count as the user answering (see `_send_turn`). The very next thing
    the user says has to land as an ordinary turn anyway, not evaporate as
    named-only because nothing reset the door it came through.

    Returns (was_dropped_as_named_only, turns_sent).
    """
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.TEXT, announce=False)
    sess._voiceprint.whose = lambda audio, sr: voice_id.UNKNOWN
    sess._voiceprint.observe_yours = lambda *a, **k: None
    texts = iter(["hey ginu", "yeah, go ahead"])
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: (next(texts), 0.0),
        echo_floor=0.0, rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None)
    sent: list = []
    drops: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    real_drop = sess._drop

    def spy_drop(where, reason, **kw):
        drops.append(reason)
        return real_drop(where, reason, **kw)

    sess._drop = spy_drop
    before = CFG.SEMANTIC_ENDPOINT
    CFG.SEMANTIC_ENDPOINT = False
    try:
        audio = np.zeros(CFG.SAMPLE_RATE, dtype=np.float32)
        sess._process_utterance(audio)   # "hey ginu" — bare wake
        sess._process_utterance(audio)   # the very next thing said
    finally:
        CFG.SEMANTIC_ENDPOINT = before
    named_only_drop = any("not the wake word" in r for r in drops)
    return named_only_drop, sent


_dropped, _sent = _next_utterance_after_a_bare_wake()
check("the utterance right after a wake is not dropped as named-only",
      _dropped, False)
check("...it reaches the model as an ordinary turn",
      _sent, [WAKE_RESUME, "yeah, go ahead"])


def _absence_still_works_after_a_wake() -> bool:
    """The narrowing: waking clears the mute for
    good — no timer re-arms it — but the absence detector keeps full
    authority over what happens AFTER that. This is not the bug above: that
    was stale pre-wake evidence causing an instant false re-park; this is
    the detector earning a genuine, fresh verdict — two real nudges,
    unanswered, with the room audibly talking and not to it — from what
    happens once the wake has already landed. That has to keep working."""
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.TEXT, announce=False)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: ("hey ginu", 0.0),
        echo_floor=0.0, rhythm=None, quiet_for=0.0,
        frames_since_bind=1,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None)
    sess._send_turn = lambda text, *a, **k: None
    before = CFG.SEMANTIC_ENDPOINT
    CFG.SEMANTIC_ENDPOINT = False
    try:
        sess._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32))
    finally:
        CFG.SEMANTIC_ENDPOINT = before
    if sess.mode != ui.VOICE:
        return False  # the wake itself failed; not what this test is about

    # Genuinely ignored, earned AFTER the wake: two unanswered nudges, and
    # voiced room sound after the most recent one.
    sess._pacing._unanswered = CFG.OUTBOUND_IGNORED_LIMIT
    now = clock.now()
    sess._last_nudge_at = now - 10
    sess.ears._last_voiced_at = now - 5
    t = threading.Thread(target=sess._outbound_loop, daemon=True)
    t.start()
    time.sleep(1.0)
    parked = sess.mode == ui.TEXT
    sess._shutdown.set()
    t.join(timeout=2)
    return parked


_before_absence = CFG.ABSENCE
CFG.ABSENCE = True          # the silent park is opt-in now; this tests the opt-in
try:
    _again = _absence_still_works_after_a_wake()
finally:
    CFG.ABSENCE = _before_absence
check("after a wake, the (opt-in) absence detector can still park it again",
      _again, True)

# -- the audio path, while muted ---------------------------------------------
#
# Tests that call `wake.match` can all pass while the wake word is dead in a
# session, because every one of them calls it
# directly. Nothing asserted that a muted microphone still produces a
# transcript, or that the transcript ever reaches the matcher — and that gap
# is exactly where the bug lived: the words came back from Whisper and were
# thrown away one gate earlier, by an acoustic check with nothing to go on.
#
# So this section drives the REAL `Ears._listen_loop` into the REAL session
# utterance path. Only three seams are stubbed, all at the edge: the frame
# source (a device), Silero, and Whisper. The mute gate, the queue, the worker,
# the echo and owner checks and the matcher are the shipping ones.

QUIET_RMS, VOICE_RMS = 0.002, 0.120


def _frame_at(rms: float) -> np.ndarray:
    rng = np.random.default_rng(0)
    x = rng.standard_normal(CFG.VAD_FRAME).astype(np.float32)
    return (x / float(np.sqrt(np.mean(x**2))) * rms).astype(np.float32)


def muted_run(said: str, *, muted: bool = True, whose=voice_id.UNKNOWN,
              while_speaking: bool = False, coupled: bool = False) -> dict:
    """One utterance, through the real listener and the real session.

    `whose` is what the own-voice check says about the clip. UNKNOWN is the
    honest answer for a clip this short; MINE is the misread that killed the
    wake word live — a wake word is under a second of audio, which is where
    pitch and embedding comparisons are least able to separate two speakers,
    and on earphones there is no echo floor to overrule a wrong answer with.

    `while_speaking` puts the mouth in output while the clip is captured,
    which is the one condition under which an echo of ours can exist at all.
    `coupled` is the other half of that condition, and it used to be left at
    the default without anyone saying so. `coupling.detect()` measures whether
    the microphone can hear the speaker — `~/.vori/coupling.json` has the
    MacBook's own speakers at 209× and the user's AirPods at 0.0× — and the
    echo gate asks. On a coupled device our own voice saying the name must not
    wake us; on earphones our own voice cannot reach the microphone at all, so
    a clip containing the name is a person saying it.
    """
    seen = {"vad": 0, "asr": 0, "matched": [], "turns": [], "utterances": 0}

    before = (CFG.INCREMENTAL_ASR, CFG.ASR_TAIL, CFG.RHYTHM,
              CFG.SEMANTIC_ENDPOINT, wake.match)
    # Deterministic: no background chunk pool, no rolling tail, no learned
    # end-of-turn floor left over from a real evening's session, and no
    # continuation hold — this is about the route, not the endpoint.
    CFG.INCREMENTAL_ASR = CFG.ASR_TAIL = CFG.RHYTHM = False
    CFG.SEMANTIC_ENDPOINT = False

    sess = VoiceSession(no_ears=True)
    # `muted` picks the starting mode through the speaker, which is the
    # only way to pick it — there is no session attribute to poke.
    sess.ui.set_mode(ui.TEXT if muted else ui.VOICE, announce=False)
    if not muted:
        sess._set_mic_mute(False)
    sess._send_turn = lambda text, *a, **k: seen["turns"].append(text)
    sess._voiceprint.whose = lambda audio, sr: whose
    sess._voiceprint.observe_yours = lambda *a, **k: None

    ears = Ears(
        on_utterance=sess._on_utterance,
        on_speech_start=sess._on_speech_start,
        is_output_active=lambda: while_speaking,
        is_busy=lambda: while_speaking,
        on_chunk=sess._on_chunk,
        coupled=coupled,
    )
    sess.ears = ears

    # -- seam 1: Silero. Keyed to the frame's level, not to call order. ------
    levels = {round(QUIET_RMS, 6): 0.02, round(VOICE_RMS, 6): 0.95}

    def speech_prob(frame: np.ndarray) -> float:
        seen["vad"] += 1
        return levels.get(
            round(float(np.sqrt(np.mean(frame.astype(np.float32) ** 2))), 6), 0.0)

    ears._speech_prob = speech_prob

    # -- seam 2: Whisper. --------------------------------------------------
    def transcribe(audio: np.ndarray) -> tuple[str, float]:
        seen["asr"] += 1
        return said, 0.0

    ears.transcribe = transcribe

    # -- seam 3: the device. A quiet room, a sentence, then silence. --------
    def supply():
        for rms, n in ((QUIET_RMS, 40), (VOICE_RMS, 40), (QUIET_RMS, 80)):
            frame = _frame_at(rms)
            for _ in range(n):
                yield frame

    stream = supply()
    ears._next_frame = lambda: next(stream, None)

    # The matcher, watched rather than replaced: the question this section
    # exists to answer is whether it is ever ASKED.
    real_match = wake.match_ex

    def spy_match(text, name=None, **kw):
        seen["matched"].append(text)
        return real_match(text, name, **kw)

    wake.match_ex = spy_match

    real_utterance = sess._on_utterance

    def count_utterance(*a, **k):
        seen["utterances"] += 1
        return real_utterance(*a, **k)

    sess._on_utterance = ears.on_utterance = count_utterance

    try:
        threading.Thread(target=sess._utterance_worker, daemon=True).start()
        ears._running.set()
        t = threading.Thread(target=ears._listen_loop, daemon=True)
        t.start()
        t.join(timeout=20)
        ears._running.clear()
        # The listener hands off to a worker thread; wait for it to finish
        # with the utterance rather than for a fixed sleep.
        deadline = time.time() + 10
        while sess._utt_pending and time.time() < deadline:
            time.sleep(0.02)
        seen["muted_after"] = not sess._mic_dictating()
    finally:
        sess._shutdown.set()
        (CFG.INCREMENTAL_ASR, CFG.ASR_TAIL, CFG.RHYTHM,
         CFG.SEMANTIC_ENDPOINT, wake.match) = before
    return seen


# The live shape, and the one that was broken: muted, the room quiet, nothing
# playing, and a sub-second clip the own-voice check misreads as ours.
r = muted_run("hey ginu", whose=voice_id.MINE)
check("muted, the mic is still capturing and the VAD still sees frames",
      r["vad"] > 0, True)
check("...and a muted utterance still closes and reaches the session",
      r["utterances"], 1)
check("...and is still transcribed — the name has to exist as words",
      r["asr"], 1)
check("the transcript reaches the wake matcher, not a gate before it",
      r["matched"], ["hey ginu"])
check("a bare wake word clears the mute", r["muted_after"], False)
check("...and the parked turn is picked back up",
      [t == WAKE_RESUME for t in r["turns"]], [True])

# Waking and asking in one breath, through the same misreading check.
r = muted_run("hey ginu, what's the status", whose=voice_id.MINE)
check("waking and asking survives the same path", r["muted_after"], False)
check("...and the remainder is what gets asked",
      r["turns"], ["what's the status"])

# The check the reordering must NOT have thrown away: while we are actually
# talking, and on a device whose microphone can hear our speaker, our own voice
# saying the name is an echo and must not wake us.
r = muted_run("hey ginu", whose=voice_id.MINE, while_speaking=True,
              coupled=True)
check("our own voice saying the name while we talk does not wake us",
      r["muted_after"], True)
check("...and it never becomes a turn", r["turns"], [])

# The same clip on earphones, which is where the user actually works. `coupled=False`
# is what the probe measured for the user's AirPods — 0.0×, the microphone cannot hear
# the speaker — so there is no echo of ours for this to be, whatever pitch says
# about it, and saying the name has to work. This is the failure in
# its smallest form: the own-voice check ruling on audio it cannot have heard.
r = muted_run("hey ginu", whose=voice_id.MINE, while_speaking=True,
              coupled=False)
check("...but on earphones the same clip is a person, and wakes us",
      r["muted_after"], False)

# The live failure, end to end: muted, and the recogniser writes the name
# down wrong. Everything above this line proves the STRING wakes; these prove
# the whole muted path does, on the exact transcripts that were reported dead.
for heard in ("hey genu", "hey jino", "hey gino"):
    r = muted_run(heard, whose=voice_id.MINE)
    check(f"muted, a mangled name still clears the mute: {heard!r}",
          r["muted_after"], False)
    check("...and the parked turn is picked back up",
          r["turns"], [WAKE_RESUME])

r = muted_run("Hey Genu, what's the status", whose=voice_id.MINE)
check("waking and asking, mangled, through the whole path",
      (r["muted_after"], r["turns"]), (False, ["what's the status"]))

# And named-only is still named-only: a room conversation evaporates.
r = muted_run("so then the kettle was empty again")
check("a muted utterance that isn't the name stays swallowed",
      r["muted_after"], True)
check("...and never becomes a turn", r["turns"], [])
check("...but it was still transcribed and offered to the matcher",
      (r["asr"], r["matched"]), (1, ["so then the kettle was empty again"]))

# -- every other way the mic goes quiet, and whether wake survives it --------
#
# The matcher being right is half the bug. The other half is whether the
# utterance carrying it reaches the matcher at all, from EVERY state that
# stops the session listening — including the ones the user never asked for.
# Four doors go named-only (F4/`/mute`, the spoken quiet-request, the absence
# detector, and `--mute` at launch) and they all land in the same state, which
# the muted_run cases above cover. What follows is the states that are not
# named-only, where the risk is a consumer that swallows audio without ever
# asking the wake question.

# Text mode. The mic never closes, but speech stops creating turns — and if
# the session is ALSO muted, the mute branch has to win, or a muted text-mode
# session is one with no way back in by voice at all.
_before = (CFG.SEMANTIC_ENDPOINT,)
try:
    CFG.SEMANTIC_ENDPOINT = False
    r = muted_run("hey genu", whose=voice_id.MINE)
    check("text mode does not outrank named-only on the way in",
          r["matched"], ["hey genu"])
finally:
    (CFG.SEMANTIC_ENDPOINT,) = _before


def _continuation_returns_a_muted_utterance() -> bool:
    """The queue's SECOND consumer.

    `_await_continuation` also pulls from `_utt_q`, to catch the case where a
    dangling sentence turns out to have more coming. It has no wake check. So
    if the session goes named-only while it is holding — F4, or the absence
    detector firing mid-hold — the next utterance is consumed there, appended
    to a turn nobody wants, and the "hey ginu" inside it is never asked about.
    A bounded window, but the window is exactly when you'd be reaching for the
    name: something just went quiet on you.

    Returns whether the item survived on the queue for the worker to route.
    """
    import queue as _queue

    sess = VoiceSession(no_ears=True)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: ("hey genu", 0.0),
        submit_owner_embed=lambda voice: None)
    before = (CFG.CONTINUATION_SILENCE_MS,)
    CFG.CONTINUATION_SILENCE_MS = 2000
    payload = (np.zeros(16, dtype=np.float32), False, 0.0, [], 0)
    try:
        # named-only, the way the session actually gets there: the speaker
        # goes off and takes the mic with it.
        sess._set_speaker_mute(True)
        with sess._utt_lock:
            sess._utt_pending += 1
        sess._utt_q.put(payload)
        sess._await_continuation("so I was thinking", 0.0, clock.now(), 1.0, 0)
        try:
            return sess._utt_q.get_nowait() == payload
        except _queue.Empty:
            return False
    finally:
        sess._shutdown.set()
        (CFG.CONTINUATION_SILENCE_MS,) = before


check("a mute mid-hold hands the utterance back, unread, to the wake path",
      _continuation_returns_a_muted_utterance(), True)


# The owner gate is the last thing that can refuse a wake word, and it judges
# sound. A wake word is the shortest clip the system ever hears, which is
# where a speaker embedding is worst — and a wrong "not the owner" there is a
# named-only state the owner cannot speak their way out of. So below
# OWNER_MIN_WAKE_SECONDS it abstains instead of judging.
_sess = VoiceSession(no_ears=True)
_before = (CFG.OWNER_VERIFY, CFG.OWNER_MIN_WAKE_SECONDS)
try:
    CFG.OWNER_VERIFY, CFG.OWNER_MIN_WAKE_SECONDS = True, 1.2
    _sess._owner_open = False
    short = np.zeros(int(0.7 * CFG.SAMPLE_RATE), dtype=np.float32)
    long = np.zeros(int(3.0 * CFG.SAMPLE_RATE), dtype=np.float32)
    accept, why = _sess._check_owner(short, min_seconds=CFG.OWNER_MIN_WAKE_SECONDS)
    check("a sub-second wake clip is abstained on, not judged", accept, True)
    check("...and says so", "too short" in why, True)
    # The ordinary turn path passes no floor, so nothing about gating a real
    # turn has been loosened by the line above.
    check("a full turn is still judged, not waved through",
          _sess._check_owner(long)[1] != "abstain (too short to judge)", True)
finally:
    CFG.OWNER_VERIFY, CFG.OWNER_MIN_WAKE_SECONDS = _before

# -- the absence park's grace window (the fix this file's docstring names) --
# The absence park could
# never be caught wrong, because parking made the session deaf to the one
# thing that would prove it wrong — the user talking. The window is armed
# directly here (`_arm_absence_grace`/setting `_absence_grace_until`
# by hand) rather than by waiting out ABSENCE_GRACE_SECONDS in real time.

def _grace_round(*, grace_open: bool, echo: bool = False,
                 addressing_verdict=None) -> tuple:
    """Drive the REAL `_process_utterance` with the session already parked
    by the absence door, and the grace window either open or already
    expired. Returns (unparked, sent_texts, drop_reasons)."""
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.TEXT, announce=False, door="absence")
    sess._absence_grace_until = (
        clock.now() + 30.0 if grace_open else clock.now() - 1.0)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("so, about the settings page", 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        echo_floor=0.0, rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None)
    if echo:
        sess._is_own_echo = lambda text, a, **kw: (True, "our voice (test)")
    sent: list = []
    drops: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    real_drop = sess._drop

    def spy_drop(where, reason, **kw):
        drops.append(reason)
        return real_drop(where, reason, **kw)

    sess._drop = spy_drop
    before_addr = CFG.ADDRESSING
    if addressing_verdict is not None:
        CFG.ADDRESSING = True
        sess._addressing = SimpleNamespace(
            judge=lambda window, text, name=None: addressing_verdict)
    before_endpoint = CFG.SEMANTIC_ENDPOINT
    CFG.SEMANTIC_ENDPOINT = False
    try:
        # during_output=True and mouth silent — the echo path only asks
        # `_is_own_echo` when one of the two says our audio could still be
        # in the room, exactly the wake path's own condition.
        sess._process_utterance(
            np.zeros(CFG.SAMPLE_RATE, dtype=np.float32), echo)
    finally:
        CFG.SEMANTIC_ENDPOINT = before_endpoint
        CFG.ADDRESSING = before_addr
    return sess.mode == ui.VOICE, sent, drops


_unparked, _sent, _drops = _grace_round(grace_open=True)
check("real speech inside the grace window un-parks the session",
      _unparked, True)
check("...and is processed as an ordinary turn, not swallowed",
      _sent, ["so, about the settings page"])

_unparked, _sent, _drops = _grace_round(grace_open=False)
check("the same speech, after the window has expired, does not un-park",
      _unparked, False)
check("...it is swallowed exactly as named-only speech always was",
      _sent, [])
check("...and says so on disk", "named-only" in (_drops[-1] if _drops else ""),
      True)

_unparked, _sent, _drops = _grace_round(grace_open=True, echo=True)
check("ginu's own echo, inside the window, does not un-park it",
      _unparked, False)
check("...never reaches a turn", _sent, [])
check("...and the drop names the echo gate, not a generic refusal",
      "own echo" in (_drops[-1] if _drops else ""), True)

# The better judge, when it can answer, outranks presence alone.
_unparked, _sent, _drops = _grace_round(
    grace_open=True,
    addressing_verdict=addressing.Verdict(addressed=False, kind="chat"))
check("ADDRESSING saying 'not addressed' overrides presence — no un-park",
      _unparked, False)
check("...and the words never become a turn", _sent, [])

_unparked, _sent, _drops = _grace_round(
    grace_open=True,
    addressing_verdict=addressing.Verdict(addressed=True, kind="work"))
check("ADDRESSING saying 'addressed' un-parks same as the presence fallback",
      _unparked, True)
check("...and the turn goes through", _sent, ["so, about the settings page"])

# -- named_since: which door, on every drop row (notes/... §1) ---------------
#
# The observability gap the analyst named as its top recommendation: only
# the absence door ever recorded its own entry. Every drop made while
# named-only now carries `named_since`, sourced from whichever `set_mode`
# call actually put the session there.

_sess = VoiceSession(no_ears=True)
_sess.ui.set_mode(ui.VOICE, announce=False)     # no_ears boots muted; open it
_sess.ui.set_mode(ui.TEXT, announce=False, door="absence")
check("a door into named-only is recorded on the session",
      _sess._named_since and _sess._named_since["door"], "absence")
_rows: list = []
_real_record = drops.record
drops.record = lambda where, reason, text="", **f: _rows.append(f)
try:
    _sess._drop("test", "named-only — not the wake word", text="x")
finally:
    drops.record = _real_record
check("...and rides along on the drop row",
      _rows[-1].get("named_since", {}).get("door"), "absence")

_sess2 = VoiceSession(no_ears=True)
_sess2.ui.set_mode(ui.VOICE, announce=False)
_sess2.ui.set_mode(ui.TEXT, announce=False, door="mute-key")
check("a different door names itself too",
      _sess2._named_since["door"], "mute-key")

_sess2.ui.set_mode(ui.VOICE, door="wake-word")
check("waking clears it — the next drop, if any, carries no stale door",
      _sess2._named_since, None)

# -- the session fact: plain, coarse, never a trigger ------------------------
noon = time.mktime((2026, 8, 18, 12, 30, 0, 0, 0, -1))
check("a fresh session gives only the time of day",
      session_fact(noon - 120, noon), "afternoon")
check("a long session names its length, coarsely",
      session_fact(noon - 135 * 60, noon), "active 2h 15m since last 30m+ break (the user comes and goes; not continuous work), afternoon")
late = time.mktime((2026, 8, 18, 23, 30, 0, 0, 0, -1))
check("late night reads as late night",
      session_fact(late - 5 * 3600, late), "active 5h 00m since last 30m+ break (the user comes and goes; not continuous work), late night")

check("a 20h-old process with a fresh run reads as short, not 20h",
      session_fact(noon - 120, noon), "afternoon")
check("a gap over 30m starts a new active run",
      advance_active(100.0, 200.0, 200.0 + 31 * 60), 200.0 + 31 * 60)
check("a gap under 30m continues the run",
      advance_active(100.0, 200.0, 200.0 + 29 * 60), 100.0)
check("first input starts a run", advance_active(100.0, 0.0, 500.0), 500.0)

marker = mode_marker("voice", fact="2h 15m in, late night")
check("the fact rides the turn marker", "2h 15m in, late night" in marker, True)
check("...after the mode, one bracket", marker.startswith("[mode: voice"), True)
check("no fact, no clutter", mode_marker("voice"), "[mode: voice]")

# -- the loose tier: near-sounding names, soft wake -
check("'hey genie' is a loose wake", wake.match_ex("Hey genie!"), ("", True))
check("'hi, genie' is a loose wake", wake.match_ex("Hi, genie."), ("", True))
check("'hey genie' / 'hay gonna' are loose wakes",
      [wake.match_ex(t)[1] for t in ("hey genie", "hay gonna", "hey gunny")],
      [True, True, True])
check("'hi genu' still wakes (exact tier)", wake.match_ex("hi genu"), ("", False))
check("exact is untouched: 'hey ginu' is not loose",
      wake.match_ex("hey ginu, status?"), ("status?", False))
check("plain match() stays exact-only — 'hey genie' is not the word",
      wake.match("hey genie"), None)
check("a bare 'genie' never wakes, even loosely",
      wake.match_ex("genie, come here"), (None, False))
check("'hey everybody' stays muted", wake.match_ex("Hey everybody, are you there?"),
      (None, False))
check("'have a look' stays muted", wake.match_ex("have a look at this"), (None, False))


def _wake_round(text: str, *, addressing_verdict=None):
    """Muted session, one utterance through the REAL `_process_utterance`.
    Returns (session, sent_texts)."""
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.TEXT, announce=False, door="mute-key")
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: (text, 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        echo_floor=0.0, rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None)
    sent: list = []
    sess._send_turn = lambda t, *a, **k: sent.append(t)
    before = (CFG.ADDRESSING, CFG.SEMANTIC_ENDPOINT)
    if addressing_verdict is not None:
        CFG.ADDRESSING = True
        sess._addressing = SimpleNamespace(
            judge=lambda window, t, name=None: addressing_verdict)
    CFG.SEMANTIC_ENDPOINT = False
    try:
        sess._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32), False)
    finally:
        CFG.ADDRESSING, CFG.SEMANTIC_ENDPOINT = before
    return sess, sent


_YES = addressing.Verdict(addressed=True, kind="work")
_NO = addressing.Verdict(addressed=False, kind="chat")

_s, _sent = _wake_round("hi genu")
check("'hi genu' unmutes (exact tier, as today)", _s.mode, ui.VOICE)
for _t in ("Hey everybody, are you there?", "have a look at this"):
    _s, _sent = _wake_round(_t, addressing_verdict=_YES)
    check(f"{_t!r} stays muted and silent", (_s.mode, _sent), (ui.TEXT, []))

_s, _sent = _wake_round("Hey ginu")
check("an exact wake unmutes at once and speaks (resume turn)",
      (_s.mode, len(_sent)), (ui.VOICE, 1))

_s, _sent = _wake_round("hey genie, where are the tasks", addressing_verdict=_YES)
check("'hey genie, where are the tasks' unmutes", _s.mode, ui.VOICE)
check("...and answers the question, name stripped",
      _sent, ["where are the tasks"])

_s, _sent = _wake_round("hey genie, did you see the game", addressing_verdict=_NO)
check("'hey genie, did you see the game' stays muted", _s.mode, ui.TEXT)
check("...and silent", _sent, [])

_s, _sent = _wake_round("hey genie, where are the tasks")
check("with no judge to say it was for us, a weak wake stays muted",
      (_s.mode, _sent), (ui.TEXT, []))

_s, _sent = _wake_round("Hey genie!", addressing_verdict=_YES)
check("a bare weak wake does not unmute on the name alone",
      (_s.mode, _sent), (ui.TEXT, []))
check("...it waits for the next utterance", _s._weak_wake_until > clock.now(), True)

_s._weak_wake_until = clock.now() + 5.0
_s.ears.resolve_chunks = lambda futs: ("where are the tasks", 0.0, 0)
CFG.ADDRESSING, _prev = True, CFG.ADDRESSING
_s._addressing = SimpleNamespace(judge=lambda w, t, name=None: _YES)
_prev_ep, CFG.SEMANTIC_ENDPOINT = CFG.SEMANTIC_ENDPOINT, False
_s._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32), False)
CFG.ADDRESSING, CFG.SEMANTIC_ENDPOINT = _prev, _prev_ep
check("...and an addressed next utterance unmutes and is answered",
      (_s.mode, _sent), (ui.VOICE, ["where are the tasks"]))

_s, _sent = _wake_round("Hey genie!", addressing_verdict=_NO)
_s._weak_wake_until = clock.now() + 5.0
_s.ears.resolve_chunks = lambda futs: ("so we planted eight", 0.0, 0)
CFG.ADDRESSING, _prev = True, CFG.ADDRESSING
_s._addressing = SimpleNamespace(judge=lambda w, t, name=None: _NO)
_prev_ep, CFG.SEMANTIC_ENDPOINT = CFG.SEMANTIC_ENDPOINT, False
_s._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32), False)
CFG.ADDRESSING, CFG.SEMANTIC_ENDPOINT = _prev, _prev_ep
check("an unrelated next utterance leaves it muted and silent",
      (_s.mode, _sent), (ui.TEXT, []))

_s, _sent = _wake_round("Hey genie!")
_s._weak_wake_until = clock.now() - 1.0
_s.ears.resolve_chunks = lambda futs: ("where are the tasks", 0.0, 0)
_s._process_utterance(np.zeros(CFG.SAMPLE_RATE, dtype=np.float32), False)
check("a weak wake expires — a late utterance is plain muted speech",
      (_s.mode, _sent), (ui.TEXT, []))

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
