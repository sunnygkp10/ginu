#!/usr/bin/env python3
"""Every way GPU speech on Linux can fail, and where each one lands. Linux
plan L32: the sibling of `test_stt_gpu_fallback_matrix.py` (Windows W18).

The STT row is `(ct2_cuda, ct2)`: the real `stt_ct2_cuda` module, probed
through the real `_accel` with a fake probe child, opening a fake
CTranslate2/faster-whisper runtime, ahead of a CPU stand-in filed as `ct2`.
VAD is the fixture. "Linux x64" is a `Hardware` record and a patched target
key. Each row runs the real `Ears.load()` and `Ears.transcribe()` and
asserts:

  - the session ends on the CPU candidate (`ct2`),
  - exactly one reason is recorded — a `tried` entry for a GPU that was
    never selected, or one notice line for one that was demoted,
  - nothing raises out of `Ears.load()` or `Ears.transcribe()`,
  - the wall time stays under the row's named limit plus a second.

`--real-row` runs the same rows against the shipped `select.CANDIDATES`
instead of the fixture table (the activation commit's check, L33).

Run:  python scripts/test_stt_gpu_fallback_matrix_linux.py [--real-row]
"""
from __future__ import annotations

import contextlib
import dataclasses
import importlib.util
import json
import os
import sys
import tempfile
import textwrap
import time
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []
REAL_ROW = "--real-row" in sys.argv


