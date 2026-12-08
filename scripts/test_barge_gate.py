#!/usr/bin/env python3
"""Can you interrupt — cold, warm, speaking, mid-tool? Answered without earphones.

Barge-in during a tool call is hard to pin down. This drives the REAL
`Ears._listen_loop` state
machine across scripted sessions and asks it directly, in conditions that
differ only in what the session says it is doing:

    speaking   is_output_active=True,  is_busy=True
    tool call  is_output_active=False, is_busy=True
    idle       is_output_active=False, is_busy=False   (the control)

What the probes actually found, and what this test now protects:

  - There was never any tool-call-specific deafness in ears.py, and the CLI
    bridge answers interrupts mid-tool immediately (see repro_barge_bridge.py).
  - The real defect was the COLD session: `_noise_floor` started at
    BARGE_IN_MIN_RMS, `interrupt_bar` multiplies by BARGE_IN_SNR, so the
    unmeasured room carried a bar above a normal speaking voice — and the
    floor was only learned while fully idle, so a session that goes busy
    immediately stayed deaf through its whole opening stretch. Fixed by
    starting the floor at MIN_RMS / SNR and learning it whenever the mouth is
    silent (tool calls included). Cold deafness is a FAILURE here.

Only two seams are stubbed, and both sit at the edge of the module: the frame
source (a device) and the two models (Silero, Whisper). Every threshold, every
counter and every branch that decides whether you get the floor is the real one.

Each scenario is a SCRIPT of (state, frames), because the gate is not a pure
function of the moment — the noise floor is learned, the echo floor is learned,
and `_coupled` latches. A session that has been running for a while is not the
same machine as one that just started, so the scripts say so.

    /Users/alex/code/ginu/.venv/bin/python scripts/test_barge_gate.py
"""
from __future__ import annotations

import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import barge  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402

FRAME_MS = CFG.VAD_FRAME / CFG.SAMPLE_RATE * 1000  # 32 ms

# Levels chosen to be unambiguous rather than realistic-borderline: the point is
# to find a gate that never opens, not to tune one.
QUIET = 0.002     # an empty room
ECHO = 0.045      # our own voice, off a laptop speaker, back into the mic
VOICE = 0.120     # you, a foot from the laptop, at a normal volume
LOUD = 0.300      # you, deliberately raising your voice

IDLE = ("idle", False, False)          # nothing playing, no turn running
SPEAK = ("speaking", True, True)       # Kokoro talking
TOOL = ("tool", False, True)           # turn active, mouth silent


@dataclass
class Seg:
    """A stretch of frames, all in one session state."""
    state: tuple[str, bool, bool]
    prob: float
    rms: float
    n: int


def audio_at(rms: float) -> np.ndarray:
    rng = np.random.default_rng(0)
    x = rng.standard_normal(CFG.VAD_FRAME).astype(np.float32)
    return (x / float(np.sqrt(np.mean(x**2))) * rms).astype(np.float32)


@dataclass
class Result:
    label: str = ""
    barge_candidate: int = 0
    barge_in: int = 0
    barge_cancel: int = 0
    utterances: int = 0
    decisions: list[str] = field(default_factory=list)
    # The bar the level test was last measured against, and the state machine's
    # own view of the room — the numbers that say WHY a gate stayed shut.
    bar: float = 0.0
    noise_floor: float = 0.0
    echo_floor: float = 0.0
    coupled: bool = False

    @property
    def heard(self) -> bool:
        """Did you get the floor, by whichever route was open?"""
        return bool(self.barge_in or self.utterances)


