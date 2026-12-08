#!/usr/bin/env python3
"""The accelerator probe and its verdict cache — `backends/_accel.py` and
`backends/_accel_probe.py`. Windows GPU build tasks W06 and W07.

Hermetic: the child is replaced by a fake script through `_accel._PROBE_ARGV`,
and the child's own step logic is run in-process against a fake onnxruntime.
Nothing here needs Windows, a GPU or onnxruntime's DirectML build. What only
hardware can show (real adapter names, driver strings, compile times) is not
claimed here.

Every failure case is a verdict with a reason, and each one is red-proved
where a plausible bug would hide it.

Run:  python scripts/test_inference_accel.py
"""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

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


def fresh_home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="vori-test-accel-"))
    os.environ["VORI_HOME"] = str(home)
    return home


fresh_home()
import numpy as np  # noqa: E402

from vori.inference import roles  # noqa: E402
from vori.inference.backends import _accel, _accel_probe  # noqa: E402
from vori.storage import paths  # noqa: E402

WIN = "windows-x64"

# ---------------------------------------------------------------------------
# The fake child
# ---------------------------------------------------------------------------

FAKE = textwrap.dedent('''\
    import json, os, sys, time
    provider, step = sys.argv[1], sys.argv[2]
    mode = os.environ.get("FAKE_PROBE_MODE", "ok")
    if mode == "sleep":
        time.sleep(30)
    if mode == "crash":
        raise RuntimeError("DXGI_ERROR_DEVICE_REMOVED in the fake driver")
    if mode == "cpuonly":
        print(json.dumps({"ok": False,
                          "why": "providers after open: ['CPUExecutionProvider']"}))
        sys.exit(0)
    if mode == "garbage":
        print("not json at all")
        sys.exit(0)
    print(json.dumps({"ok": True, "why": "", "adapter": "NVIDIA T4",
                      "vendor_id": 4318, "device_id": 0, "driver": "31.0.15",
                      "args": sys.argv[3:]}))
    ''')
_fake_path = Path(tempfile.mkdtemp(prefix="vori-fake-probe-")) / "probe.py"
_fake_path.write_text(FAKE)
_accel._PROBE_ARGV = [sys.executable, str(_fake_path)]

_real_dml = _accel.PROVIDERS["dml"]
_drivers = {"value": "NVIDIA T4@31.0.15"}


def _fp():
    return {"runtime": "onnxruntime-windowsml==1.30", "os": "26100",
            "drivers": _drivers["value"]}


def use_provider(**kw):
    _accel.PROVIDERS["dml"] = dataclasses.replace(
        _real_dml, fingerprint=_fp, **kw)


use_provider(timeouts={"device": (1.5, 1.0), "decode": (1.5, 1.0)},
             decode_model=lambda: "model-sha-1")


def mode(m: str) -> None:
    os.environ["FAKE_PROBE_MODE"] = m


def spawned(fn):
    before = _accel.spawns
    out = fn()
    return out, _accel.spawns - before


# ---------------------------------------------------------------------------
print("\n\033[1m1. off the provider's target: nothing spawned, nothing read\033[0m")
fresh_home()
for tgt in ("darwin-arm64", "linux-x64", "linux-arm64"):
    v, n = spawned(lambda: _accel.run_probe("dml", "device", target=tgt))
    check(f"{tgt}: 'not Windows', no child", (v.ok, v.why, n)
          == (False, "not Windows", 0), (v, n))
check("...and local.json was never created",
      not paths.local_json().exists())
check("gpu() off Windows is GPU_NONE", _accel.gpu("darwin-arm64")
      == roles.GPU_NONE)
check("describe() where no provider applies is empty",
      _accel.describe("linux-arm64") == {} and _accel.describe("darwin-arm64")
      == {})
check("linux-x64 answers for the CUDA provider once its row names ct2_cuda "
      "(Linux plan L33), and is still GPU_NONE with no verdict",
      _accel.describe("linux-x64").get("provider") == "cuda"
      and _accel.gpu("linux-x64") == roles.GPU_NONE, _accel.describe("linux-x64"))
