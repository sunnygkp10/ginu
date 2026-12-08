#!/usr/bin/env python3
"""An "audio death", pinned at the behaviour, not the flags. It was
re-investigated and most of the original story did not survive:
the timeline had been assembled from two clocks (the machine ledger is UTC, the
drop log is local), which put the device change 39 minutes *before* an absence
latch it actually followed. The ears loop never stopped, the eight "utterances"
were Whisper hallucinating on a quiet room, and the silence was a manual pause.

What survived is worth keeping, and is what §1–§4 pin:

  1. A CoreAudio index is only valid for one enumeration, so nothing may hold
     one across a table rebuild. Track a stable identity (UID, name as
     fallback), re-resolve identity→index after the change, and — when the
     identity no longer resolves — fall back to the system default and SAY SO
     instead of `SystemExit` out of a daemon thread.
  2. The coupling probe's `sd.wait()` was unbounded — playback into a gone
     device never reports finished, so the probe could wedge `/remeasure` for
     the life of the process. **T2.8 (`a751edde`) removed the cause rather
     than the symptom:** `AudioDevice.play()` queues and returns without
     blocking (§2.11.3's contract), so there is no unbounded wait left to
     bound, and the `_drain_playback` deadline dance that used to guard it is
     deleted. §3 therefore pins the DELETION — the helper stays gone and no
     `sd.wait()` call comes back — plus the half that survived, which is that
     `detect` turns a raising `measure` into "no answer" rather than a hang.
  3. Zero frames must never read as "the room went quiet". Proven to the
     second: `re-measuring the room…` and `gone quiet`
     share a timestamp, because `mark_alive()` bumped `_last_voiced_at` and
     the absence door read the reprobe's own bookkeeping as speech.

§5 and §6 are the observability half — the reason a healthy session read as a
dead one for a whole morning:

  5. `⏸ paused` reached the machine ledger and `▶ resumed` reached no ledger
     anywhere, so three ordinary pauses read as a session wedged shut.
  6. `_listen_loop` was a 470-line thread body with no guard, so "it died
     silently" could be neither proven nor ruled out. Now it cannot die quietly.

No audio, no threads, no PortAudio — every behaviour here is a pure function or
an unbound method over stubs, so it can be proven from a script. Every
assertion was made to go red on purpose before being relied on.

Run:  .venv/bin/python scripts/test_audiodevidx.py
"""
from __future__ import annotations

import ast
import os
import pathlib
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from vori import coupling  # noqa: E402
from vori import devices  # noqa: E402
from vori import ui as ui_mod  # noqa: E402
from vori import config as config_mod  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

# Hermetic: `Ears()` builds a Rhythm, which reads the real learned floor from
# ~/.vori/rhythm.json and says so out loud when it is above the session-start
# ceiling. That made every "what did Ears say" assertion depend on whose
# machine ran the script. No prior path = the default floor, silently.
CFG.RHYTHM_PRIOR_PATH = ""

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# ---------------------------------------------------------------------------
# §1  track by stable identity, not index (pure)
# ---------------------------------------------------------------------------

print("\n  §1  devices.stable_identity / resolve_by_identity\n")

check("UID beats name", devices.stable_identity("uid-airpods", "AirPods Pro"),
      "uid-airpods")
check("name is the fallback when there is no UID",
      devices.stable_identity(None, "Built-in Mic"), "Built-in Mic")
check("no identity at all is None", devices.stable_identity(None, None), None)


def row(name, uid, ins, outs):
    return {"name": name, "uid": uid,
            "max_input_channels": ins, "max_output_channels": outs}


# A device table, then the SAME table after a rebuild that re-enumerated it —
# the AirPods have a different index now, and a dock has appeared in their old
# slot. The identity (uid) is what must survive; the index must not.
BEFORE = [
    row("AirPods Pro", "uid-airpods", 1, 2),
    row("Built-in Mic", "uid-builtin", 1, 0),
    row("Built-in Speakers", "uid-speakers", 0, 2),
]
AFTER = [
    row("Dock USB", "uid-dock", 1, 2),          # now owns index 0
    row("Built-in Mic", "uid-builtin", 1, 0),
    row("AirPods Pro", "uid-airpods", 1, 2),    # index moved 0 -> 2
    row("Built-in Speakers", "uid-speakers", 0, 2),
]

