#!/usr/bin/env python3
"""The user may talk for fifteen minutes; vori listens the whole time.

A reply could be spoken over a long dictation turn. The chain was:
  1. the reply was held for the user's open utterance, then released at the hold's
     25 s wall-clock "wedge guard" while they were still talking;
  2. it started over an utterance that was already open, where the barge path
     cannot reach, so nothing ducked;
  3. with the continuation window closed and the mouth busy, the user's floor was
     INTERRUPT: Smart Turn never asked (`skip / policy`), and the plain
     learned floor ended the user's turn at 1120 ms, mid-thought.

This drives the REAL `Ears._listen_loop` on a virtual clock (32 ms a frame),
with only the frame source, the VAD, the ASR and the Smart Turn model stubbed,
and asks the REAL `VoiceSession._hold_lapsed` / `_hold_for_open_utterance`:
  A. a 15-minute open utterance with pauses and an ASR stall never releases
     the hold;
  B. the real hold, on the real clock, outlasts the old ceiling while the ears
     show the user talking;
  C. a genuinely wedged capture still releases: a dead stream, an endpointer
     that stopped deciding, a VAD latched on the room;
  D. the incident (a) sequence: the rest of the user's sentence is judged by Smart
     Turn rather than cut at the learned floor, and a reply that becomes
     audible over their open sentence yields.

    python scripts/test_hold_never_talks_over.py
"""
from __future__ import annotations

import os
import random
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-holdfix-"), "home")

from vori import clock, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.inference import budget  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


FRAME_S = CFG.VAD_FRAME / CFG.SAMPLE_RATE      # 0.032
QUIET, VOICE, ROOM = 0.002, 0.120, 0.030
PROB = {QUIET: 0.02, VOICE: 0.95, ROOM: 0.90}


def audio_at(rms: float) -> np.ndarray:
    rng = np.random.default_rng(0)
    x = rng.standard_normal(CFG.VAD_FRAME).astype(np.float32)
    return (x / float(np.sqrt(np.mean(x ** 2))) * rms).astype(np.float32)


FRAMES = {rms: audio_at(rms) for rms in PROB}


class VClock:
    """The duration clock, advanced one frame at a time by the supply."""

    def __init__(self) -> None:
        self.t = 10_000.0

    def now(self) -> float:
        return self.t


_real_now = clock.now


class FakeTurnModel:
    """Smart Turn, answering a fixed probability and recording every row."""

    def __init__(self, prob: float) -> None:
        self.prob = prob
        self.asks = 0
        self.available = True
        self.rows: list[tuple[str, dict]] = []

    def predict(self, audio):
        self.asks += 1
        return self.prob, 0.001

    def log(self, outcome, **fields):
        self.rows.append((outcome, fields))


def make_ears(st: dict, tm: FakeTurnModel, events: dict) -> Ears:
    def heard(*_a, **_k):
        events["fired"].append(st["t_frame"])

    e = Ears(
        on_utterance=heard,
        is_output_active=lambda: st["output"],
        is_busy=lambda: st["busy"],
        on_barge_in=lambda: events["barge"].append(st["t_frame"]),
        in_continuation=lambda: st["cont"],
        on_chunk=lambda text: None,
        coupled=False,
    )
    # Set after construction so this file also runs against code that
    # predates the callback (red-proving): there it is simply never called.
    e.on_spoke_over = lambda: (events["yield"].append(st["t_frame"]),
                               st.get("on_yield", lambda: None)())
    e.turn_model = tm                                   # type: ignore
    e._speech_prob = lambda f: PROB.get(                 # type: ignore
        round(float(np.sqrt(np.mean(f.astype(np.float32) ** 2))), 3), 0.0)
    e.transcribe = lambda audio: ("you can mention", 0.0)   # type: ignore
    e._submit_chunk = lambda audio: None                 # type: ignore
    e._submit_tail = lambda audio: None                  # type: ignore
    e._cadence = budget.compute_cadence(1.64)            # the user's Mac
    return e