_real_read = _accel._read_all
_reads = []
_accel._read_all = lambda: _reads.append(1) or _real_read()
_accel.gpu("darwin-arm64"), _accel.gpu("linux-arm64"), _accel.describe("linux-arm64")
_accel._read_all = _real_read
check("gpu() and describe() on the Mac and linux-arm64 never read the "
      "verdict slot", _reads == [], _reads)

# ---------------------------------------------------------------------------
print("\n\033[1m2. the child fails in every way, and each is a cached verdict\033[0m")
fresh_home()
mode("sleep")
t0 = time.monotonic()
v, n = spawned(lambda: _accel.run_probe("dml", "device", target=WIN))
took = time.monotonic() - t0
check("a child that sleeps past the timeout reads as failed, 'timed out'",
      not v.ok and "timed out after 1.5 s" in v.why, v)
check(f"...and the call returned within timeout + 1 s ({took:.2f} s)",
      took < 2.5, took)
again, n2 = spawned(lambda: _accel.run_probe("dml", "device", target=WIN))
check("...cached: the same key does not probe again", (n, n2) == (1, 0)
      and not again.ok, (n, n2))
check("a refresh of a key seen before gets the short timeout",
      "timed out after 1 s" in _accel.run_probe(
          "dml", "device", target=WIN, refresh=True).why)

fresh_home()
mode("crash")
v = _accel.run_probe("dml", "device", target=WIN)
check("a child that dies with a traceback: failed, the last line as why",
      not v.ok and v.why.startswith("RuntimeError: DXGI_ERROR_DEVICE_REMOVED"),
      v.why)

fresh_home()
mode("cpuonly")
v = _accel.run_probe("dml", "device", target=WIN)
check("a child reporting CPU-only providers after open is cached as failed",
      not v.ok and "CPUExecutionProvider" in v.why
      and _accel.verdict(_accel.cache_key("dml", "device")) is not None
      and not _accel.verdict(_accel.cache_key("dml", "device")).ok, v)

fresh_home()
mode("garbage")
v = _accel.run_probe("dml", "device", target=WIN)
check("unparsable output is a failed verdict, never an exception",
      not v.ok and v.why == "probe printed no verdict", v.why)

# ---------------------------------------------------------------------------
print("\n\033[1m3. ok verdicts, the key, and the cache\033[0m")
fresh_home()
mode("ok")
v, n = spawned(lambda: _accel.run_probe("dml", "device", target=WIN))
check("an ok verdict carries the adapter the child chose",
      v.ok and (v.adapter, v.vendor_id, v.device_id, v.driver)
      == ("NVIDIA T4", 4318, 0, "31.0.15"), v)
_, n2 = spawned(lambda: _accel.run_probe("dml", "device", target=WIN))
check("a second call spawns nothing", (n, n2) == (1, 0), (n, n2))
_drivers["value"] = "NVIDIA T4@31.0.16"
_, n3 = spawned(lambda: _accel.run_probe("dml", "device", target=WIN))
check("a changed driver string in the key spawns again", n3 == 1, n3)
_drivers["value"] = "NVIDIA T4@31.0.15"
check("the key names the provider, stage, model and every fingerprint part",
      _accel.cache_key("dml", "decode", "abc").split("|")[:3]
      == ["dml", "dml-decode", "model=abc"]
      and "drivers=NVIDIA T4@31.0.15" in _accel.cache_key("dml", "device"))
_, n4 = spawned(lambda: _accel.run_probe("dml", "decode", "/models/x",
                                         model="sha-a", target=WIN))
_, n5 = spawned(lambda: _accel.run_probe("dml", "decode", "/models/x",
                                         model="sha-b", target=WIN))
check("new weights (a different model id) are a new key", (n4, n5) == (1, 1))
v = _accel.run_probe("dml", "decode", "/models/x", model="sha-c", target=WIN)
check("the model directory reaches the child as its first argument",
      v.extra.get("args") == ["/models/x"], v.extra)

real_verdict = _accel.verdict
red_proof(
    "the cache is consulted (a run_probe that ignores it spawns twice)",
    holds=lambda: spawned(lambda: _accel.run_probe(
        "dml", "device", target=WIN))[1] == 0,
    break_it=lambda: setattr(_accel, "verdict", lambda key: None),
    fix_it=lambda: setattr(_accel, "verdict", real_verdict),
)