check("an identity captured at bind time re-resolves to the NEW index",
      devices.resolve_by_identity(AFTER, "uid-airpods", want_input=True), 2)
check("...and a name-only identity resolves by name after the rebuild",
      devices.resolve_by_identity(AFTER, "Built-in Mic", want_input=True), 1)
check("an identity whose device left resolves to None (caller falls back)",
      devices.resolve_by_identity(AFTER, "uid-usb-dac", want_input=True), None)
check("an output-only device is not found as an input",
      devices.resolve_by_identity(AFTER, "uid-speakers", want_input=True), None)
check("...but IS found as an output",
      devices.resolve_by_identity(AFTER, "uid-speakers", want_input=False), 3)
check("an empty identity never resolves to an index",
      devices.resolve_by_identity(AFTER, "", want_input=True), None)


# ---------------------------------------------------------------------------
# §2  a gone device falls back to default and says so, instead of raising
# ---------------------------------------------------------------------------

print("\n  §2  config.resolve_device(fallback=True)\n")


class FakeSD:
    """`sounddevice`, reduced to a device table `resolve_device` reads."""

    def __init__(self, table):
        self.table = table

    def query_devices(self):
        return list(self.table)


# A table with no AirPods: the name the config held is now gone.
fake = FakeSD([
    row("MacBook Microphone", None, 1, 0),
    row("MacBook Speakers", None, 0, 2),
])
_prev_sd = sys.modules.get("sounddevice")
sys.modules["sounddevice"] = fake

_real_ui_event = ui_mod.event
_seen: list[tuple[str, str]] = []
ui_mod.event = lambda kind, text, level=0: _seen.append((kind, text))
try:
    check("a present device still resolves to its index",
          config_mod.resolve_device("MacBook", want_input=True), 0)
    got = config_mod.resolve_device("AirPods Pro", want_input=True,
                                    fallback=True)
    check("a gone named device falls back to the default (None)", got, None)
    check("...and SAYS SO in the log",
          any("falling back" in t for _, t in _seen), True)
    _seen.clear()
    check("an empty spec is still the default",
          config_mod.resolve_device("", want_input=True, fallback=True), None)
    check("...without emitting a fallback line for it", _seen, [])
    check("an index spec is still taken literally",
          config_mod.resolve_device("4", want_input=True, fallback=True), 4)
finally:
    ui_mod.event = _real_ui_event
    if _prev_sd is None:
        del sys.modules["sounddevice"]
    else:
        sys.modules["sounddevice"] = _prev_sd

# The startup contract is unchanged: without `fallback`, a missing named
# device is a loud config error, not a silent substitution.
sys.modules["sounddevice"] = fake
try:
    try:
        config_mod.resolve_device("AirPods Pro", want_input=True)
        check("startup still raises on a missing named device", False, True)
    except SystemExit:
        check("startup still raises on a missing named device", True, True)
finally:
    if _prev_sd is None:
        del sys.modules["sounddevice"]
    else:
        sys.modules["sounddevice"] = _prev_sd


# ---------------------------------------------------------------------------
# §3  the probe cannot hang
# ---------------------------------------------------------------------------

print("\n  §3  the deadline dance is gone / detect on a timed-out probe\n")

# This section used to drive `coupling._drain_playback` directly — a
# deadline-and-abort dance that existed to stop the probe wedging on a device
# that had left mid-playback (audio death). **T2.8 deleted it**
# (`a751edde`), and deleting it was the point: `AudioDevice.play()` queues and
# returns without blocking, per §2.11.3's contract, so the wedge that dance
# guarded against cannot happen through the seam at all.
#
# Testing a deleted function is impossible, so this asserts the DELETION
# instead, which is the property that now matters. Two ways the old shape could
# creep back — a resurrected helper, or a bare blocking wait inside the probe —
# and both are refused here rather than left to be rediscovered as a hang.
check("the drain helper stays deleted — play() does not block, so nothing "
      "needs draining", hasattr(coupling, "_drain_playback"), False)