class Asr:
    """Live partial words, published the way the rolling tail publishes them:
    on a tick, covering speech up to one pass behind, plus LocalAgreement's
    second look. `stall` is a window in which no pass returns at all."""

    def __init__(self, e: Ears, words_per_s: float = 2.5,
                 stall: tuple[float, float] | None = None) -> None:
        self.e = e
        self.rate = words_per_s
        self.stall = stall
        self.tick_s = e._live_cadence().tail_ms / 1000
        self.lag_s = e._live_cadence().pass_s + 0.5
        self.voiced_s = 0.0
        self.history: list[tuple[float, float]] = []
        self.next_tick = 0.0
        self.published = 0
        self.mute = False

    def frame(self, t: float, voiced: bool) -> None:
        if voiced and not self.mute:
            self.voiced_s += FRAME_S
        self.history.append((t, self.voiced_s))
        if t < self.next_tick:
            return
        self.next_tick = t + self.tick_s
        if self.stall and self.stall[0] <= t < self.stall[1]:
            return
        cutoff = t - self.lag_s
        said = 0.0
        for ht, vs in reversed(self.history):
            if ht <= cutoff:
                said = vs
                break
        words = int(said * self.rate)
        if words > self.published:
            self.published = words
            with self.e._tail_lock:
                self.e._heard = " ".join(["word"] * words)
            self.e._publish_partial()


def drive(e: Ears, st: dict, script, vc: VClock, per_frame=None,
          asr: Asr | None = None) -> None:
    """Run the real listen loop over `script`: (rms, frames, {state}) rows."""
    def supply():
        for rms, n, change in script:
            st.update(change)
            frame = FRAMES[rms]
            for _ in range(n):
                vc.t += FRAME_S
                st["t_frame"] = vc.t
                if asr is not None:
                    asr.frame(vc.t, rms != QUIET)
                if per_frame is not None:
                    per_frame(vc.t)
                yield frame

    stream = supply()
    e._next_frame = lambda: next(stream, None)          # type: ignore
    e._running.set()
    t = threading.Thread(target=e._listen_loop, daemon=True)
    t.start()
    t.join(timeout=240)
    e._running.clear()


def frames(seconds: float) -> int:
    return max(1, int(round(seconds / FRAME_S)))


def new_state(**kw) -> dict:
    st = {"output": False, "busy": False, "cont": False, "t_frame": 0.0}
    st.update(kw)
    return st


def new_events() -> dict:
    return {"fired": [], "barge": [], "yield": []}


saved = {k: getattr(CFG, k, None) for k in (
    "RHYTHM", "BARGE_LOG", "SMART_TURN_VETO_CAP", "SMART_TURN_HOLD_MS",
    "MAX_UTTERANCE_MS", "HOLD_FOR_OPEN_UTTERANCE_MAX_MS",
    "HOLD_WEDGE_STALL_MS", "INCREMENTAL_ASR", "TURN_LOG")}
CFG.RHYTHM = False          # the floor is pinned, so the gate is what is measured
CFG.BARGE_LOG = False
CFG.INCREMENTAL_ASR = True  # live words are the hold's evidence
CFG.TURN_LOG = False
ui.event = lambda *a, **k: None     # type: ignore  # quiet

vc = VClock()
clock.now = vc.now          # type: ignore


# ---- A. fifteen minutes, one open utterance ---------------------------------

print("\n  \033[1mA. a 15-minute monologue never releases the hold\033[0m\n")

# The endpointer is not under test here: it is told to keep vetoing the user's
# pauses (as it does for an unfinished thought) and its per-utterance caps
# are lifted, so the capture stays open for the whole fifteen minutes and the
# only question asked is the hold's. MAX_UTTERANCE_MS is the ears' own hard
# stop (300 s), lifted for the same reason.
CFG.SMART_TURN_VETO_CAP = 10 ** 6
CFG.SMART_TURN_HOLD_MS = 0
CFG.MAX_UTTERANCE_MS = 20 * 60 * 1000

rng = random.Random(20261003)
script = [(QUIET, 120, {})]
total = 0.0
# A reply to the user's previous turn is ready and held: the turn is active, the
# mouth silent, and `_in_continuation` answers True while the hold stands.
held_state = {"busy": True, "cont": True}
while total < 15 * 60:
    talk = rng.uniform(1.5, 12.0)
    pause = rng.choice([0.25, 0.4, 0.6, 0.9, 1.2, 1.6, 2.0])
    script.append((VOICE, frames(talk), held_state))
    script.append((QUIET, frames(pause), held_state))
    total += talk + pause
# A Whisper pass that does not come back for six seconds while the user talks:
# a busy model, and words that stop moving for longer than the old
# HOLD_FRESH_WORDS_MS window while the user is audibly mid-sentence.
script.insert(40, (VOICE, frames(14.0), held_state))

