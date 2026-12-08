#!/usr/bin/env python3
"""Stop at the end of the confirm window, read the words afterwards.
The barge-lag diagnosis: "stop"
said at five landed at eight, because the cut waited on a full Whisper pass
— 2-14 s with Kokoro synthesising on the same cores. With the OS canceller
verified active and nothing suggesting our own voice, the cut now lands at
the end of the window and the classification runs afterwards; a verdict of
echo / backchannel / noise discards the utterance and asks for the reply
back.

Drives the REAL `Ears._listen_loop` with the same two seams as
test_barge_gate.py (frames in, models scripted), plus the session's own
`_may_cut_early` and `_on_barge_retract` on a deviceless VoiceSession.

    python scripts/test_barge_early_cut.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-earlycut-"), "home")

import numpy as np  # noqa: E402

from vori import barge, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


QUIET, VOICE = 0.002, 0.120
IDLE = (False, False)
SPEAK = (True, True)


@dataclass
class Seg:
    state: tuple[bool, bool]
    prob: float
    rms: float
    n: int


def audio_at(rms: float) -> np.ndarray:
    x = np.random.default_rng(0).standard_normal(CFG.VAD_FRAME).astype(np.float32)
    return (x / float(np.sqrt(np.mean(x ** 2))) * rms).astype(np.float32)


@dataclass
class Run:
    events: list[str] = field(default_factory=list)
    retracts: list[tuple[str, str]] = field(default_factory=list)
    utterances: int = 0
    served: int = 0                 # frames handed to the loop so far
    cut_at: int = -1                # ...when the cut landed


def run(segs: list[Seg], transcript: str, *, early: bool,
        transcribe_s: float = 0.0, pace_s: float = 0.0) -> Run:
    r = Run()
    state = {"output": False, "busy": False}

    def classify(text: str) -> str:
        d = barge.classify(text)
        r.events.append(f"classified:{d}")
        return d

    def utter(*a, **k):
        r.utterances += 1
        r.events.append("utterance")

    ears = Ears(
        on_utterance=utter,
        is_output_active=lambda: state["output"],
        is_busy=lambda: state["busy"],
        on_barge_in=lambda: (r.events.append("cut"),
                             setattr(r, "cut_at", r.served)),
        on_barge_candidate=lambda: r.events.append("duck"),
        on_barge_cancel=lambda: r.events.append("unduck"),
        classify_barge=classify,
        may_cut_early=lambda: early,
        on_barge_retract=lambda d, t: (r.retracts.append((d, t)),
                                       r.events.append(f"retract:{d}")),
    )
    by_rms = {round(s.rms, 6): s.prob for s in segs}
    ears._speech_prob = lambda f: by_rms.get(  # type: ignore[assignment]
        round(float(np.sqrt(np.mean(f.astype(np.float32) ** 2))), 6), 0.0)

    def transcribe(audio):
        r.events.append("transcribe")
        time.sleep(transcribe_s)
        r.events.append("transcribed")
        return transcript, transcribe_s

    ears.transcribe = transcribe  # type: ignore[assignment]

    def supply():
        for s in segs:
            frame = audio_at(s.rms)
            for _ in range(s.n):
                state["output"], state["busy"] = s.state
                if pace_s:
                    time.sleep(pace_s)
                r.served += 1
                yield frame

    stream = supply()
    ears._next_frame = lambda: next(stream, None)  # type: ignore[assignment]
    ears._running.set()
    t = threading.Thread(target=ears._listen_loop, daemon=True)
    t.start()
    t.join(timeout=30)
    ears._running.clear()
    return r


def main() -> int:
    CFG.INCREMENTAL_ASR = False
    CFG.ASR_TAIL = False
    CFG.BARGE_LOG = False
    CFG.RHYTHM = False
    CFG.SMART_TURN = False

    warm = [Seg(IDLE, 0.02, QUIET, 120)]
    talk = [Seg(SPEAK, 0.95, VOICE, 40)]
    tail = [Seg(SPEAK, 0.02, QUIET, 80)]

    print("\n  \033[1mears — where the cut lands\033[0m\n")

    r = run(warm + talk + tail, "hold on stop that", early=False)
    order = [e for e in r.events if e in ("transcribe", "cut")]
    check("no verified canceller: the cut still waits on the words",
          order[:2] == ["transcribe", "cut"], f"events {r.events}")

    r = run(warm + talk + tail, "hold on stop that", early=True,
            transcribe_s=0.3)
    order = [e for e in r.events if e in ("transcribed", "cut")]
    check("verified canceller: the cut lands before the transcribe returns",
          order and order[0] == "cut", f"events {r.events}")
    check("...and a real interruption still becomes an utterance",
          r.utterances == 1 and not r.retracts, f"events {r.events}")

    # A nod is short: the trigger, the confirm window, and done.
    nod = [Seg(SPEAK, 0.95, VOICE, 20)]
    r = run(warm + nod + tail, "yeah", early=True)
    check("a nod after an early cut is retracted, not sent",
          r.retracts and r.retracts[0][0] == "backchannel"
          and r.utterances == 0, f"events {r.events}")

    r = run(warm + nod + tail, "", early=True)
    check("no words after an early cut is retracted as noise",
          r.retracts and r.retracts[0][0] == "noise" and r.utterances == 0,
          f"events {r.events}")

    # The verdict read only the window — "yeah" out of "yeah, wait, stop" —
    # and the user kept talking over a speaker that had gone quiet.
    r = run(warm + talk + tail, "yeah", early=True)
    check("a nod verdict does not undo the cut when the user kept talking after it",
          r.utterances == 1 and not r.retracts, f"events {r.events}")

    # The window ends on the first voiced→silence edge, not at its length.
    CFG.BARGE_CONFIRM_MS = 2000
    r = run(warm + nod + tail, "stop", early=True)
    CFG.BARGE_CONFIRM_EDGE_MS = 0
    r2 = run(warm + nod + tail, "stop", early=True)
    CFG.BARGE_CONFIRM_EDGE_MS = 96
    CFG.BARGE_CONFIRM_MS = 300
    end_of_word = 120 + 20         # warm-up frames, then the word
    check("the confirm window ends at the end of the word, not its length",
          0 <= r.cut_at - end_of_word <= CFG.frames_for_ms(96) + 1
          and r.utterances == 1,
          f"cut at frame {r.cut_at}, word ended at {end_of_word}, {r.events}")
    check("...and with the edge off it runs the whole window",
          r2.cut_at - end_of_word > CFG.frames_for_ms(1000),
          f"cut at frame {r2.cut_at}, {r2.events}")

    # The verdict is slower than the utterance: the end waits for it, bounded.
    CFG.BARGE_VERDICT_WAIT_MS = 2000
    r = run(warm + nod + tail, "yeah", early=True, transcribe_s=0.5)
    check("the utterance end waits for a late verdict and still retracts",
          r.retracts and r.utterances == 0, f"events {r.events}")

    CFG.BARGE_VERDICT_WAIT_MS = 50
    r = run(warm + nod + tail, "yeah", early=True, transcribe_s=1.0)
    check("a verdict later than the bound hands the clip to the utterance path",
          r.utterances == 1 and not r.retracts, f"events {r.events}")
    CFG.BARGE_VERDICT_WAIT_MS = 1500

    # Too little voicing never cuts early: the abandon path still owns it.
    short = [Seg(SPEAK, 0.95, VOICE, 6)]
    r = run(warm + [Seg(SPEAK, 0.02, QUIET, 30)] + short + tail, "hold on",
            early=True)
    check("a blip that stops inside the window is abandoned, not cut",
          "cut" not in r.events and "unduck" in r.events, f"events {r.events}")

    print("\n  \033[1msession — when an early cut is allowed\033[0m\n")
    from vori.platform.audio import Cancellation
    from vori.session import VoiceSession

    s = VoiceSession(no_ears=True)
    s._log = lambda *_: None

    class Aec:
        def __init__(self, state: str) -> None:
            self.state = state

        def cancellation(self):
            return Cancellation(self.state)

    s.aec = None
    check("no canceller: no early cut", s._may_cut_early() is False)
    s.aec = Aec("active")
    check("verified active canceller: early cut", s._may_cut_early() is True)
    for st in ("unverified", "inactive", "absent"):
        s.aec = Aec(st)
        check(f"canceller {st}: no early cut", s._may_cut_early() is False)
    s.aec = Aec("active")
    s._barge_unsure = True
    check("timbre guard unsure: no early cut", s._may_cut_early() is False)
    s._barge_unsure = False
    CFG.BARGE_EARLY_CUT = False
    check("BARGE_EARLY_CUT off: no early cut", s._may_cut_early() is False)
    CFG.BARGE_EARLY_CUT = True

    resumed: list[str] = []
    s._resume_reply = lambda reason, from_utterance=False: resumed.append(reason)
    s._turn_active.clear()
    s._partial = "one two"
    s._on_barge_retract("echo", "one two three")
    check("a retracted cut asks for the reply back",
          resumed == ["barge was echo"], f"resumed {resumed}")
    check("...and leaves no partial of the discarded utterance on screen",
          s._partial == "", f"partial {s._partial!r}")
    resumed.clear()
    s._turn_active.set()
    s._on_barge_retract("echo", "one two three")
    check("...but leaves it to the armed timer while the turn winds down",
          resumed == [], f"resumed {resumed}")
    s._turn_active.clear()

    ok = all(_results)
    print(f"\n  {sum(_results)}/{len(_results)} passed")
    return 0 if ok else 1


if __name__ == "__main__":
    ui.set_level(ui.QUIET) if hasattr(ui, "set_level") else None
    sys.exit(main())