# Walked as an AST, not grepped: `coupling.py` mentions `sd.wait()` four times
# in prose, every one of them explaining that it is gone. A text search finds
# the explanation and calls it the crime.
_coupling_ast = ast.parse(pathlib.Path(coupling.__file__).read_text())
_blocking_waits = [
    node for node in ast.walk(_coupling_ast)
    if isinstance(node, ast.Call)
    and isinstance(node.func, ast.Attribute) and node.func.attr == "wait"
    and isinstance(node.func.value, ast.Name) and node.func.value.id == "sd"
]
check("...and the probe path never falls back to a blocking sd.wait()",
      len(_blocking_waits), 0)

# What DID survive the deletion is the contract at the caller: `measure` can
# still raise (a refusal, or anything else), and `detect` must turn that into
# "no answer" rather than propagating or hanging. That is unchanged and is
# still worth holding, so the rest of this section is as it was.
#
# `output_is_loudspeaker` is stubbed to `None` for the duration, and that is
# not a workaround — it is the precondition. `detect()`
# answers from the OS device table first where the table can decide, so on
# this machine (built-in speakers, transport `bltn`, data source `ispk`) the
# probe is never reached and `measure` is never called. `None` is the
# undecidable case — a Bluetooth output, a USB device, an aggregate — which
# is exactly and only when a probe runs at all, so it is the state this
# section's contract lives in.
_real_measure = coupling.measure
_real_loudspeaker = coupling.output_is_loudspeaker


def _boom():
    raise TimeoutError("probe playback did not finish within 5.0s")


coupling.measure = _boom
coupling.output_is_loudspeaker = lambda: None
try:
    verdict = coupling.detect(force=True)
finally:
    coupling.measure = _real_measure
    coupling.output_is_loudspeaker = _real_loudspeaker
check("a probe that timed out reports no coupling (None), never a hang",
      verdict, None)


# ---------------------------------------------------------------------------
# §4  zero frames is a broken device, not a quiet room
# ---------------------------------------------------------------------------

print("\n  §4  frames_since_bind gates the absence door\n")

e = Ears(on_utterance=lambda *a, **k: None)
check("a fresh binding has seen no frames", e.frames_since_bind, 0)
e._feed(np.zeros(512, dtype=np.float32))
e._feed(np.zeros(512, dtype=np.float32))
check("_feed counts every frame, silent or not", e.frames_since_bind, 2)
check("...but a silent frame never counts as speech", e._last_voiced_at, 0.0)

# `mark_alive` (the reprobe's start/end bookkeeping) must not fake speech.
e.mark_alive()
check("mark_alive does not invent a voiced moment", e._last_voiced_at, 0.0)
check("...while still dating the health clocks", e.last_frame_at > 0, True)

# A rebind resets the counter — the absence detector must judge the NEW device
# by frames the NEW device delivers, not the old one's.
class FakeSource:
    on_audio = None


e.rebind_source(FakeSource())
check("rebind_source resets the frame counter", e.frames_since_bind, 0)


class AbsenceRig:
    """`VoiceSession._should_park_for_absence`, unbound, over stubs."""

    _should_park = VoiceSession._absence_suspected
    _should_park_silently = VoiceSession._should_park_for_absence
    _absence_suspected = VoiceSession._absence_suspected

    def __init__(self):
        self.mode = ui_mod.VOICE
        self.ears = e
        self._last_nudge_at = 0.0
        self._awaiting_worker_reports = lambda: False

    def park(self) -> bool:
        return self._should_park()

    def park_silently(self) -> bool:
        return self._should_park_silently()


# The full condition: we asked (nudge recorded), the room audibly answered
# with speech AFTER the nudge, and audio had actually arrived since bind.
rig = AbsenceRig()
rig.ears.frames_since_bind = 3
rig._last_nudge_at = 10.0
rig.ears._last_voiced_at = 20.0          # speech after the nudge
check("speech after the nudge, with frames arriving, parks", rig.park(), True)

# THE FIX: zero frames since bind is a broken device, not a quiet room.
rig.ears.frames_since_bind = 0
rig.ears._last_voiced_at = 20.0
check("ZERO FRAMES since bind never latches named-only", rig.park(), False)

# A room that actually went silent (frames arrived, but nothing voiced after
# the nudge) also must not park.
rig.ears.frames_since_bind = 3
rig.ears._last_voiced_at = 5.0           # voiced BEFORE the nudge
check("a genuinely silent room does not park", rig.park(), False)