st, ev, tm = new_state(), new_events(), FakeTurnModel(0.02)
e = make_ears(st, tm, ev)
asr = Asr(e)
start = vc.t
releases: list[tuple[float, str]] = []
opened = {"at": None}


def watch(t: float) -> None:
    if e.capturing and opened["at"] is None:
        opened["at"] = t
    if e.capturing:
        why = VoiceSession._hold_lapsed(e)
        if why:
            releases.append((t - start, why))


# The stall lands inside the 14 s stretch inserted above.
stretch_at = sum(n for _, n, _ in script[:40]) * FRAME_S
asr.stall = (start + stretch_at + 3.0, start + stretch_at + 9.0)
drive(e, st, script, vc, per_frame=watch, asr=asr)
open_s = (vc.t - opened["at"]) if opened["at"] else 0.0
check("the capture stayed open for the whole monologue (the hold was under test)",
      open_s >= 15 * 60 and not ev["fired"],
      f"open {open_s:.0f}s, fired {len(ev['fired'])}")
check("...with real pauses in it, and the model asked at them",
      tm.asks > 50, f"asks {tm.asks}")
check("the hold never once read the user as finished or wedged in 15 minutes",
      not releases,
      f"{len(releases)} releases, first {releases[:3]}")


# ---- C. a wedged capture still releases -------------------------------------

print("\n  \033[1mC. a genuinely wedged capture still releases\033[0m\n")

CFG.SMART_TURN_VETO_CAP = saved["SMART_TURN_VETO_CAP"]
CFG.SMART_TURN_HOLD_MS = saved["SMART_TURN_HOLD_MS"]


def first_release(script, wedge=None, mute_after_s=None):
    st, ev, tm = new_state(), new_events(), FakeTurnModel(0.02)
    e = make_ears(st, tm, ev)
    if wedge:
        wedge(e)
    asr = Asr(e)
    out: dict = {"t": None, "why": ""}
    base = vc.t
    words_end = {"t": None}

    def watch(t):
        if mute_after_s is not None and t - base >= mute_after_s:
            if not asr.mute:
                asr.mute = True
                words_end["t"] = t
        if e.capturing and out["t"] is None:
            why = VoiceSession._hold_lapsed(e)
            if why:
                out["t"], out["why"] = t, why
    drive(e, st, script, vc, per_frame=watch, asr=asr)
    return out, e, base, words_end


# 1. A VAD latched on the room after the user finished: voiced frames forever, no
#    word behind any of them. Released on voiced seconds without words.
out, e, base, words_end = first_release(
    [(QUIET, 60, {}), (VOICE, frames(8.0), {}),
     (ROOM, frames(40.0), {})],
    mute_after_s=60 * FRAME_S + 8.0)
after = (out["t"] - words_end["t"]) if out["t"] and words_end["t"] else None
check("a VAD latched on the room releases the reply",
      out["why"] == "sound with no new words",
      f"why {out['why']!r}")
check("...after ~10 voiced seconds without a word, not sooner, not never",
      after is not None and 9.0 <= after <= 16.0, f"after {after}")

# 2. Sound that never once became a word, from the open.
out, e, base, _ = first_release(
    [(QUIET, 60, {}), (ROOM, frames(30.0), {})], mute_after_s=0.0)
check("a capture of pure room noise releases on 'no words behind the sound'",
      out["why"] == "no words behind the sound"
      and out["t"] - base - 60 * FRAME_S <= 9.0,
      f"why {out['why']!r} at {out['t'] and out['t'] - base}")

# 3. The endpointer stopped deciding: silence, and the capture never closes.
out, e, base, _ = first_release(
    [(QUIET, 60, {}), (VOICE, frames(5.0), {}),
     (QUIET, frames(30.0), {})],
    wedge=lambda e: setattr(e, "_prosody_gate", lambda *a, **k: False)
    or setattr(e, "_end_of_turn_frames", lambda *a, **k: float("inf")))
quiet_at = 60 * FRAME_S + 5.0
when = out["t"] - base - quiet_at if out["t"] else None
check("a capture that went silent and never closed releases",
      out["why"] == "the capture went silent and never closed",
      f"why {out['why']!r}")
check("...but only past anything the endpointer could hold (>= 10 s)",
      when is not None and 10.0 <= when <= 14.0, f"after {when}")

