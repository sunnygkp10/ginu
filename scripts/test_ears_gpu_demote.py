#!/usr/bin/env python3
"""`Ears` demotes a failing GPU speech backend to the CPU. Windows GPU build
tasks W13 (warm-up) and W14 (in session).

The real `Ears.load()` and `Ears.transcribe()` run against a fixture table:
STT is `(gpu, cpu)`, two backends written to a temp package whose behaviour
each case sets, and VAD is the deterministic fixture. Every case must end on
the CPU backend with exactly one notice line and the failure written down
(`record_failure`, which `whisper_dml` turns into a failed verdict), and
nothing may raise out of `Ears`.

Run:  python scripts/test_ears_gpu_demote.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok, detail: object = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail != "":
        print(f"        {detail}")


def red_proof(name: str, holds, break_it, fix_it) -> None:
    before = holds()
    broke = False
    try:
        break_it()
        broke = not holds()
    finally:
        fix_it()
    after = holds()
    check(f"red-proof — {name}", before and broke and after,
          f"held before={before}, went red when broken={broke}, "
          f"held after={after}")


os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-gpu-demote-")
from vori.capability import OVERRIDE_ENV  # noqa: E402

os.environ.pop(OVERRIDE_ENV, None)

# ---------------------------------------------------------------------------
# The fixture package
# ---------------------------------------------------------------------------

STT_SRC = textwrap.dedent('''\
    import threading, time
    from vori.inference import roles

    id = {id!r}
    role = roles.STT
    MODE = {{"mode": "ok", "delay": 0.0, "fail_on": None}}
    STATE = {{"failures": [], "calls": 0, "variants": 0}}


    class _STT:
        id = {id!r}
        device = {device!r}
        tier = "turbo" if {device!r} != "cpu" else "small"
        contract = roles.DecodeContract(fallback_temperature=None)

        def transcribe(self, audio, prompt):
            STATE["calls"] += 1
            m = MODE["mode"]
            if MODE["fail_on"] is not None:
                if STATE["calls"] == MODE["fail_on"]:
                    m = MODE["fail_mode"]
                else:
                    m = "ok"
            if m == "raise":
                raise RuntimeError("DXGI_ERROR_DEVICE_REMOVED")
            if m == "oserror":
                raise OSError("[WinError 126] the DLL would not load")
            if m == "hang":
                time.sleep(60)
            if m == "slow" or MODE["delay"]:
                time.sleep(MODE["delay"])
            return f"{{id}} heard {{len(audio)}}"

        def record_failure(self, reason):
            STATE["failures"].append(reason)

        {variant}


    def available(hardware):
        return roles.Availability.yes()


    def build():
        return _STT()
    ''')

VARIANT = textwrap.dedent('''\
    def barge_variant(self):
                STATE["variants"] += 1
                return _STT()''')

_root = Path(tempfile.mkdtemp(prefix="vori-gpu-demote-pkg-"))
(_root / "gpudemote").mkdir()
(_root / "gpudemote" / "__init__.py").write_text("")
(_root / "gpudemote" / "gpu.py").write_text(
    STT_SRC.format(id="gpu", device="gpu", variant="pass"))
(_root / "gpudemote" / "cpu.py").write_text(
    STT_SRC.format(id="cpu", device="cpu", variant=VARIANT))
sys.path.insert(0, str(_root))

import numpy as np  # noqa: E402

from gpudemote import cpu as CPU, gpu as GPU  # noqa: E402
from vori import ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.inference import roles, select, tier  # noqa: E402

HW = roles.Hardware(os="windows", arch="x64", cpu_cores=8, gpu=roles.GPU_DML)
TABLE = {
    roles.STT: {HW.target: (select.Candidate("gpu", "gpu", package="gpudemote"),
                            select.Candidate("cpu", "cpu", package="gpudemote"))},
    roles.VAD: {HW.target: (select.Candidate("fixture", "fixture"),)},
}
REAL_TABLE = select.CANDIDATES

notices: list[str] = []
_real_event = ui.event


def _event(kind, text, *a, **k):
    if "stt:" in str(text):
        notices.append(str(text))
    return _real_event(kind, text, *a, **k)


ui.event = _event


def reset(gpu_mode="ok", gpu_delay=0.0, cpu_mode="ok", deadline=1.5,
          pass_deadline=1.5, fail_on=None, fail_mode=None):
    select.reset()
    select.CANDIDATES = TABLE
    select._hardware = HW
    os.environ.pop(OVERRIDE_ENV, None)
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-gpu-demote-")
    GPU.MODE.update(mode=gpu_mode, delay=gpu_delay, fail_on=fail_on,
                    fail_mode=fail_mode)
    CPU.MODE.update(mode=cpu_mode, delay=0.0, fail_on=None)
    for m in (GPU, CPU):
        m.STATE.update(failures=[], calls=0, variants=0)
    roles.ACCEL_WARM_DEADLINE_S = deadline
    roles.ACCEL_PASS_DEADLINE_S = pass_deadline
    notices.clear()


def load():
    e = Ears(on_utterance=lambda *a, **k: None)
    e.load()
    return e


def ends_on_cpu(e, *, failures=1) -> bool:
    sel = select.choose(roles.STT)
    return (e._whisper.id == "cpu" and sel.name == "cpu"
            and len(notices) == 1 and len(GPU.STATE["failures"]) == failures
            and sel.tried[0].name == "gpu" and sel.tried[0].why != "")


# ---------------------------------------------------------------------------
print("\n\033[1m1. warm-up failures demote to the CPU (W13)\033[0m")

reset(gpu_mode="raise")
e = load()
check("GPU raises at warm-up: ears on the CPU, one line, failure written",
      ends_on_cpu(e), (e._whisper.id, notices, GPU.STATE))
check("...the line says why and where it went",
      notices and "stt: GPU failed (warm-up failed: RuntimeError: "
      "DXGI_ERROR_DEVICE_REMOVED) — using cpu on CPU" in notices[0], notices)
check("...the cadence was measured on the CPU backend",
      e._cadence is not None and e._cadence.pass_s is not None)

reset(gpu_mode="hang", deadline=1.5)
t0 = time.monotonic()
e = load()
took = time.monotonic() - t0
check("GPU hangs at warm-up: demoted at the deadline", ends_on_cpu(e)
      and "warm-up timed out after 1.5 s" in notices[0], notices)
check(f"...load() returned within the deadline plus the rest ({took:.1f} s)",
      took < 1.5 + 6, took)

reset(gpu_mode="slow", gpu_delay=2.5, deadline=5.0)
e = load()
check("GPU warm pass 2.5 s, over the 2.0 s ceiling: demoted",
      ends_on_cpu(e) and "pass 2.5 s over the 2 s ceiling" in notices[0],
      notices)

reset(gpu_mode="slow", gpu_delay=1.0, deadline=5.0)
tier._persist(tier.TierState(tier="turbo", reason=tier.REASON_MEASURED,
                             target=HW.target, accelerated=False,
                             measured_s=0.8, measured_at=1.0,
                             trigger=tier.TRIGGER_FIRST_BOOT, backend="cpu",
                             measured_tier="turbo"))
e = load()
check("GPU 1.0 s against a recorded CPU turbo pass of 0.8 s: demoted",
      ends_on_cpu(e) and "slower than this machine's CPU turbo pass (0.80 s)"
      in notices[0], notices)

reset(gpu_mode="slow", gpu_delay=0.3, deadline=5.0)
e = load()
check("a healthy GPU (0.3 s) is kept, no line, nothing written",
      e._whisper.id == "gpu" and notices == [] and GPU.STATE["failures"] == [],
      (e._whisper.id, notices))

reset(gpu_mode="raise")
os.environ[OVERRIDE_ENV] = "stt=gpu"
select.reset()
select.CANDIDATES, select._hardware = TABLE, HW
e = load()
os.environ.pop(OVERRIDE_ENV, None)
check("VORI_BACKENDS=stt=gpu: the override holds, the line says so",
      e._whisper.id == "gpu" and notices and "VORI_BACKENDS holds gpu"
      in notices[0], notices)

reset(gpu_mode="raise", cpu_mode="oserror")
select.CANDIDATES = {roles.STT: {HW.target: (TABLE[roles.STT][HW.target][1],)},
                     roles.VAD: TABLE[roles.VAD]}
err = None
try:
    load()
except OSError as x:
    err = x
check("a CPU backend that raises OSError still propagates (today's rule)",
      isinstance(err, OSError), repr(err))

reset(gpu_mode="raise", cpu_mode="oserror")
err = None
try:
    load()
except OSError as x:
    err = x
check("...and so does the CPU candidate's OSError after a GPU demotion",
      isinstance(err, OSError) and len(notices) == 1, (repr(err), notices))

def _safe_transcribe(e) -> str:
    try:
        return e.transcribe(np.zeros(16_000 * 2, dtype=np.float32))[0]
    except Exception:                                       # noqa: BLE001
        return ""


real_warm_acc = Ears._warm_accelerated
red_proof(
    "the GPU branch is what turns a GPU warm-up error into a demotion "
    "(without it, the session keeps the broken GPU)",
    holds=lambda: (reset(gpu_mode="raise"), load()._whisper.id == "cpu")[-1],
    break_it=lambda: setattr(Ears, "_warm_accelerated",
                             lambda self, sel: __import__(
                                 "vori.inference.budget",
                                 fromlist=["x"]).default_cadence()),
    fix_it=lambda: setattr(Ears, "_warm_accelerated", real_warm_acc),
)

# ---------------------------------------------------------------------------
print("\n\033[1m2. failures in the middle of a session (W14)\033[0m")
from vori import drops  # noqa: E402

rows: list[dict] = []
_real_trace = drops.trace


def _trace(kind, **kw):
    if kind == "asr_pass":
        rows.append(kw)
    return _real_trace(kind, **kw)


drops.trace = _trace
CLIP = np.zeros(16_000 * 2, dtype=np.float32)

reset(fail_on=4, fail_mode="raise")         # call 1 is the warm-up
e = load()
rows.clear()
heard = [e.transcribe(CLIP)[0] for _ in range(3)]
check("a GPU that raises on its third utterance loses no words: the third "
      "transcript is the CPU's", heard[:2] == ["gpu heard 32000"] * 2
      and heard[2] == "cpu heard 32000", heard)
check("...one line, the failure written, the selection moved",
      ends_on_cpu(e), (notices, GPU.STATE["failures"]))
check("...one asr_pass row per pass, naming the backend that answered",
      [r.get("model") for r in rows] == ["gpu", "gpu", "cpu"],
      [r.get("model") for r in rows])
deadline = time.monotonic() + 3
while e._barge_whisper is None and time.monotonic() < deadline:
    time.sleep(0.05)
check("the CPU candidate's barge variant is opened after the demotion",
      CPU.STATE["variants"] >= 1 and e._barge_whisper is not None,
      CPU.STATE["variants"])
check("...the cadence was re-measured on the CPU and the GPU's live samples "
      "dropped", e._cadence is not None and len(e._pass_samples) <= 1,
      list(e._pass_samples))
check("the next utterance stays on the CPU, no second line",
      e.transcribe(CLIP)[0] == "cpu heard 32000" and len(notices) == 1)

reset(fail_on=3, fail_mode="hang", pass_deadline=1.5)
e = load()
text, _took = e.transcribe(CLIP)
text2, _ = e.transcribe(CLIP)
check("a GPU pass that hangs is cut off and retried on the CPU",
      (text, text2) == ("gpu heard 32000", "cpu heard 32000")
      and "pass timed out after 1.5 s" in notices[0], (text, text2, notices))
reset(fail_on=2, fail_mode="hang", pass_deadline=1.5)
e = load()
t0 = time.monotonic()
text, _ = e.transcribe(CLIP)
took = time.monotonic() - t0
check(f"(the hang on the very first utterance: {took:.2f} s, under 3.5 s)",
      text == "cpu heard 32000" and took < 1.5 + 2, (text, took))

reset(fail_on=2, fail_mode="raise", cpu_mode="raise")
CPU.MODE["mode"] = "ok"
e = load()
CPU.MODE["mode"] = "raise"
CFG.BARGE_TINY_STT = False          # its warm-up would share the call count
err = None
try:
    e.transcribe(CLIP)
except Exception as x:                                      # noqa: BLE001
    err = x
CFG.BARGE_TINY_STT = True
check("the retry happens once: a CPU that also fails is today's error, "
      "not a loop (one warm-up pass, one retry)", isinstance(err, RuntimeError)
      and CPU.STATE["calls"] == 2 and len(notices) == 1,
      (repr(err), CPU.STATE["calls"], notices))

reset(fail_on=2, fail_mode="raise")
os.environ[OVERRIDE_ENV] = "stt=gpu"
select.reset()
select.CANDIDATES, select._hardware = TABLE, HW
e = load()
os.environ.pop(OVERRIDE_ENV, None)
err = None
try:
    e.transcribe(CLIP)
except roles.AcceleratorFailed as x:
    err = x
check("an override holding the GPU is not demoted mid-session: the error "
      "surfaces, as an override's failure always has",
      err is not None and e._whisper.id == "gpu")

real_demote_live = Ears._demote_live
red_proof(
    "the in-session demotion is what saves the utterance",
    holds=lambda: (reset(fail_on=2, fail_mode="raise"),
                   _safe_transcribe(load()) == "cpu heard 32000")[-1],
    break_it=lambda: setattr(Ears, "_demote_live", lambda self, why: False),
    fix_it=lambda: setattr(Ears, "_demote_live", real_demote_live),
)

# ---------------------------------------------------------------------------
print("\n\033[1m3. the first graphics-card probe is shown, not silent "
      "(W16)\033[0m")
import contextlib  # noqa: E402

from vori.inference.backends import _accel  # noqa: E402

stages: list[str] = []
order: list[str] = []


@contextlib.contextmanager
def recorder(label):
    stages.append(label)
    order.append("open")
    yield
    order.append("close")


real_pending, real_probe = select.accelerator_probe_pending, select.probe_accelerators
try:
    reset(gpu_mode="ok")
    select.accelerator_probe_pending = lambda role: True
    select.probe_accelerators = lambda role: order.append("probe")
    e = Ears(on_utterance=lambda *a, **k: None)
    e.load(accel_stage=recorder)
    check("no verdict yet: one stage, 'checking the graphics card', around "
          "the probe", stages == ["checking the graphics card"]
          and order == ["open", "probe", "close"], (stages, order))
    stages.clear()
    order.clear()
    reset(gpu_mode="ok")
    select.accelerator_probe_pending = lambda role: False
    e = Ears(on_utterance=lambda *a, **k: None)
    e.load(accel_stage=recorder)
    check("a verdict already cached: no stage, no probe", stages == []
          and order == [], (stages, order))
finally:
    select.accelerator_probe_pending = real_pending
    select.probe_accelerators = real_probe

# The real check, against the real _accel, on a fake Windows box.
fake_child = Path(tempfile.mkdtemp(prefix="vori-probe-")) / "p.py"
fake_child.write_text("import json; print(json.dumps({'ok': True, 'why': ''}))")
_accel._PROBE_ARGV = [sys.executable, str(fake_child)]
dml_row = {roles.STT: {HW.target: (select.Candidate("whisper_dml", "stt_whisper_dml"),
                                   select.Candidate("cpu", "cpu", package="gpudemote"))}}
reset()
select.CANDIDATES = dml_row
check("whisper_dml in the row, no device verdict: a first probe is pending",
      select.accelerator_probe_pending(roles.STT) is True)
before = _accel.spawns
select.probe_accelerators(roles.STT)
check("...probe_accelerators runs it once, and then nothing is pending",
      _accel.spawns - before == 1
      and select.accelerator_probe_pending(roles.STT) is False)
reset()
select.CANDIDATES = REAL_TABLE
check("today's real table puts whisper_dml first on Windows (W20): with no "
      "verdict yet, the first probe is pending, so the stage shows once",
      select.accelerator_probe_pending(roles.STT) is True)
reset()
select.CANDIDATES = dml_row
select._hardware = roles.Hardware(os="darwin", arch="arm64", cpu_cores=8,
                                  gpu=roles.GPU_APPLE)
check("off Windows: nothing pending", select.accelerator_probe_pending(
    roles.STT) is False)


class _Iface:
    def __init__(self):
        self.lines = []

    def event(self, kind, text, level=None, *a, **k):
        self.lines.append((kind, text, level))

    def _record(self, *a, **k):
        pass

    def _verdict(self, *a, **k):
        pass


fi = _Iface()
st = ui.Stage(fi, "checking the graphics card", animate=False)
check("in plain output the stage is a KIND_NOTICE line at QUIET (shown on "
      "the machine panel, never spoken)", fi.lines and fi.lines[0]
      == (ui.KIND_NOTICE, "  · checking the graphics card…", ui.QUIET)
      and st.animated is False, fi.lines)

select.CANDIDATES = REAL_TABLE
select.reset()
_ = np
print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