# The rest of the existing refusals stay intact.
rig.ears._last_voiced_at = 20.0
rig._last_nudge_at = 0.0                 # never asked
check("never nudged, no park", rig.park(), False)
rig._last_nudge_at = 10.0
rig.mode = ui_mod.TEXT
check("text mode never parks", rig.park(), False)
rig.mode = ui_mod.VOICE
rig.ears = None
check("no ears, no park", rig.park(), False)
rig.ears = e
rig._awaiting_worker_reports = lambda: True
check("a live worker report holds the door open", rig.park(), False)
rig._awaiting_worker_reports = lambda: False

# ABSENCE switched off disables the door entirely.
_real_absence = CFG.ABSENCE
CFG.ABSENCE = False
rig.ears.frames_since_bind = 3
rig.ears._last_voiced_at = 20.0
check("ABSENCE off disables the silent park", rig.park_silently(), False)
check("...but the evidence still reads, so Ginu can ASK", rig.park(), True)
CFG.ABSENCE = _real_absence


# ---------------------------------------------------------------------------
# §5  both edges of the pause switch reach the durable ledger
# ---------------------------------------------------------------------------
#
# The observability half of the failure. `⏸ paused` is emitted as kind
# `"system"` — not a declared kind, so
# `channel_of` routes it MACHINE through the unknown-kind default — and lands
# in `logs/machine/<day>.jsonl`. `▶ resumed` is `KIND_MARK`, which routes
# CONVERSATION, and the conversation ledger persists turns, not marks. So the
# pause edge was on disk and the resume edge was on no disk anywhere, and
# three pauses with no resumes read as a session wedged shut.
#
# What is pinned is the invariant, not the wording: whatever each edge prints,
# a reader of the MACHINE channel can tell both of them happened, and which
# door was used.

print("\n  §5  pause and resume are equally findable in the machine ledger\n")


class Recorder:
    """Enough `Interface` to see which channel each line was routed to."""

    def __init__(self):
        self.rows: list[tuple[str, str]] = []
        self.machine = type("M", (), {"pause_at": 0.0})()

    def event(self, kind, text, level=1, status=None):
        self.rows.append((kind, text))

    def take_pending(self):
        return []

    def clear_pending(self):
        pass

    def machine_rows(self) -> list[str]:
        """Only what would have been written to `logs/machine` — i.e. the
        lines `Interface._record` routes away from the conversation."""
        return [t for k, t in self.rows
                if ui_mod.channel_of(k) == ui_mod.MACHINE]


class PauseRig:
    """`VoiceSession._set_paused`, unbound, over stubs. No audio, no threads:
    every side effect it reaches for is replaced with a no-op, so what is
    left to observe is exactly the logging."""

    _set_paused = VoiceSession._set_paused
    _player_pause = lambda self, reason: None   # pages player: not under test
    _record_pause_edge = VoiceSession._record_pause_edge
    _pause_divider = VoiceSession._pause_divider
    _held_for = staticmethod(VoiceSession._held_for)

    def __init__(self):
        self.ui = Recorder()
        self._paused = False
        self._pause_started_at = 0.0
        self.transcript: list[str] = []
        for name in ("_state_machine_pause_sync", "_cut_speech_for_pause",
                     "_publish_paused", "_forget_spoken"):
            setattr(self, name, lambda: None)
        self._log = self.transcript.append
        self._clear_chain_stop = lambda _why: None
        self._start_resume_delivery = lambda _since: None


_real_write, _real_clear = None, None
import vori.pause as pause_mod  # noqa: E402