# 4. The stream died under an open capture: the loop exits, `capturing`
#    stays True, and no frame will ever arrive to change that.
st, ev, tm = new_state(), new_events(), FakeTurnModel(0.02)
e = make_ears(st, tm, ev)
asr = Asr(e)
drive(e, st, [(QUIET, 60, {}), (VOICE, frames(6.0), {"busy": True})], vc, asr=asr)
dead_at = vc.t
check("(setup) the stream ended with the capture still open", e.capturing)
vc.t = dead_at + 1.0
early = VoiceSession._hold_lapsed(e)
vc.t = dead_at + getattr(CFG, "HOLD_WEDGE_STALL_MS", 5000) / 1000 + 0.5
late = VoiceSession._hold_lapsed(e)
check("a dead stream is not a hair trigger (1 s: still held)", early == "",
      f"{early!r}")
check("...and releases once frames have been missing past the stall window",
      late == "the microphone stopped", f"{late!r}")


# ---- D. the long dictation ---------------------------------------------------

print("\n  \033[1mD. incident (a): a long "
      "sentence with pauses\033[0m\n")

floor_f = CFG.frames_for_ms(CFG.END_OF_TURN_SILENCE_MS)
wall_f = max(CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS),
             int(floor_f * CFG.SMART_TURN_WALL_FLOORS))
TAIL = "The second shelf wants a longer bracket. So measure it again. " \
       "Hold on. Use the short one."


def incident(yield_on: bool):
    """Turn 1 opens ~0.8 s after turn 0 committed, in a gap; the reply to
    turn 0 starts generating; the continuation window (3 s) closes; at ~30 s
    the reply becomes audible over the user (the hold's old ceiling); the user
    talks ~4 s more and pauses 1120 ms+ mid-thought. Smart Turn would say unfinished."""
    CFG.YIELD_TO_OPEN_UTTERANCE = yield_on
    st, ev, tm = new_state(), new_events(), FakeTurnModel(0.02)
    e = make_ears(st, tm, ev)

    def stop_mouth():
        st["output"] = False        # `_on_barge_in` stops the mouth
        st["busy"] = False          # ...and interrupts the bridge
    st["on_yield"] = stop_mouth
    talk = [(QUIET, 120, {})]
    talk.append((VOICE, frames(0.8), {}))                        # gap open
    talk.append((VOICE, frames(2.2), {"busy": True, "cont": True}))
    for _ in range(9):                                           # ~27 s more
        talk.append((VOICE, frames(2.6), {"busy": True, "cont": False}))
        talk.append((QUIET, frames(0.4), {}))
    talk.append((VOICE, frames(4.0), {"output": True}))          # spoken over
    talk.append((QUIET, wall_f + 40, {}))                        # the pause
    def pf(t):
        # The live partial, as the rolling tail would have it by now.
        e._partial_snapshot = TAIL
        e._live_word_count = max(e._live_word_count, 109)
        e._live_words_at = t
    seq_end = sum(n for _, n, _ in talk[:-1]) * FRAME_S
    t0 = vc.t
    drive(e, st, talk, vc, per_frame=pf)
    end_of_speech = t0 + seq_end
    waited = ((ev["fired"][0] - end_of_speech) / FRAME_S) if ev["fired"] else None
    states = {f.get("state") for _, f in tm.rows}
    outcomes = [o for o, _ in tm.rows]
    return ev, tm, waited, states, outcomes


CFG.SMART_TURN_VETO_CAP = saved["SMART_TURN_VETO_CAP"]
was_yield = getattr(CFG, "YIELD_TO_OPEN_UTTERANCE", None)

# D1. The floor-state half on its own: nothing yields, the reply keeps
#     playing over the user, and the pause is judged with the mouth busy.
ev, tm, waited, states, outcomes = incident(yield_on=False)
print(f"   floor {floor_f}f · wall {wall_f}f · waited {waited}f · "
      f"asks {tm.asks} · outcomes {outcomes[-4:]} · states {states}")
check("the mid-thought pause was NOT committed at the plain learned floor",
      waited is not None and waited > floor_f + 2,
      f"committed after {waited}f against a {floor_f}f floor")
check("...because Smart Turn was asked (no `skip / policy` row)",
      tm.asks > 0 and "skip" not in outcomes, f"outcomes {outcomes}")
check("...with the user's floor CONTINUING, never INTERRUPT",
      "interrupt" not in states and "continuing" in states, f"states {states}")
check("...and it still ends: the wall, not a hang",
      waited is not None and waited <= wall_f + 4, f"waited {waited}f")