# transient failures (Linux plan D17's retry-after) expire; others do not
fresh_home()
key = _accel.cache_key("dml", "device")
_accel.record(key, dataclasses.replace(
    _accel.Verdict.failed("dml-device", "dml", "out of memory"),
    retry_at=time.time() - 1))
check("a failed verdict whose retry_at has passed reads as no verdict",
      _accel.verdict(key) is None)
_accel.record(key, _accel.Verdict.failed("dml-device", "dml", "bad driver"))
check("a fresh failed verdict with no retry_at is believed",
      _accel.verdict(key) is not None and _accel.verdict(key).why == "bad driver")

# ---------------------------------------------------------------------------
print("\n\033[1m4. a corrupt or unwritable local.json\033[0m")
fresh_home()
paths.local_json().parent.mkdir(parents=True, exist_ok=True)
paths.local_json().write_text(json.dumps({"accel_verdicts": "garbage",
                                          "model_tier": {"tier": "small"}}))
check("a corrupt accel_verdicts slot reads as no verdict and does not raise",
      _accel.verdict(_accel.cache_key("dml", "device")) is None)
mode("ok")
v = _accel.run_probe("dml", "device", target=WIN)
d = json.loads(paths.local_json().read_text())
check("...the next verdict replaces the slot and keeps the other slots",
      v.ok and isinstance(d["accel_verdicts"], dict)
      and d["model_tier"] == {"tier": "small"}, d)
paths.local_json().write_text("{not json")
check("a whole local.json that is not json: no verdict, no raise",
      _accel.verdict(_accel.cache_key("dml", "device")) is None)
fresh_home()
paths.local_json().mkdir(parents=True)          # a directory: unwritable
v, n = spawned(lambda: _accel.run_probe("dml", "device", target=WIN))
check("local.json unwritable: the verdict still comes back (one probe per "
      "boot at worst)", v.ok and n == 1, (v, n))
check("...record() says it could not write", _accel.record("k", v) is False)

# ---------------------------------------------------------------------------
print("\n\033[1m5. gpu(): only an ok decode verdict says yes\033[0m")
fresh_home()
_accel.record(_accel.cache_key("dml", "device"),
              _accel.Verdict(ok=True, stage="dml-device", provider="dml",
                             adapter="NVIDIA T4"))
check("an ok stage-1 verdict alone: GPU_NONE", _accel.gpu(WIN) == roles.GPU_NONE)
_accel.record(_accel.cache_key("dml", "decode", "model-sha-1"),
              _accel.Verdict(ok=False, stage="dml-decode", provider="dml",
                             why="decoded 'x', expected 'y'"))
check("a failed stage-2 verdict: GPU_NONE", _accel.gpu(WIN) == roles.GPU_NONE)
desc = _accel.describe(WIN)
check("describe() carries the stage-2 reason", desc.get("why")
      == "decoded 'x', expected 'y'" and desc.get("ok") is False, desc)
_accel.record(_accel.cache_key("dml", "decode", "model-sha-1"),
              _accel.Verdict(ok=True, stage="dml-decode", provider="dml",
                             adapter="NVIDIA T4"))
_, n = spawned(lambda: _accel.gpu(WIN))
check("an ok stage-2 verdict for the current model: GPU_DML, nothing spawned",
      _accel.gpu(WIN) == roles.GPU_DML and n == 0)
check("describe() names the adapter", _accel.describe(WIN).get("adapter")
      == "NVIDIA T4")
use_provider(timeouts={"device": (1.5, 1.0), "decode": (1.5, 1.0)},
             decode_model=lambda: "model-sha-2")
check("new weights pinned: the old ok verdict no longer counts",
      _accel.gpu(WIN) == roles.GPU_NONE)
use_provider(timeouts={"device": (1.5, 1.0), "decode": (1.5, 1.0)},
             decode_model=lambda: None)
check("no pinned weights at all: GPU_NONE", _accel.gpu(WIN) == roles.GPU_NONE)
use_provider(timeouts={"device": (1.5, 1.0), "decode": (1.5, 1.0)},
             decode_model=lambda: "model-sha-1")