_real_write, _real_clear = pause_mod.write, pause_mod.clear
pause_mod.write = lambda _since: None
pause_mod.clear = lambda: None
try:
    p = PauseRig()
    check("pausing is a change", p._set_paused(True, door="ui-pause"), True)
    paused_rows = p.ui.machine_rows()
    check("the pause edge reaches the machine ledger",
          any("[pause] paused (ui-pause)" in r for r in paused_rows), True)

    check("pausing twice is not", p._set_paused(True, door="ui-pause"), False)
    check("...and writes no second row", p.ui.machine_rows(), paused_rows)

    check("resuming is a change", p._set_paused(False, door="ui-pause"), True)
    resumed_rows = [r for r in p.ui.machine_rows() if r not in paused_rows]
    # THE FIX. Before it, this list was empty: the resume edge existed only as
    # a conversation-channel mark, which no JSONL on disk carries.
    check("THE RESUME EDGE REACHES THE MACHINE LEDGER TOO",
          any("[pause] resumed (ui-pause)" in r for r in resumed_rows), True)
    check("...and names the door that did it",
          all("unknown" not in r for r in resumed_rows), True)

    # The label the ledger will file both rows under, so they read as one
    # story rather than two unrelated lines (`machine_log._LABEL_RE`).
    from vori.storage import machine as machine_log  # noqa: E402
    labels = [machine_log._LABEL_RE.match(r.strip()).group(1)
              for r in p.ui.machine_rows()
              if machine_log._LABEL_RE.match(r.strip())]
    check("both edges file under the same ledger label",
          sorted(set(labels)), ["pause"])

    # A door nobody named still records — an unattributed edge is worth more
    # than no edge, and "unknown" is the honest word for it.
    q = PauseRig()
    q._set_paused(True)
    check("an unnamed door still records, and says unknown",
          any("[pause] paused (unknown)" in r for r in q.ui.machine_rows()),
          True)
finally:
    pause_mod.write, pause_mod.clear = _real_write, _real_clear


# ---------------------------------------------------------------------------
# §6  a listen loop that dies says so
# ---------------------------------------------------------------------------
#
# "The ears loop stopped dead, with NO traceback logged" was the unexplained
# symptom. It had not stopped — but nothing in
# the code could have told anyone either way, because `_listen_loop` was a
# 470-line thread body started with a bare `threading.Thread(target=...)`:
# an exception out of it goes to `threading.excepthook`, onto a stderr
# prompt_toolkit owns, and into nothing at all.

print("\n  §6  the listen loop cannot die quietly\n")

_said: list[tuple[str, str]] = []
_real_event = ui_mod.event
ui_mod.event = lambda kind, text, level=1: _said.append((kind, text))
try:
    boom = Ears(on_utterance=lambda *a, **k: None)

    def _explode():
        raise RuntimeError("PortAudio went away")

    boom._listen_loop = _explode
    boom._guarded_listen_loop()          # must return, not propagate
    check("a loop that raises is reported as an error",
          [k for k, _ in _said], ["error"])
    check("...naming the exception", "PortAudio went away" in _said[0][1], True)
    check("...with a traceback, which is what was missing",
          "Traceback (most recent call last)" in _said[0][1], True)
    check("...and says what it costs the user",
          "will be heard" in _said[0][1], True)

    # A clean return while still running is the same deafness without the
    # exception, and must be just as loud.
    _said.clear()
    quiet = Ears(on_utterance=lambda *a, **k: None)
    quiet._listen_loop = lambda: None
    quiet._running.set()
    quiet._guarded_listen_loop()
    check("a loop that just returns while running is reported too",
          [k for k, _ in _said], ["error"])

    # Shutdown is the one exit that is allowed to be silent.
    _said.clear()
    done = Ears(on_utterance=lambda *a, **k: None)
    done._listen_loop = lambda: None
    done._running.clear()
    done._guarded_listen_loop()
    check("a loop that returns after stop() says nothing", _said, [])

    # A BaseException that is NOT an Exception still counts — the layers under
    # this one are C extensions, and which class killed the mic is never a
    # reason to lose the fact that it died. (Deliberately not `MemoryError`,
    # which is an ordinary `Exception` and so would pass against a handler
    # that only caught `Exception` — the assertion has to be able to tell the
    # two apart to be worth writing.)
    class NotAnException(BaseException):
        pass

    _said.clear()
    odd = Ears(on_utterance=lambda *a, **k: None)

    def _base_boom():
        raise NotAnException("the C layer took the thread with it")

    odd._listen_loop = _base_boom
    odd._guarded_listen_loop()
    check("a BaseException is reported, not swallowed",
          [k for k, _ in _said], ["error"])

    # ...but the process leaving is not this component's business.
    left = Ears(on_utterance=lambda *a, **k: None)

    def _leaving():
        raise SystemExit(0)

    left._listen_loop = _leaving
    try:
        left._guarded_listen_loop()
        raised_exit = False
    except SystemExit:
        raised_exit = True
    check("SystemExit is re-raised, never reported as a mic failure",
          raised_exit, True)
finally:
    ui_mod.event = _real_event


print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