def check(name: str, ok, detail: object = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail != "":
        print(f"        {detail}")


os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-cuda-matrix-")
from vori.capability import OVERRIDE_ENV  # noqa: E402

os.environ.pop(OVERRIDE_ENV, None)

import numpy as np  # noqa: E402

from vori import capability, ui  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.inference import roles, select, tier, weights  # noqa: E402
from vori.inference.backends import _accel, _ct2_cuda  # noqa: E402
from vori.inference.backends import stt_ct2_cuda as C  # noqa: E402
from vori.storage import paths  # noqa: E402

LX = roles.Hardware(os="linux", arch="x64", cpu_cores=8, gpu=roles.GPU_NONE)

# -- the CPU stand-in, filed as ct2 ------------------------------------------
_pkg = Path(tempfile.mkdtemp(prefix="vori-cuda-matrix-pkg-"))
(_pkg / "cudamatrixcpu").mkdir()
(_pkg / "cudamatrixcpu" / "__init__.py").write_text("")
(_pkg / "cudamatrixcpu" / "ct2.py").write_text(textwrap.dedent('''\
    from vori.inference import roles
    id = "ct2"
    role = roles.STT
    device = "cpu"

    class _S:
        id = "ct2"
        device = "cpu"
        tier = "small"
        contract = roles.DecodeContract(fallback_temperature=None)
        def transcribe(self, audio, prompt):
            return "cpu heard you"

    def available(hw):
        return roles.Availability.yes()

    def build():
        return _S()
    '''))
sys.path.insert(0, str(_pkg))

REAL_TABLE = select.CANDIDATES
if REAL_ROW:
    TABLE = {**REAL_TABLE, roles.STT: {
        **REAL_TABLE[roles.STT],
        LX.target: tuple(
            c if c.name != "ct2" else select.Candidate("ct2", "ct2",
                                                       package="cudamatrixcpu")
            for c in REAL_TABLE[roles.STT].get(LX.target, ()))},
        roles.VAD: {LX.target: (select.Candidate("fixture", "fixture"),)}}
else:
    TABLE = {
        roles.STT: {LX.target: (select.Candidate("ct2_cuda", "stt_ct2_cuda"),
                                select.Candidate("ct2", "ct2",
                                                 package="cudamatrixcpu"))},
        roles.VAD: {LX.target: (select.Candidate("fixture", "fixture"),)},
    }

# -- the fake probe child ----------------------------------------------------
# With PYTHONFAULTHANDLER set in the caller's environment, the crashing fake
# prints a traceback to stderr and the reason quotes that instead of the exit
# code. The real probe's children never set it; neither should the fake.
os.environ.pop("PYTHONFAULTHANDLER", None)
_child = Path(tempfile.mkdtemp(prefix="vori-cuda-matrix-child-")) / "probe.py"
_child.write_text(textwrap.dedent('''\
    import json, os, sys, time
    provider, step = sys.argv[1], sys.argv[2]
    want = os.environ.get("FAKE_" + step.upper(), "ok")
    if want == "hang":
        time.sleep(60)
    if want == "crash":
        os.abort()
    if want == "ok":
        print(json.dumps({"ok": True, "why": "", "adapter": "Tesla T4",
                          "vendor_id": 4318, "device_id": 0, "driver": "550"}))
    elif want.startswith("oom:"):
        print(json.dumps({"ok": False, "why": want[4:], "transient": True}))
    else:
        print(json.dumps({"ok": False, "why": want}))
    '''))
_accel._PROBE_ARGV = [sys.executable, str(_child)]
_real_cuda = _accel.PROVIDERS["cuda"]
PROBE_LIMIT = 2.0
_accel.PROVIDERS["cuda"] = dataclasses.replace(
    _real_cuda, fingerprint=lambda: {"drivers": "fake", "os": "1",
                                     "runtime": "x", "cards": "10de:1eb8",
                                     "libs": "cublas-x"},
    timeouts={"driver": (PROBE_LIMIT, PROBE_LIMIT),
              "decode": (PROBE_LIMIT, PROBE_LIMIT)})

# -- the fake runtime (CTranslate2 + faster-whisper) --------------------------


class Rig:
    def __init__(self, **kw):
        self.words, self.delay_s = "gpu heard you", 0.0
        self.open_error = self.pass_error = None
        self.__dict__.update(kw)


RIG = Rig()


def _install_runtime():
    ct2 = types.ModuleType("ctranslate2")
    ct2.get_cuda_device_count = lambda: 1
    ct2.get_supported_compute_types = lambda dev, idx=0: {"float16", "int8"}
    fw = types.ModuleType("faster_whisper")

    class Seg:
        def __init__(self, text):
            self.text = text

    class WhisperModel:
        def __init__(self, path, **kw):
            if RIG.open_error:
                raise RIG.open_error

        def transcribe(self, audio, **kw):
            if RIG.delay_s:
                time.sleep(RIG.delay_s)
            if RIG.pass_error:
                raise RIG.pass_error
            return iter([Seg(RIG.words)]), None

    fw.WhisperModel = WhisperModel
    sys.modules.update(ctranslate2=ct2, faster_whisper=fw)
    _ct2_cuda._dlopen = lambda path: path


_install_runtime()

notices: list[str] = []
_real_event = ui.event


def _event(kind, text, *a, **k):
    if "stt:" in str(text):
        notices.append(str(text))
    return _real_event(kind, text, *a, **k)


ui.event = _event
WARM_LIMIT, PASS_LIMIT = 1.5, 1.5
CLIP = np.zeros(16_000 * 2, dtype=np.float32)
_real_spec = importlib.util.find_spec


def _spec(name, *a, **k):
    if name == "faster_whisper":
        return object()
    return _real_spec(name, *a, **k)


def put_libs():
    d = weights.cuda_libs_dir()
    d.mkdir(parents=True, exist_ok=True)
    w = weights._cuda_libs_row()
    for member, size in w["members"].items():
        with open(d / weights._unpacked_name(member), "wb") as f:
            f.truncate(size)            # sparse: the right size, no bytes
    weights._marker(w).write_text(json.dumps({"sha256": w["sha256"]}))


def fresh(driver="ok", decode="ok", libs=True, turbo=True, rig=None,
          override=None):
    global RIG
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-cuda-matrix-")
    os.environ["FAKE_DRIVER"], os.environ["FAKE_DECODE"] = driver, decode
    select.reset()
    select.CANDIDATES = TABLE
    select._hardware = LX
    if override:
        os.environ[OVERRIDE_ENV] = override
    else:
        os.environ.pop(OVERRIDE_ENV, None)
    roles.ACCEL_WARM_DEADLINE_S = WARM_LIMIT
    roles.ACCEL_PASS_DEADLINE_S = PASS_LIMIT
    notices.clear()
    RIG = rig or Rig()
    if libs:
        put_libs()
    if turbo:
        d = C.model_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / "model.bin").write_bytes(b"x")


@contextlib.contextmanager
def on_linux():
    with mock.patch.object(capability, "target_key", lambda *a, **k: LX.target), \
            mock.patch.object(C, "_nvidia_present", lambda: True), \
            mock.patch("importlib.util.find_spec", side_effect=_spec):
        yield


def session(*, utterances=1, before_pass=None):
    texts, err, e = [], None, None
    with on_linux():
        try:
            e = Ears(on_utterance=lambda *a, **k: None)
            e.load()
            if before_pass is not None:
                before_pass()
            for _ in range(utterances):
                texts.append(e.transcribe(CLIP)[0])
        except Exception as x:                              # noqa: BLE001
            err = x
    os.environ.pop(OVERRIDE_ENV, None)
    return e, texts, err