# ---------------------------------------------------------------------------
print("\n\033[1m6. two providers share the machinery without colliding "
      "(Linux plan L27)\033[0m")
fresh_home()
_accel.PROVIDERS["fakecuda"] = _accel.Provider(
    name="fakecuda", targets=(WIN,), gpu=roles.GPU_CUDA, not_here="not here",
    device_stage="driver", decode_stage="decode", fingerprint=_fp,
    decode_model=lambda: "model-sha-1", timeouts={"driver": (5.0, 5.0)})
try:
    mode("ok")
    a = _accel.run_probe("dml", "device", target=WIN)
    b = _accel.run_probe("fakecuda", "driver", target=WIN)
    slot = json.loads(paths.local_json().read_text())["accel_verdicts"]
    check("both providers' verdicts are stored, under different keys",
          a.ok and b.ok and len(slot) == 2
          and {v["stage"] for v in slot.values()} == {"dml-device",
                                                       "fakecuda-driver"},
          list(slot))
    check("a provider's own stage timeouts are data",
          _accel.PROVIDERS["fakecuda"].limits("driver") == (5.0, 5.0)
          and _accel.PROVIDERS["fakecuda"].limits("decode")
          == (roles.ACCEL_PROBE_FIRST_TIMEOUT_S, roles.ACCEL_PROBE_TIMEOUT_S))
    b2 = _accel.run_probe("fakecuda", "driver", target=WIN)
    a2 = _accel.run_probe("dml", "device", target=WIN)
    check("...and reading one back does not read the other's",
          (a2.stage, b2.stage) == ("dml-device", "fakecuda-driver"))
    _accel.record(_accel.cache_key("fakecuda", "driver"),
                  _accel.Verdict.failed("fakecuda-driver", "fakecuda", "no driver"))
    check("...a failed verdict for one leaves the other's ok verdict alone",
          _accel.verdict(_accel.cache_key("dml", "device")).ok
          and not _accel.verdict(_accel.cache_key("fakecuda", "driver")).ok)
finally:
    del _accel.PROVIDERS["fakecuda"]

# A provider registered dark: it applies only where a row or the override
# names its backend (L27), so registering it changes nothing until then.
from vori import capability  # noqa: E402
from vori.inference import select  # noqa: E402

DARK_T = "fixture-gpu"
fresh_home()
_accel.PROVIDERS["darkgpu"] = _accel.Provider(
    name="darkgpu", targets=(DARK_T,), gpu=roles.GPU_CUDA, not_here="not here",
    device_stage="driver", decode_stage="decode", fingerprint=_fp,
    decode_model=lambda: "m1", backends=("dark_stt",), named_only=True)
_accel.record(_accel.cache_key("darkgpu", "decode", "m1"),
              _accel.Verdict(ok=True, stage="darkgpu-decode", provider="darkgpu",
                             adapter="Fake"))
_real_cands = select.CANDIDATES
try:
    _reads = []
    _accel._read_all = lambda: _reads.append(1) or _real_read()
    dark = (_accel.gpu(DARK_T), _accel.describe(DARK_T),
            _accel.first_probe_pending(DARK_T, ("dark_stt",)))
    _accel._read_all = _real_read
    check("a dark provider with no row naming it: GPU_NONE, nothing described, "
          "no probe pending, the verdict slot never read",
          dark == (roles.GPU_NONE, {}, []) and _reads == [], (dark, _reads))
    os.environ[capability.OVERRIDE_ENV] = "stt=dark_stt"
    check("...VORI_BACKENDS naming its backend makes it apply",
          _accel.gpu(DARK_T) == roles.GPU_CUDA)
    os.environ.pop(capability.OVERRIDE_ENV)
    select.CANDIDATES = {**_real_cands, roles.STT: {
        **_real_cands[roles.STT],
        DARK_T: (select.Candidate("dark_stt", "dark_stt"),
                 select.Candidate("ct2", "stt_ct2"))}}
    check("...and so does a candidate row naming it (the activation commit)",
          _accel.gpu(DARK_T) == roles.GPU_CUDA
          and _accel.describe(DARK_T).get("adapter") == "Fake")
