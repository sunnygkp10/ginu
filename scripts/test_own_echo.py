#!/usr/bin/env python3
"""The echo gate keeps the user's sentences and still catches ours.

The gate can bin a whole sentence as `own echo (our voice)` in a room where an
echo is impossible. The conditions, and what this test is built on:

  - `during_output` is false — nothing was playing when the clip was captured,
    so there was no audio of ours in the room to have echoed;
  - the verdict comes from the bare `our voice` branch, with no score in the
    row, so the enrolled-timbre gate is not involved;
  - the coupling probe reads **0.0×** — the microphone cannot hear the speaker
    at all, as on earphones.

On that device `_calibrate_own_timbre` correctly refuses to fingerprint a
speaker the mic can't hear, so both timbre gates abstain and the verdict falls
to ONE autocorrelation pitch number; and `Ears.echo_floor` stays 0.0 forever,
so the loudness override divided by nothing, `loud` stayed 0.0, and 0.0 read as
"speaker-quiet, therefore ours". The one escape hatch that existed because
pitch is too thin to bet a turn on was disarmed by the same fact that made
pitch the only judge.

So §1 sets that room up honestly — a real `VoicePrint` with a real pitch
reference, and a pitch verdict of MINE on the user's audio — and asserts the
sample sentences survive it anyway. §2 asserts the gate still shuts on the
thing it exists for. §3 is the safety valve: whatever the gate decides, a
sentence with words in it leaves a trace the model can see.

    .venv/bin/python scripts/test_own_echo.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-ownecho-"), "home")

import numpy as np

from vori import drops, ui, voice_id                          # noqa: F401
from vori import session as session_mod
from vori.config import CFG
from vori.session import VoiceSession

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


_tmp = tempfile.mkdtemp(prefix="vori-echo-")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")
CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CFG.DROP_LOG = True
SR = CFG.SAMPLE_RATE


# ---------------------------------------------------------------------------
# audio: pulse trains, because the instrument under test is autocorrelation
# ---------------------------------------------------------------------------
def voiced(f0: float, seconds: float, level: float = 0.10,
           sr: int = SR) -> np.ndarray:
    """A glottal-ish pulse train at `f0` — periodic enough for `estimate_f0`.
    Not speech, and it doesn't need to be: every acoustic test in this path
    reduces the clip to a pitch or a mel-cepstral mean, and a pulse train with
    harmonics gives both a defensible answer. What matters is that the same
    generator makes "the user's voice" and "ours", so the only thing separating them
    is the number this test is about.
    """
    n = int(sr * seconds)
    t = np.arange(n, dtype=np.float32) / sr
    x = np.zeros(n, dtype=np.float32)
    for h in range(1, 12):
        if h * f0 > sr / 2:
            break
        x += (np.sin(2 * np.pi * h * f0 * t) / h).astype(np.float32)
    x += 0.01 * np.random.default_rng(int(f0)).standard_normal(n).astype(np.float32)
    return (x / float(np.sqrt(np.mean(x * x))) * level).astype(np.float32)


# The two references sit apart, and a raised user pitch lands close to ours:
# close enough for the pitch check to get it wrong.
OURS_F0, USER_F0, USER_RAISED_F0 = 200.0, 112.0, 178.0


# ---------------------------------------------------------------------------
# seventeen sample sentences, some fluent and some as a recogniser mangles them
# ---------------------------------------------------------------------------
SWALLOWED = [
    "and when when the bread is out put the tray on the rack you",
    "By the way, what is the name of the blue paint? Can you look it up?",
    "Please give me the list of please give me the length of the "
    "fence. rail you know so it fits",
    "When did you last water the me the basil plant.",
    "Is the ladder going back to the shed today?",
    "Hey, is the ladder going back to the shed today?",
    "Right, you can also sort the BUTON jar basically by... whatever "
    "colour you can put them in one",
    "Yes, pick those, pick those. Wrap them all in paper.",
    "It is still too salty. Just add a potato.",
    "fold in the leaf",
    "No, the train is late.",
    "so No, the kite wants a longer I have to find the string.",
    "lantern battery see if it fits.",
    "I think the map was like the river goes to the mill and "
    "then around the orchard Not that way",
    "the cup the",
    "It's the boat house.",
    "basically sanding but first uh Could you maybe... Could you maybe... "
    "Could you hold... maybe all the clamps",
]

# What we had been saying — none of it resembling the above, which is the
# point: the text test never fires on any of them.
WE_SAID = [
    "I've kicked off the worker in its own worktree and I'll come back when "
    "it lands.",
    "That one is still running the test suite, so give it a minute.",
]


def session(coupled: bool = False, echo_floor: float = 0.0) -> VoiceSession:
    """A real `VoiceSession` with only the devices stubbed.

    `mode` is forced to VOICE: `no_ears=True` otherwise puts the session in
    named-only, where the wake matcher swallows everything before the echo gate
    is ever asked.
    """
    sess = VoiceSession(no_ears=True)
    # `no_ears` closes the MIC, not the speaker (modeone) — so the session
    # is already in voice mode and what has to be undone is named-only.
    sess._set_mic_mute(False)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        input_level=0.0,
        echo_floor=echo_floor,
        coupled=coupled,
        capturing=False,      # `_emit` asks, in voice mode, before it speaks
        mark_alive=lambda: None,          # `_recover_from_sleep`, step 2
        quiet_for=99.0,
        rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    for line in WE_SAID:
        sess._remember_spoken(line)
    return sess


def airpods_voiceprint() -> voice_id.VoicePrint:
    """The machine: a pitch reference and no timbre reference.

    `_mine_emb` is left unset exactly as `_calibrate_own_timbre` leaves it when
    the microphone cannot hear the speaker — so `whose_embedding` abstains,
    `enrolled` is False, and pitch is the only instrument left. That is not a
    contrivance for the test; it is what earphones do.
    """
    vp = voice_id.VoicePrint()
    vp.calibrate_mine(voiced(OURS_F0, 3.0), SR, timbre=False)
    for _ in range(6):
        vp.observe_yours(voiced(USER_F0, 2.0), SR)
    return vp


# ---------------------------------------------------------------------------
# §1 — the seventeen survive a room where pitch says they are ours
# ---------------------------------------------------------------------------
print("\n\033[1m1. nothing was playing, so nothing can be our echo\033[0m")

vp = airpods_voiceprint()
raised = voiced(USER_RAISED_F0, 3.0)

check("the pitch reference exists at all — both sides measured", vp.ready)
check("...and on a raised voice it says OURS, which is the bug's engine",
      vp.whose(raised, SR), voice_id.MINE)

sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp

# Nothing has ever been spoken through this Mouth, so there is no audio of ours
# in the room — the `during_output: false` every one of the eighteen rows
# carried, stated as a machine fact rather than a flag.
check("the mouth has been silent all session", sess.mouth.silent_for,
      float("inf"))

survived, eaten = [], []
for said in SWALLOWED:
    verdict, why = sess._is_own_echo(said, raised, during_output=False)
    (eaten if verdict else survived).append((said, why))

check(f"all {len(SWALLOWED)} swallowed sentences survive the gate",
      len(survived), len(SWALLOWED))
if eaten:
    for said, why in eaten:
        print(f"        still eaten ({why}): {said[:70]!r}")
check("...and the gate says why it abstained, in the row",
      sess._echo_evidence.get("instrument"), "abstain: nothing playing")

# The same clips, on the same machine, while we ARE talking: pitch says ours,
# there IS a source — and it still isn't enough on its own, because on AirPods
# nothing can corroborate it and the words don't match.
sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp
kept = sum(not sess._is_own_echo(s, raised, during_output=True)[0]
           for s in SWALLOWED)
check("...and they survive even mid-reply: pitch alone is not evidence",
      kept, len(SWALLOWED))
check("...which the row now says out loud",
      sess._echo_evidence.get("instrument"), "abstain: pitch alone")

# A clip too short for either instrument to have measured anything.
sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp
verdict, _ = sess._is_own_echo(
    "no wait", voiced(USER_RAISED_F0, 0.2), during_output=True)
check("a clip too short to place is undecidable, not echo", verdict, False)
check("...and says so", sess._echo_evidence.get("instrument"),
      "abstain: too short to place")

# The adjacent hole audit and never closed: `_mine_emb`
# survives a device change. Start on the MacBook's speakers, where the timbre
# reference is legitimately built through the mic; plug earphones in mid-session
# and that speaker-era fingerprint is still there, still `enrolled`, still
# deciding — over a room that now has no echo path at all. It used to decide
# alone. It doesn't any more.
stale = voice_id.VoicePrint()
stale.calibrate_mine(voiced(OURS_F0, 3.0), SR, timbre=True)
for _ in range(6):
    stale.observe_yours(voiced(USER_F0, 2.0), SR)
stale._enrolled = True
check("a speaker-era timbre reference is still enrolled after the swap",
      stale.enrolled)
check("...and still calls a raised voice ours",
      stale.whose_embedding(raised, SR)[0], voice_id.MINE)

sess = session(coupled=False, echo_floor=0.0)     # ...but we're on earphones now
sess._voiceprint = stale
verdict, _ = sess._is_own_echo(SWALLOWED[1], raised, during_output=True)
check("a stale timbre reference no longer bins a turn on its own",
      verdict, False)
check("...and names the instrument it overruled",
      sess._echo_evidence.get("instrument"), "abstain: timbre alone")


# ---------------------------------------------------------------------------
# §2 — and the gate still shuts on the thing it exists for
# ---------------------------------------------------------------------------
print("\n\033[1m2. a real feedback loop is still caught\033[0m")

# Our own sentence, coming back off the MacBook's speakers. `coupling.json` has
# that device at 209× — the mic hears it plainly, which is why this gate is not
# simply switched off on the strength of §1. The wording is Whisper-garbled
# rather than verbatim — real echo transcripts of our own speech land here
# more often than not — but it still carries enough of WE_SAID to clear
# ECHO_ACQUIT_TEXT_FLOOR (§4), which is what a real, if imperfectly heard,
# echo of ours looks like rather than the 0.006/0.179 the false positives had.
ours = voiced(OURS_F0, 3.0, level=0.03)
sess = session(coupled=True, echo_floor=0.02)
sess._voiceprint = vp

verdict, why = sess._is_own_echo(
    "still running the shape of it, roughly, though it may shift", ours,
    during_output=True)
check("our voice, off a speaker the mic can hear, mid-reply, is echo", verdict)
check("...and the row carries the number behind it — not just 'our voice'",
      "loud" in sess._echo_evidence)

# The strong case, and the one that needs no acoustics at all: our own words
# arriving back verbatim. Unconditional, exactly as before — this is what
# catches the tail of a sentence that lands after `during_output` goes false.
sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp
verdict, why = sess._is_own_echo(
    "that one is still running the test suite so give it a minute",
    voiced(USER_F0, 3.0), during_output=False)
check("our own words back verbatim are echo whenever they arrive", verdict)
check("...on the words, not on acoustics",
      sess._echo_evidence.get("instrument"), "text")

# Two weak signals: pitch says ours, the words half-match. On earphones that is
# the only pairing available, and it is the one ECHO_REJECT_UNSURE_RATIO was
# written for — documented in config.py since it was added, implemented on the
# barge path, and until now nowhere else.
sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp
verdict, why = sess._is_own_echo(
    "still running the test suite, give it uh a minute or so",
    raised, during_output=True)
check("pitch plus a partial word match is enough together", verdict)
check("...and names the second signal", "words" in why)

# The loudness override, doing its actual job now there is a floor under it.
sess = session(coupled=True, echo_floor=0.002)
sess._voiceprint = vp
verdict, _ = sess._is_own_echo(
    "no hang on, do the second one first", voiced(USER_RAISED_F0, 3.0, level=0.12),
    during_output=True)
check("audio far above the measured echo floor is you, whatever the pitch",
      verdict, False)
check("...and says which test saved it", sess._echo_evidence.get("instrument"),
      "abstain: too loud for our speaker")


# ---------------------------------------------------------------------------
# §3 — the safety valve: a swallowed sentence is never silent
# ---------------------------------------------------------------------------
print("\n\033[1m3. whatever it decides, the words leave a trace\033[0m")

sess = session(coupled=True, echo_floor=0.02)
for said in SWALLOWED[3:6]:
    sess._remember_swallowed(said, "our voice")
note = sess._swallowed_note()
check("what the gate ate becomes a note for the model", note is not None)
check("...carrying the actual words", "basil plant" in (note or ""))
check("...and drained on read, so it isn't repeated every turn",
      sess._swallowed_note(), None)

# Break the glass. Three sentences in a row on acoustics alone, none of them
# resembling anything we said — that is not a room, that is a broken
# classifier, and the third goes through.
sess = session(coupled=True, echo_floor=0.02)
acoustic = {"instrument": "pitch", "second_kind": "device"}
broke = [sess._echo_glass_broken(s, acoustic) for s in SWALLOWED[3:6]]
check("one misfire is not enough to overrule the gate", broke[0], False)
check("...nor two", broke[1], False)
check("...but three sentences in a row overrules it", broke[2], True)
check("...and it stays overruled while the gate keeps misfiring",
      sess._echo_glass_broken(SWALLOWED[6], acoustic), True)

# A genuine loop must not be able to talk its way out: the text test's own
# drops carry their evidence, so they reset the count instead of feeding it.
sess = session(coupled=True, echo_floor=0.02)
for s in SWALLOWED[3:6]:
    sess._echo_glass_broken(s, acoustic)
check("a text-matched drop resets the count — a real loop can't break out",
      sess._echo_glass_broken(SWALLOWED[6], {"instrument": "text"}), False)
check("...back to zero, not to one short of the bar", sess._echo_streak, 0)

# And the delivery: the note rides in on the front of the next turn the user gets
# through, on the same channel `_pending_interruption` uses.
class _Delivered(Exception):
    """Stop `_send_turn` the moment the payload exists. Nothing after the send
    is under test here, and the real bridge is a subprocess."""


sess = session(coupled=True, echo_floor=0.02)
sess._log = lambda line: None
sent: list[str] = []


def _capture(payload: str) -> None:
    sent.append(payload)
    raise _Delivered


sess.bridge = SimpleNamespace(alive=True, send=_capture)
sess._remember_swallowed(
    "By the way, what is the name of the blue paint? Can you look it up?",
    "our voice")
try:
    sess._send_turn("so where did we get to")
except _Delivered:
    pass
check("the note reaches the model on the next turn that survives", len(sent), 1)
check("...carrying the sentence that was eaten",
      "name of the blue paint" in (sent[0] if sent else ""))
check("...in front of what the user actually just said",
      sent[0].index("Before what I just said") <
      sent[0].index("where did we get to") if sent else False)

# ---------------------------------------------------------------------------
# §4: text vetoes an acoustic conviction it flatly disagrees with
# ---------------------------------------------------------------------------
print("\n\033[1m4. a near-zero text match overrules pitch + device\033[0m")

# A decode loop, on a coupled laptop speaker with no echo floor
# measured (`loud` stays None, so the second opinion falls to `device`) —
# the exact shape that used to let pitch alone decide once the words test
# above it could only convict, never veto.
WHISPER_LOOP = ("the lantern swings above the door " * 19).strip()
ECO_LINE = "BOAT upholstery not included."

sess = session(coupled=True, echo_floor=0.0)
sess._voiceprint = vp
verdict, why = sess._is_own_echo(WHISPER_LOOP, raised, during_output=True)
check("a 223-word Whisper repetition loop is not our echo", verdict, False)
check("...text_score was near zero", sess._echo_evidence.get("text_score") < 0.05)
check("...and the row says the text overruled it",
      "text disagrees" in sess._echo_evidence.get("instrument", ""))

sess = session(coupled=True, echo_floor=0.0)
sess._voiceprint = vp
verdict, why = sess._is_own_echo(ECO_LINE, raised, during_output=True)
check("'ECO cancellation not working.' is not our echo", verdict, False)
check("...text_score was low but nonzero",
      0.0 < sess._echo_evidence.get("text_score") < CFG.ECHO_ACQUIT_TEXT_FLOOR)
check("...and the row says the text overruled it",
      "text disagrees" in sess._echo_evidence.get("instrument", ""))

# The control: a real feedback loop, acoustically identical to the two above,
# must still be dropped. Only the words differ, and this time they agree —
# a score this high (0.63+, same order as the log's three legitimate text
# drops) clears ECHO_REJECT_RATIO on its own, so it is still caught by the
# pre-existing text-match convict a few lines above the acoustic path this
# fix touches, unchanged by ECHO_ACQUIT_TEXT_FLOOR.
sess = session(coupled=True, echo_floor=0.0)
sess._voiceprint = vp
legit = "that one is still running the test suite so give it a minute right"
verdict, why = sess._is_own_echo(legit, raised, during_output=True)
check("a genuine echo with a high text score is still dropped", verdict, True)
check("...scored well above the acquit floor",
      sess._echo_evidence.get("text_score") >= 0.63)
check("...caught on the words, same as any other verbatim echo",
      sess._echo_evidence.get("instrument"), "text")

# The floor must not fire with nothing to compare against — no recent output
# means no basis to veto, so the acoustic verdict stands as it always did.
sess = session(coupled=True, echo_floor=0.0)
sess._voiceprint = vp
sess._recent_spoken.clear()
verdict, why = sess._is_own_echo(WHISPER_LOOP, raised, during_output=True)
check("with nothing recently said, the floor cannot loosen the gate",
      verdict, True)
check("...text_score was never even computed",
      "text_score" not in sess._echo_evidence)

# ---------------------------------------------------------------------------
# §5: the reference has a clock on it
# ---------------------------------------------------------------------------
print("\n\033[1m5. words we spoke minutes ago cannot convict the user\033[0m")

# The failure, stated as the session saw it. `_recent_spoken` was twelve
# entries with no timestamp, cleared by nothing and aged by nothing, so after
# an eight-minute gap it still held everything said BEFORE the gap. The user's first
# sentence coming back is nearly always referential — the user quotes us to pick the
# thread up — and against that stale reference it scored as our own echo. Three
# of the user's turns went that way in twenty minutes.
# It compounds with the break-glass guard rather than merely sitting beside it:
# `_echo_glass_broken` resets the streak on any text-instrument drop, so in the
# exact moment the user is quoting us they have no rescue either. This section does not
# touch that guard — it starves it of the trigger, which is what the time bound
# is for.

REFERENTIAL = "you said that one is still running the test suite"


class FakeClock:
    """A monotonic clock we can push forward. `clock` is one module object
    shared by every importer, so patching it here patches what the session
    reads. Restored at the end of the section."""

    def __init__(self, t: float = 10_000.0) -> None:
        self.t = t
        self._real = session_mod.clock.now
        session_mod.clock.now = lambda: self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds

    def restore(self) -> None:
        session_mod.clock.now = self._real


WINDOW = CFG.ECHO_REFERENCE_WINDOW_S
check("the window exists and is a real bound, not disabled", WINDOW > 0)

# --- both directions, same sentence, same session --------------------------
#
# This is the pair that matters. A test that only shows the sentence getting
# through proves nothing: an echo gate that accepts everything would pass it.

fake = FakeClock()
sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp
fake.advance(5.0)                       # five seconds after we spoke
verdict, why = sess._is_own_echo(REFERENTIAL, raised, during_output=False)
check("quoting us back seconds later is still caught — the gate still shuts",
      verdict, True)
check("...on the words", sess._echo_evidence.get("instrument"), "text")

fake.advance(WINDOW + 30.0)             # ...and now well past the window
verdict, why = sess._is_own_echo(REFERENTIAL, raised, during_output=False)
check("the SAME sentence, past the window, is the user's turn and gets through",
      verdict, False)
check("...because there was nothing recent enough to compare it against",
      "text_score" not in sess._echo_evidence)

# And the reference is aged, not merely emptied by time passing: something we
# said DURING the gap is still live evidence at the same instant.
sess._remember_spoken("Both of those came back while you were away.")
verdict, _ = sess._is_own_echo(
    "both of those came back while you were away", raised, during_output=False)
check("a line spoken since is still a reference — this ages, it doesn't wipe",
      verdict, True)
fake.restore()

# --- the barge path reads the same window ----------------------------------
#
# `_classify_barge` had its own copy of the join and would have kept the old
# behaviour, which is the specific way a fix like this half-lands.
fake = FakeClock()
sess = session(coupled=False, echo_floor=0.0)
fake.advance(5.0)
check("mid-reply, quoting us back reads as our echo on the barge path",
      sess._classify_barge(REFERENTIAL), "echo")
fake.advance(WINDOW + 30.0)
check("...and past the window it is an interruption, not an echo",
      sess._classify_barge(REFERENTIAL) == "echo", False)
fake.restore()

# --- the three moments the room demonstrably empties -----------------------
#
# A pause can be held for far less than the window and still ends every echo
# path there was, so time alone is not enough at these edges.
fake = FakeClock()
sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp
sess._log = lambda line: None
fake.advance(5.0)
check("before the pause, the reference convicts — the control",
      sess._is_own_echo(REFERENTIAL, raised, during_output=False)[0], True)
sess._set_paused(True, door="test")
fake.advance(20.0)                      # nowhere near the window
sess._set_paused(False, door="test")
verdict, _ = sess._is_own_echo(REFERENTIAL, raised, during_output=False)
check("the first sentence after a pause is the user's, however short the pause was",
      verdict, False)
fake.restore()

# Muting the speaker, same argument: nothing more reaches the room.
fake = FakeClock()
sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp
fake.advance(5.0)
sess._set_speaker_mute(True, door="test")
verdict, _ = sess._is_own_echo(REFERENTIAL, raised, during_output=False)
check("muting the speaker ends the echo path, so it ends the reference",
      verdict, False)

# ...and while it holds, nothing refills it. `_emit` writes the transcript and
# stops short of the mouth in text mode, so without this guard the reference
# kept filling with lines no microphone could ever have heard.
sess._emit("The deploy finished about ten minutes ago.")
verdict, _ = sess._is_own_echo(
    "the deploy finished about ten minutes ago", raised, during_output=False)
check("a sentence the speaker never played cannot convict the user of echoing it",
      verdict, False)

# Unmute, say it for real, and the gate is exactly as strict as it was.
sess._set_speaker_mute(False, door="test")
sess.mouth.say = lambda text: None      # there is no audio device under this
sess._emit("The deploy finished about ten minutes ago.")
verdict, _ = sess._is_own_echo(
    "the deploy finished about ten minutes ago", raised, during_output=False)
check("...and once it is actually spoken, the same words are echo again",
      verdict, True)
fake.restore()

# --- and the one edge a clock cannot reach ---------------------------------
#
# `clock.now()` is monotonic and on Darwin stops with the machine, so a
# sentence spoken before a three-hour sleep reads as seconds old on waking —
# the time bound is blind to exactly the longest gap there is. Handled where
# every other duration anchor in the session is: `_recover_from_sleep` silences
# the mouth and then throws the window away. Driven for real rather than
# asserted on a flag, which is how test_pause.py once stayed green through a
# regression.
sess = session(coupled=False, echo_floor=0.0)
sess._voiceprint = vp
sess._log = lambda line: None
sess.bridge = None                     # step 3 has nothing to reconnect
check("before the lid closes, the reference convicts — the control",
      sess._is_own_echo(REFERENTIAL, raised, during_output=False)[0], True)
sess._recover_from_sleep(3 * 3600.0)
verdict, _ = sess._is_own_echo(REFERENTIAL, raised, during_output=False)
check("a sentence from before a three-hour sleep cannot convict the user on waking",
      verdict, False)

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