# D2. The whole incident: the reply becomes audible over the user's open sentence.
ev, tm, waited, states, outcomes = incident(yield_on=True)
spoke_at = None
print(f"   yielded {len(ev['yield'])}× · barge {len(ev['barge'])}× · "
      f"waited {waited}f · outcomes {outcomes[-4:]}")
check("a reply that starts over the user's open sentence yields to them",
      len(ev["yield"]) == 1, f"yield calls {ev['yield']}")
check("...and the pause after it is still not cut at the floor",
      waited is not None and waited > floor_f + 2 and "skip" not in outcomes,
      f"waited {waited}f, outcomes {outcomes}")

if was_yield is not None:
    CFG.YIELD_TO_OPEN_UTTERANCE = was_yield


# ---- B. the real hold, on the real clock ------------------------------------

print("\n  \033[1mB. the real hold outlasts the old ceiling while the user talks\033[0m\n")

clock.now = _real_now        # type: ignore


class FakeMouth:
    def __init__(self) -> None:
        self.said: list[str] = []
        self.is_speaking = False
        self.muted = False
        self.first_audio_at = None
        self.stops = 0

    def delivery_fault(self) -> str:
        return ""

    def say(self, text: str) -> None:
        self.said.append(text)

    def stop(self, *a, **k) -> None:
        self.stops += 1

    def mark_turn_start(self) -> None:
        pass

    def stop_bed(self) -> None:
        pass

    def start_bed(self) -> None:
        pass

    def drop_salvage(self) -> None:
        pass

    def has_salvage(self) -> bool:
        return False

    @property
    def bed_running(self) -> bool:
        return False


def voice_session() -> VoiceSession:
    s = VoiceSession(no_ears=True)
    s.ui.set_mode(ui.VOICE, announce=False)
    s._log = lambda line: None
    s.mouth = FakeMouth()
    return s


def talking_ears(stop: threading.Event, stall: threading.Event) -> Ears:
    """Real Ears, mid-capture, fed the evidence its listen loop would write
    while the user talks: a frame every 32 ms, most voiced, a word every 0.4 s."""
    e = Ears(on_utterance=lambda *a, **k: None, on_chunk=lambda t: None)
    e._cadence = budget.compute_cadence(1.64)
    e._capturing = True
    e._capture_opened_at = clock.now()

    def feed():
        n = 0
        while not stop.is_set():
            if not stall.is_set():
                now = clock.now()
                e._frame_seen_at = e._utt_voiced_at = now
                e._utt_voiced_frames = getattr(e, "_utt_voiced_frames", 0) + 1
                n += 1
                if n % 12 == 0:
                    with e._tail_lock:
                        e._heard = " ".join(["word"] * (n // 12 + 2))
                    e._publish_partial()
            time.sleep(FRAME_S)
    threading.Thread(target=feed, daemon=True).start()
    return e


CFG.HOLD_FOR_OPEN_UTTERANCE_MAX_MS = 300       # the old ceiling, scaled down
s = voice_session()
stop, stall = threading.Event(), threading.Event()
s.ears = talking_ears(stop, stall)
time.sleep(0.2)
done = threading.Event()
threading.Thread(target=lambda: (s._emit("Got all of that."), done.set()),
                 daemon=True).start()
time.sleep(2.0)
check("while the user is audibly talking, the reply is still held at 6x the old ceiling",
      s.mouth.said == [] and not done.is_set(), f"said {s.mouth.said}")
s.ears._capturing = False
done.wait(2.0)
check("...and is spoken the moment the user's capture closes",
      s.mouth.said == ["Got all of that."], f"said {s.mouth.said}")
stop.set()

# The same hold, wedged: the stream stops delivering frames mid-capture.
CFG.HOLD_WEDGE_STALL_MS = 400
s = voice_session()
stop, stall = threading.Event(), threading.Event()
s.ears = talking_ears(stop, stall)
time.sleep(0.2)
done = threading.Event()
started = clock.now()
threading.Thread(target=lambda: (s._emit("Got all of that."), done.set()),
                 daemon=True).start()
time.sleep(0.6)
stall.set()
done.wait(5.0)
took = clock.now() - started
check("the real hold releases a stream that died under the capture",
      s.mouth.said == ["Got all of that."] and took < 2.5,
      f"said {s.mouth.said} after {took:.1f}s")
stop.set()

for k, v in saved.items():
    if v is not None:
        setattr(CFG, k, v)

failed = len([r for r in _results if not r])
print(f"\n  \033[1m{len(_results) - failed}/{len(_results)} passed\033[0m\n")
sys.exit(1 if failed else 0)