finally:
    select.CANDIDATES = _real_cands
    _accel._read_all = _real_read
    os.environ.pop(capability.OVERRIDE_ENV, None)
    del _accel.PROVIDERS["darkgpu"]
import ast as _ast  # noqa: E402
import inspect as _inspect  # noqa: E402


def _code_words(obj) -> str:
    """`obj`'s source with its docstrings removed, lower-cased."""
    tree = _ast.parse(textwrap.dedent(_inspect.getsource(obj)))
    for node in _ast.walk(tree):
        body = getattr(node, "body", None)
        if (isinstance(body, list) and body and isinstance(body[0], _ast.Expr)
                and isinstance(getattr(body[0], "value", None), _ast.Constant)):
            body.pop(0)
    return _ast.unparse(tree).lower()


check("select.demote and roles.AcceleratorFailed name no provider in code",
      not any(w in _code_words(f) for f in (select.demote, roles.AcceleratorFailed)
              for w in ("dml", "directml", "cuda")))
ok_unknown = False
try:
    _accel.run_probe("vulkan", "device", target=WIN)
except LookupError:
    ok_unknown = True
check("an unknown provider refuses rather than answering 'no GPU'", ok_unknown)

# ---------------------------------------------------------------------------
print("\n\033[1m7. the parent never imports a runtime\033[0m")
code = textwrap.dedent(f'''
    import os, sys
    os.environ["FAKE_PROBE_MODE"] = "ok"
    sys.path.insert(0, {str(ROOT)!r})
    from vori.inference.backends import _accel
    _accel._PROBE_ARGV = [sys.executable, {str(_fake_path)!r}]
    v = _accel.run_probe("dml", "device", target="windows-x64")
    _accel.gpu("windows-x64"); _accel.describe("windows-x64")
    import vori.inference.select as s; s.probe()
    bad = sorted(m for m in sys.modules
                 if m.split(".")[0] in ("onnxruntime", "numpy", "torch",
                                         "ctranslate2"))
    print(v.ok, ",".join(bad))
    ''')
env = dict(os.environ, VORI_HOME=tempfile.mkdtemp(prefix="vori-test-accel-"))
r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                   env=env, timeout=120)
check("run_probe, gpu, describe and select.probe import no runtime",
      r.returncode == 0 and r.stdout.strip() == "True", (r.stdout + r.stderr)[-600:])
r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_seam_imports.py")],
                   capture_output=True, text=True, timeout=300)
mine = [ln for ln in (r.stdout + r.stderr).splitlines() if "_accel" in ln]
check("check_seam_imports.py has no row for the new modules", not mine,
      "\n".join(mine))

# ---------------------------------------------------------------------------
print("\n\033[1m8. the child's adapter choice, as pure functions\033[0m")
nv = {"index": 1, "name": "NVIDIA GeForce RTX 3050", "vendor_id": 0x10DE,
      "video_memory": 4 << 30}
intel = {"index": 0, "name": "Intel(R) Iris(R) Xe Graphics", "vendor_id": 0x8086,
         "video_memory": 128 << 20}
basic = {"index": 2, "name": "Microsoft Basic Render Driver",
         "vendor_id": 0x1414, "video_memory": 0}
warp = {"index": 3, "name": "WARP", "vendor_id": 0}
ranked, why = _accel_probe.rank_adapters([intel, basic, nv])
check("discrete NVIDIA before the Intel iGPU, the software adapter dropped",
      [a["index"] for a in ranked] == [1, 0] and why == "", ranked)
ranked, why = _accel_probe.rank_adapters([basic, warp])
check("software adapters only: none, and the reason names them",
      ranked == [] and why == "Microsoft Basic Render Driver, WARP only", why)
check("an empty list: 'no DirectX 12 hardware adapter'",
      _accel_probe.rank_adapters([]) == ([], "no DirectX 12 hardware adapter"))
check("an adapter's own discrete flag wins over the vendor guess",
      [a["index"] for a in _accel_probe.rank_adapters(
          [dict(intel, discrete=True, video_memory=1),
           dict(nv, discrete=False)])[0]] == [0, 1])

# The 64×64 MatMul graph is real ONNX: open it on the CPU where onnxruntime is.
try:
    import onnxruntime as _ort_real