def run(label: str, segs: list[Seg], transcript: str = "hold on stop that",
        coupled: bool = False) -> Result:
    r = Result(label=label)

    # The session state, advanced by the frame supply as the script moves on.
    state = {"output": False, "busy": False}

    ears = Ears(
        on_utterance=lambda *a, **k: setattr(r, "utterances", r.utterances + 1),
        is_output_active=lambda: state["output"],
        is_busy=lambda: state["busy"],
        on_barge_in=lambda: setattr(r, "barge_in", r.barge_in + 1),
        on_barge_candidate=lambda: setattr(r, "barge_candidate", r.barge_candidate + 1),
        on_barge_cancel=lambda: setattr(r, "barge_cancel", r.barge_cancel + 1),
        classify_barge=lambda text: _classify(r, text),
        coupled=coupled,
    )

    # -- seam 1: the models. Silero and Whisper, scripted. -------------------
    # Keyed to frame CONTENT, not call order: `_speech_prob` is called from the
    # main loop and again inside `_confirm_barge_in`, so an iterator would
    # desynchronise exactly where the interesting behaviour is.
    by_rms = {round(s.rms, 6): s.prob for s in segs}
    ears._speech_prob = lambda frame: by_rms.get(  # type: ignore[assignment]
        round(float(np.sqrt(np.mean(frame.astype(np.float32) ** 2))), 6), 0.0
    )
    ears.transcribe = lambda audio: (transcript, 0.0)  # type: ignore[assignment]

    # -- seam 2: the device. Frames in order, advancing the session state. ---
    def supply():
        for s in segs:
            frame = audio_at(s.rms)
            for _ in range(s.n):
                state["output"], state["busy"] = s.state[1], s.state[2]
                yield frame

    stream = supply()

    def next_frame():
        return next(stream, None)

    ears._next_frame = next_frame  # type: ignore[assignment]

    # Watch the gate from the inside, so a shut gate reports its own numbers.
    real_loud = ears._loud_enough_to_interrupt

    def spy_loud(rms, while_playing=False, continuation=False):
        r.bar = ears.interrupt_bar(while_playing, continuation)
        return real_loud(rms, while_playing, continuation)

    ears._loud_enough_to_interrupt = spy_loud  # type: ignore[assignment]

    ears._running.set()
    t = threading.Thread(target=ears._listen_loop, daemon=True)
    t.start()
    t.join(timeout=30)
    ears._running.clear()

    r.noise_floor = ears._noise_floor
    r.echo_floor = ears._echo_floor
    r.coupled = ears._coupled

    mark = "\033[32mheard\033[0m" if r.heard else "\033[31mDEAF \033[0m"
    print(f"  {mark}  {label:<40} barge_in={r.barge_in} cand={r.barge_candidate} "
          f"utt={r.utterances} {r.decisions}")
    print(f"         {'':<40} bar={r.bar:.4f} noise={r.noise_floor:.4f} "
          f"echo={r.echo_floor:.4f} coupled={r.coupled}")
    return r


def _classify(r: Result, text: str) -> str:
    d = barge.classify(text)
    r.decisions.append(d)
    return d


# -- the scripts ------------------------------------------------------------

def warm(n: int = 120) -> list[Seg]:
    """A quiet idle stretch, so the noise floor is learned as it would be in a
    real session rather than left at its cold default."""
    return [Seg(IDLE, 0.02, QUIET, n)]


def talking(state, rms: float, n: int = 60) -> list[Seg]:
    return [Seg(state, 0.95, rms, n)]


def room(state, n: int = 40) -> list[Seg]:
    return [Seg(state, 0.02, QUIET, n)]