def gpu_reasons(sel) -> list[str]:
    return [t.why for t in sel.tried if t.name == "ct2_cuda" and t.why]


def decode_verdict():
    return _accel.verdict(_accel.cache_key("cuda", "decode",
                                           weights.ct2_turbo_model_id()))


def row(name: str, limit: float, *, expect_reason: str, demoted: bool = False,
        pre=None, before_pass=None, **kw):
    fresh(**kw)
    if pre is not None:
        pre()
    t0 = time.monotonic()
    e, texts, err = session(before_pass=before_pass)
    took = time.monotonic() - t0
    sel = select.selections().get(roles.STT)
    reasons = gpu_reasons(sel) if sel else []
    one = (len(notices) == 1 and len(reasons) == 1) if demoted else \
          (notices == [] and len(reasons) == 1)
    ok = (err is None and e is not None and e._whisper is not None
          and e._whisper.id == "ct2" and texts and texts[-1] == "cpu heard you"
          and one and expect_reason in " ".join(reasons + notices)
          and took < limit + 1)
    check(f"{name} — on ct2, one reason, nothing raised, {took:.1f} s "
          f"(limit {limit:g} s + 1)", ok,
          {"err": repr(err), "on": getattr(getattr(e, "_whisper", None), "id", None),
           "texts": texts, "reasons": reasons, "notices": notices,
           "took": round(took, 2)})
    return e, sel


print(f"\n\033[1mthe {'shipped' if REAL_ROW else 'fixture'} STT row on "
      f"linux-x64: {[c.name for c in TABLE[roles.STT][LX.target]]}\033[0m")
if REAL_ROW:
    check("the shipped linux-x64 row is (ct2_cuda, ct2)",
          [c.name for c in REAL_TABLE[roles.STT].get(LX.target, ())]
          == ["ct2_cuda", "ct2"])

# ---------------------------------------------------------------------------
print("\n\033[1mthe GPU is never selected\033[0m")
row("no driver", PROBE_LIMIT, driver="no NVIDIA driver",
    expect_reason="no NVIDIA driver")
row("a driver without libcuda", PROBE_LIMIT,
    driver="no NVIDIA driver (kernel module 550.54.14 is loaded but "
           "libcuda.so.1 is missing)", expect_reason="libcuda.so.1 is missing")
row("libraries missing", PROBE_LIMIT, libs=False,
    expect_reason="CUDA libraries not fetched")


def _download_fails():
    with on_linux(), mock.patch.object(
            weights, "_download_with_resume",
            side_effect=RuntimeError("download failed: timed out")):
        _accel.run_probe("cuda", "driver", target=LX.target)
        errs = weights.prefetch_optional()
    assert errs and "timed out" in errs[0], errs


row("download failed (the background fetch errs; nothing raised)", PROBE_LIMIT,
    libs=False, pre=_download_fails, expect_reason="CUDA libraries not fetched")


def _disk_full():
    with on_linux(), mock.patch.object(weights.shutil, "disk_usage",
                                       lambda p: mock.Mock(free=10**8)):
        _accel.run_probe("cuda", "driver", target=LX.target)
        assert weights._optional_weights() == []
        assert weights.prefetch_optional() == []


row("disk full (no rows offered, one logged line)", PROBE_LIMIT, libs=False,
    pre=_disk_full, expect_reason="CUDA libraries not fetched")
row("library version mismatch", PROBE_LIMIT,
    decode="libcublas.so.12 would not load: version `libcublasLt.so.12' not "
           "found", expect_reason="libcublas.so.12 would not load")
row("probe hang", PROBE_LIMIT + 3, decode="hang",
    expect_reason=f"probe timed out after {PROBE_LIMIT:g} s")
row("probe crash", PROBE_LIMIT + 3, decode="crash",
    expect_reason="probe exited with code")
row("wrong text", PROBE_LIMIT,
    decode="decoded 'you you', expected 'checking the graphics card now'",
    expect_reason="decoded 'you you'")
row("out of memory (a game holds the card)", PROBE_LIMIT,
    decode="oom:CUDA failed with error out of memory",
    expect_reason="out of memory")
v = decode_verdict()
check("...cached with a retry-after, not for good (D17)",
      v is not None and not v.ok and v.retry_at > v.at, v)


def _corrupt():
    paths.local_json().parent.mkdir(parents=True, exist_ok=True)
    paths.local_json().write_text("{not json")


row("cache file corrupt (re-probed; this box has no driver)", PROBE_LIMIT,
    pre=_corrupt, driver="no NVIDIA driver", expect_reason="no NVIDIA driver")