except ImportError:
    _ort_real = None
if _ort_real is not None:
    s = _ort_real.InferenceSession(_accel_probe.matmul_model(64),
                                   providers=["CPUExecutionProvider"])
    a_ = np.arange(64 * 64, dtype=np.float32).reshape(64, 64) / 4096
    check("the hand-encoded MatMul model opens and multiplies on real "
          "onnxruntime (CPU)", np.allclose(s.run(None, {"A": a_, "B": a_})[0],
                                           a_ @ a_, rtol=1e-4))
else:
    print("  SKIP  the MatMul model on real onnxruntime — not installed")

# ---------------------------------------------------------------------------
print("\n\033[1m9. the child's dml-device step against a fake onnxruntime\033[0m")
from vori.inference.backends import _ort  # noqa: E402


def fake_ort(providers=("DmlExecutionProvider", "CPUExecutionProvider"),
             devices=None, after_open=None, wrong=False):
    m = types.ModuleType("onnxruntime")
    m.__version__ = "1.30.0-fake"
    opened = []

    class SessionOptions:
        def __init__(self):
            self.enable_mem_pattern, self.entries = True, {}
            self.execution_mode = None

        def add_session_config_entry(self, k, v):
            self.entries[k] = v

    class Session:
        def __init__(self, model, opts, providers=None):
            opened.append((opts, providers))
            self._p = list(after_open) if after_open is not None else [
                p[0] for p in providers]

        def get_providers(self):
            return self._p

        def run(self, names, feeds):
            out = feeds["A"] @ feeds["B"]
            return [out + 5 if wrong else out]

    m.SessionOptions, m.InferenceSession = SessionOptions, Session
    m.ExecutionMode = types.SimpleNamespace(ORT_SEQUENTIAL="seq")
    m.get_available_providers = lambda: list(providers)
    if devices is not None:
        def ep_devices():
            out = []
            for d in devices:
                hw = types.SimpleNamespace(
                    vendor_id=d["vendor_id"], device_id=d.get("pci", 0),
                    vendor=d["name"], metadata={
                        "Description": d["name"],
                        "DxgiAdapterNumber": str(d["index"]),
                        "DxgiVideoMemory": f"{d.get('video_memory', 0)} MB",
                        "DriverVersion": "31.0.15"})
                out.append(types.SimpleNamespace(
                    ep_name="DmlExecutionProvider", device=hw, ep_metadata={}))
            return out
        m.get_ep_devices = ep_devices
    m.opened = opened
    return m


def child(ort_mod) -> dict:
    real = _ort.runtime
    _ort.runtime = lambda: ort_mod
    try:
        return _accel_probe.run(["dml", "device"])
    finally:
        _ort.runtime = real


out = child(fake_ort(providers=("CPUExecutionProvider",)))
check("no DirectML provider in the wheel: failed, says so",
      (out["ok"], out["why"], out["stage"])
      == (False, "DmlExecutionProvider not available", "dml-device"), out)
out = child(fake_ort(devices=[dict(basic)]))
check("only the Basic Render Driver: failed, names it",
      not out["ok"] and out["why"] == "Microsoft Basic Render Driver only", out)
f = fake_ort(devices=[dict(intel, video_memory=128), dict(nv, video_memory=4096)])
out = child(f)
opts, provs = f.opened[0]
check("two adapters: the NVIDIA one is tried first and wins",
      out["ok"] and out["adapter"] == "NVIDIA GeForce RTX 3050"
      and out["device_id"] == 1 and provs == [("DmlExecutionProvider",
                                               {"device_id": 1})], (out, provs))
check("...opened with no memory pattern and no silent CPU fallback",
      opts.enable_mem_pattern is False
      and opts.entries.get("session.disable_cpu_ep_fallback") == "1")
out = child(fake_ort(devices=[dict(nv)], after_open=["CPUExecutionProvider"]))
check("a session that silently landed on the CPU fails the adapter",
      not out["ok"] and "providers after open" in out["why"], out)
real_child_check = _accel_probe.dml_device


def _cpu_landing_fails() -> bool:
    o = child(fake_ort(devices=[dict(nv)], after_open=["CPUExecutionProvider"]))
    return not o["ok"]