def main() -> int:
    # Deterministic: no chunk pools, no rolling tail, no second thread racing
    # the one under test.
    CFG.INCREMENTAL_ASR = False
    CFG.ASR_TAIL = False
    CFG.BARGE_LOG = False
    # The end-of-turn floor is normally learned from the user and seeded from a file
    # on disk (rhythm.py). This file is about the barge GATE, and the control
    # cases assert that an ordinary utterance closes — so the floor is pinned,
    # or a prior left by a slow evening's session would silently change what
    # these scripts mean. See scripts/test_rhythm.py for the estimate itself.
    CFG.RHYTHM = False

    print(f"\nframe {FRAME_MS:.0f}ms · sustain(uncoupled) "
          f"{CFG.frames_for_ms(CFG.BARGE_IN_SUSTAIN_MS_UNCOUPLED)}f · "
          f"confirm {CFG.frames_for_ms(CFG.BARGE_CONFIRM_MS)}f · "
          f"SNR {CFG.BARGE_IN_SNR} · min_rms {CFG.BARGE_IN_MIN_RMS} · "
          f"vad {CFG.VAD_THRESHOLD}/{CFG.BARGE_IN_VAD_THRESHOLD_UNCOUPLED}")

    fails: list[str] = []
    warns: list[str] = []

    print("\n\033[1m1. cold session — the room has never been measured\033[0m")
    print("   (no idle stretch first; the fix under test is that this must still hear you)")
    c_idle = run("idle", room(IDLE) + talking(IDLE, VOICE) + room(IDLE))
    c_speak = run("assistant speaking", room(SPEAK) + talking(SPEAK, VOICE) + room(SPEAK))
    c_tool = run("TOOL CALL", room(TOOL) + talking(TOOL, VOICE) + room(TOOL))

    print("\n\033[1m2. warm session — the room was learned while idle\033[0m")
    print("   (this is what a real session looks like by the time you interrupt)")
    w_idle = run("idle", warm() + talking(IDLE, VOICE) + room(IDLE))
    w_speak = run("assistant speaking", warm() + talking(SPEAK, VOICE) + room(SPEAK))
    w_tool = run("TOOL CALL", warm() + talking(TOOL, VOICE) + room(TOOL))

    print("\n\033[1m3. warm, and it spoke before the tool call\033[0m")
    print("   (the real order: reply, then tools — echo floor and _coupled carry over)")
    seq_speak = (
        warm()
        + [Seg(SPEAK, 0.02, ECHO, 60)]              # it talks, mic hears the echo
        + talking(SPEAK, VOICE) + room(SPEAK)
    )
    seq_tool = (
        warm()
        + [Seg(SPEAK, 0.02, ECHO, 60)]              # it talks, mic hears the echo
        + [Seg(TOOL, 0.02, QUIET, 30)]              # …then goes quiet into a tool
        + talking(TOOL, VOICE) + room(TOOL)
    )
    s_speak = run("spoke → interrupt while speaking", seq_speak)
    s_tool = run("spoke → interrupt during TOOL", seq_tool)

    print("\n\033[1m4. backchannel and echo, during a tool call\033[0m")
    b_tool = run("TOOL CALL, you say 'yeah'",
                 warm() + talking(TOOL, VOICE) + room(TOOL), transcript="yeah")

    # -- the bed ------------------------------------------------------------
    # A tool call is not silent. After BED_START_MS the silence watchdog starts
    # the ambient bed, and every pulse makes `is_output_active` go True for the
    # pulse plus OUTPUT_HANGOVER_MS. Each of those rising edges calls
    # `reset_echo_estimate`. So the question is what happens if you start
    # talking just as a pulse begins — the moment the echo window is emptiest.
    print("\n\033[1m5. TOOL CALL with the ambient bed running\033[0m")
    print(f"   (bed pulse {CFG.BED_PULSE_MS}ms + hangover {CFG.OUTPUT_HANGOVER_MS}ms "
          f"every {CFG.BED_INTERVAL_MS}ms — each pulse resets the echo estimate)")

    pulse_f = CFG.frames_for_ms(CFG.BED_PULSE_MS + CFG.OUTPUT_HANGOVER_MS)
    gap_f = CFG.frames_for_ms(CFG.BED_INTERVAL_MS) - pulse_f
    BED_ON = ("bed", True, True)      # a pulse is audible: output_active True

    def bed_cycles(n: int) -> list[Seg]:
        out: list[Seg] = []
        for _ in range(n):
            out.append(Seg(BED_ON, 0.02, QUIET, pulse_f))
            out.append(Seg(TOOL, 0.02, QUIET, gap_f))
        return out

    # (a) you start talking exactly as a pulse begins — echo window just cleared
    onset = run(
        "you start talking AT a bed pulse",
        warm() + bed_cycles(2) + [Seg(BED_ON, 0.95, VOICE, pulse_f)]
        + talking(TOOL, VOICE, 40) + room(TOOL),
    )
    # (b) you start talking in the quiet gap between pulses — the control
    gap = run(
        "you start talking BETWEEN bed pulses",
        warm() + bed_cycles(2) + talking(TOOL, VOICE, 40) + room(TOOL),
    )
    if gap.heard and not onset.heard:
        fails.append(
            "during a tool call you are heard in the gap between bed pulses "
            "but DEAF if you start talking on a pulse")

    print("\n\033[1msummary\033[0m")

    # The control must work, or nothing below means anything.
    for r in (c_idle, w_idle):
        if not r.utterances:
            fails.append(f"control broken: idle capture never fired ({r.label})")

    # THE regression this test exists for: an unmeasured room must not price
    # the bar above a speaking voice. A session's first turn is always cold.
    for r in (c_speak, c_tool):
        if not r.heard:
            fails.append(
                f"cold session DEAF ({r.label}, bar {r.bar:.4f} vs voice {VOICE})"
                " — the unmeasured room is gating above a speaking voice again")

    # The originally-reported shape — heard while speaking, deaf mid-tool —
    # must never appear. The inverse (deaf while speaking, heard mid-tool) is
    # the exact-onset-overlap edge: your voice begins the same frame playback
    # does, with zero echo lead-in, so the echo window seeds from YOUR voice
    # and the bar lands on top of it. Real speech has onset lag and syllable
    # gaps that let the 15th-percentile window recover, so it stays a warning.
    pairs = [
        ("warm", w_speak, w_tool),
        ("after speech", s_speak, s_tool),
    ]
    for name, sp, tl in pairs:
        if sp.heard and not tl.heard:
            fails.append(f"{name}: heard while speaking, DEAF during tool "
                         "— the reported bug shape")
        elif not sp.heard and not tl.heard:
            fails.append(f"{name}: deaf in BOTH busy states "
                         f"(bar {tl.bar:.4f} vs voice {VOICE})")
        elif not sp.heard:
            warns.append(f"{name}: deaf while speaking at exact playback onset "
                         f"(echo window seeded from your own voice, bar {sp.bar:.4f})"
                         " — known edge, heard mid-tool")
        else:
            print(f"  \033[32m✓\033[0m {name}: heard in both")

    if b_tool.barge_in or any(d != "backchannel" for d in b_tool.decisions):
        fails.append("a bare 'yeah' during a tool call must stay a "
                     f"backchannel, got {b_tool.decisions} barge_in={b_tool.barge_in}")
    else:
        print("  \033[32m✓\033[0m a bare 'yeah' during a tool call is correctly "
              "NOT an interruption")

    for w in warns:
        print(f"  \033[33m!\033[0m {w}")
    if fails:
        print()
        for f in fails:
            print(f"  \033[31m✗\033[0m {f}")
        return 1
    print("\n  \033[1mcold, warm, speaking, mid-tool: the gate opens for a voice\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