# ---------------------------------------------------------------------------
print("\n\033[1mthe GPU is selected, then demoted\033[0m")
e, _ = row("warm-up timeout", WARM_LIMIT + 2, demoted=True,
           rig=Rig(delay_s=30), expect_reason=f"warm-up timed out after "
                                               f"{WARM_LIMIT:g} s")
check("...and the failure is written, so the next start says no",
      decode_verdict() is not None and not decode_verdict().ok)


def _slow():
    roles.ACCEL_WARM_DEADLINE_S = 8.0


row("warm-up slower than the 2.0 s ceiling", 8.0, demoted=True, pre=_slow,
    rig=Rig(delay_s=2.3), expect_reason="over the 2 s ceiling")


def _cpu_turbo():
    roles.ACCEL_WARM_DEADLINE_S = 8.0
    tier._persist(tier.TierState(tier="turbo", reason=tier.REASON_MEASURED,
                                 target=LX.target, accelerated=False,
                                 measured_s=0.3, measured_at=1.0,
                                 trigger=tier.TRIGGER_FIRST_BOOT, backend="ct2",
                                 measured_tier="turbo"))


row("warm-up slower than this machine's CPU turbo pass", 8.0, demoted=True,
    pre=_cpu_turbo, rig=Rig(delay_s=0.5),
    expect_reason="slower than this machine's CPU turbo pass")
row("the model will not open (OSError underneath)", WARM_LIMIT + 2,
    demoted=True, rig=Rig(open_error=OSError("libcuda.so.1: cannot open")),
    expect_reason="libcuda.so.1: cannot open")


def _break_mid():
    RIG.pass_error = RuntimeError("CUDA failed with error an illegal memory "
                                  "access was encountered")


row("error mid-session", WARM_LIMIT + 2, demoted=True, before_pass=_break_mid,
    expect_reason="illegal memory access")


def _suspend():
    RIG.pass_error = RuntimeError("CUDA failed with error context is destroyed")


e, _ = row("context lost after suspend and resume", WARM_LIMIT + 2,
           demoted=True, before_pass=_suspend,
           expect_reason="context is destroyed")
check("...the utterance was retried on the CPU, not lost",
      e is not None and e._whisper.id == "ct2")


def _hang_mid():
    RIG.delay_s = 30


row("hang mid-session", PASS_LIMIT + 3, demoted=True, before_pass=_hang_mid,
    expect_reason=f"pass timed out after {PASS_LIMIT:g} s")

# ---------------------------------------------------------------------------
print("\n\033[1mthe operator's override\033[0m")
fresh(driver="no NVIDIA driver", override="stt=ct2")
before = _accel.spawns
e, texts, err = session()
check("VORI_BACKENDS=stt=ct2: ct2, no probe spawned, nothing raised",
      err is None and e._whisper.id == "ct2" and _accel.spawns == before
      and texts == ["cpu heard you"], (repr(err), _accel.spawns - before))

fresh()
e, texts, err = session()
check("the healthy card, for contrast: ct2_cuda serves, no reason, no notice",
      err is None and e._whisper.id == "ct2_cuda" and texts == ["gpu heard you"]
      and notices == [], (repr(err), texts, notices))

# ---------------------------------------------------------------------------
print("\n\033[1mred-proof\033[0m")


def _rows_hold() -> bool:
    for rig, before in ((Rig(delay_s=30), None),
                        (Rig(), _break_mid)):
        fresh(rig=rig)
        e_, texts_, err_ = session(before_pass=before)
        if err_ is not None or e_ is None or e_._whisper.id != "ct2":
            return False
    return True


real_warm, real_demote = Ears._warm_accelerated, Ears._demote_stt


def _no_catch(self, selection):
    from vori.inference import budget
    return budget.warm(selection).cadence           # AcceleratorFailed escapes


held = _rows_hold()
Ears._warm_accelerated = _no_catch
try:
    broke_warm = not _rows_hold()
finally:
    Ears._warm_accelerated = real_warm
Ears._demote_stt = lambda self, reason, door="": (_ for _ in ()).throw(
    roles.AcceleratorFailed(reason))
try:
    broke_mid = not _rows_hold()
finally:
    Ears._demote_stt = real_demote
after = _rows_hold()
check("red-proof — without Ears' warm-up catch, or without its demotion, the "
      "rows fail; with them they hold", held and broke_warm and broke_mid
      and after, f"held={held} warm={broke_warm} mid={broke_mid} after={after}")

select.CANDIDATES = REAL_TABLE
select.reset()
_accel.PROVIDERS["cuda"] = _real_cuda
print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