def _no_providers_check(argv):
    ort_mod = _ort.runtime()
    s = ort_mod.InferenceSession(b"", None, providers=[("DmlExecutionProvider", {})])
    return {"ok": True, "why": "", "adapter": "x", "device_id": 0,
            "providers": s.get_providers()}


red_proof(
    "the after-open provider check is what catches a CPU landing",
    holds=_cpu_landing_fails,
    break_it=lambda: _accel_probe.STEPS["dml"].__setitem__("device",
                                                          _no_providers_check),
    fix_it=lambda: _accel_probe.STEPS["dml"].__setitem__("device",
                                                        real_child_check),
)
out = child(fake_ort(devices=[dict(nv)], wrong=True))
check("a MatMul with the wrong answer fails the adapter",
      not out["ok"] and "wrong answer" in out["why"], out)
out = child(fake_ort())
check("no get_ep_devices() in this runtime: adapter 0 is tried",
      out["ok"] and out["device_id"] == 0, out)
check("an unknown step answers, never raises",
      _accel_probe.run(["dml", "teleport"])["why"] == "no probe step dml-teleport")

# ---------------------------------------------------------------------------
print("\n\033[1m10. the probe speech fixture (W08)\033[0m")
import wave  # noqa: E402

from vori.inference import budget  # noqa: E402

pf = Path(budget.PROBE_SPEECH_PATH)
with wave.open(str(pf), "rb") as w:
    fmt = (w.getframerate(), w.getsampwidth(), w.getnchannels())
    secs = w.getnframes() / w.getframerate()
check("probe-speech.wav is 16 kHz, 16-bit, mono", fmt == (16_000, 2, 1), fmt)
check(f"...between 1.5 and 3.0 s ({secs:.2f} s) and under 80 KB "
      f"({pf.stat().st_size} bytes)", 1.5 <= secs <= 3.0
      and pf.stat().st_size < 80_000)
audio, sr = budget.load_fixture_audio(budget.PROBE_SPEECH_PATH)
check("load_fixture_audio reads it", sr == 16_000 and len(audio) == int(secs * sr)
      and float(np.max(np.abs(audio))) > 0.1)
check("it sits beside the warm-up fixture, so it ships the same way",
      pf.parent == Path(budget.FIXTURE_PATH).parent)
check("the pinned words", budget.PROBE_SPEECH_WORDS
      == ("checking", "the", "graphics", "card", "now"))
check("the answer check: exact text is 0 edits, case and punctuation ignored",
      budget.probe_speech_edits("Checking the graphics card, now!") == 0)
check("...one word off is 1 edit (accepted)",
      budget.probe_speech_edits("Checking a graphics card now.") == 1)
check("...a dropped word is 1 edit",
      budget.probe_speech_edits("Checking the graphics card.") == 1)
check("...a broken decoder is many",
      budget.probe_speech_edits("you you you you") >= 4
      and budget.probe_speech_edits("") == 5)

onnx_dir = os.environ.get("VORI_TEST_WHISPER_TURBO_ONNX")
if not onnx_dir:
    print("  \033[33mSKIP\033[0m  the in-tree loop on the CPU EP transcribes it "
          "to the pinned words — VORI_TEST_WHISPER_TURBO_ONNX not set")
else:
    from vori.inference.backends import stt_whisper_onnx as _W

    class _Turbo(_W.OnnxWhisperSTT):
        encoder_file = "encoder_model_fp16.onnx"
        decoder_file = "decoder_model_merged_fp16.onnx"

    t = _Turbo(model_dir=Path(onnx_dir))
    heard = t.transcribe(audio, None)
    check(f"the in-tree loop on the CPU EP hears {heard!r}, within one edit",
          budget.probe_speech_edits(heard) <= 1)

# ---------------------------------------------------------------------------
print("\n\033[1m11. stage 2: the decode probe (W07)\033[0m")
import onnx_whisper_testkit as kit  # noqa: E402
from vori.inference.backends import _onnx_whisper as OW  # noqa: E402

TURBO_FILES = (OW.TURBO_FP16_ENCODER, OW.TURBO_FP16_DECODER)


def decode_child(layout, device="1"):
    d = kit.model_dir(layout, files=TURBO_FILES)
    with kit.install(layout):
        return _accel_probe.run(["dml", "decode", str(d), device])


good = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                  words=("Checking", "the", "graphics", "card", "now."))
out = decode_child(good)
check("the pinned words on both DML sessions: ok", out["ok"] and out["stage"]
      == "dml-decode", out)
check("...it reports encoder, step, first and second pass times",
      all(isinstance(out.get(k), (int, float)) for k in
          ("encoder_ms", "step_ms", "first_pass_ms", "second_pass_ms")), out)
check("...and what it heard", out.get("words") == "Checking the graphics card now.",
      out.get("words"))
enc, dec = good.sessions[0], good.sessions[1]
check("both sessions were asked for DirectML on the adapter stage 1 chose",
      enc.asked == dec.asked == [("DmlExecutionProvider", {"device_id": 1})],
      (enc.asked, dec.asked))
check("...with no memory pattern and no silent CPU fallback",
      enc.opts.enable_mem_pattern is False
      and enc.opts.entries.get("session.disable_cpu_ep_fallback") == "1")
check("...the fp16 128-bin features reached the encoder (the fake asserts it)",
      out.get("n_mels") == 128 and out.get("dtype") == "float16", out)

one_off = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                     words=("Checking", "a", "graphics", "card", "now."))
check("one word off is still ok (D2)", decode_child(one_off)["ok"])
wrong = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                   words=("you", "you", "you"))
out = decode_child(wrong)
check("wrong words: failed, and the sentence says what it heard",
      not out["ok"] and out["why"] == "decoded 'you you you', expected "
      "'checking the graphics card now'", out["why"])
check("...no second pass is timed for a wrong answer",
      "second_pass_ms" not in out)
cpu_dec = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                     words=good.words,
                     decoder_providers_after_open=("CPUExecutionProvider",))
out = decode_child(cpu_dec)
check("CPU-only providers on the decoder alone: failed, names the session",
      not out["ok"] and "providers after open" in out["why"]
      and "(decoder)" in out["why"], out["why"])
broken = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                    open_error=OSError("DirectML device lost"))
out = decode_child(broken)
check("a session that will not open: failed with the error, never raised",
      not out["ok"] and "DirectML device lost" in out["why"], out)
check("no model directory: failed, says so",
      _accel_probe.run(["dml", "decode"])["why"]
      == "dml-decode needs a model directory")

real_edits = budget.probe_speech_edits
red_proof(
    "the answer check is what fails wrong words",
    holds=lambda: not decode_child(kit.Layout(
        n_mels=128, dtype="float16", multilingual=True,
        words=("you", "you", "you")))["ok"],
    break_it=lambda: setattr(budget, "probe_speech_edits", lambda t, *a: 0),
    fix_it=lambda: setattr(budget, "probe_speech_edits", real_edits),
)

# The parent: stage 2 under its own key, and gpu() flips only on its ok.
fresh_home()
use_provider(timeouts={"device": (5.0, 5.0), "decode": (5.0, 5.0)},
             decode_model=lambda: "model-sha-1")
mode("cpuonly")
v2 = _accel.run_probe("dml", "decode", "/m", model="model-sha-1", target=WIN,
                      args=["0"])
check("a failed stage-2 verdict is cached under the decode key; gpu() stays "
      "none", not v2.ok and _accel.verdict(_accel.cache_key(
          "dml", "decode", "model-sha-1")) is not None
      and _accel.gpu(WIN) == roles.GPU_NONE)
fresh_home()
mode("ok")
_accel.run_probe("dml", "device", target=WIN)
check("stage 1 ok alone does not flip gpu()", _accel.gpu(WIN) == roles.GPU_NONE)
v2 = _accel.run_probe("dml", "decode", "/m", model="model-sha-1", target=WIN,
                      args=["0"])
check("stage 2 ok: gpu() is GPU_DML", v2.ok and _accel.gpu(WIN) == roles.GPU_DML)
check("...and the device index reached the child after the model dir",
      v2.extra.get("args") == ["/m", "0"], v2.extra)

_accel.PROVIDERS["dml"] = _real_dml
print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
