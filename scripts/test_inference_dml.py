#!/usr/bin/env python3
"""`backends/stt_whisper_dml.py` — Whisper turbo on DirectML. Windows GPU
build tasks W09 (and W10's IOBinding, section 4).

Hermetic. The probe child is a fake script (`_accel._PROBE_ARGV`), the ONNX
sessions are `onnx_whisper_testkit`'s fakes, and "Windows" is a `Hardware`
record. What this cannot show: that the backend transcribes on a real
DirectX 12 GPU at all (W22-W24).

Run:  python scripts/test_inference_dml.py
"""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import sys
import tempfile
import textwrap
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
    home = Path(tempfile.mkdtemp(prefix="vori-test-dml-"))
    os.environ["VORI_HOME"] = str(home)
    return home


fresh_home()
import numpy as np  # noqa: E402

import onnx_whisper_testkit as kit  # noqa: E402
from vori.inference import report, roles  # noqa: E402
from vori.inference.backends import _accel, _runtime_info  # noqa: E402
from vori.inference.backends import stt_whisper_dml as D  # noqa: E402

WIN = roles.Hardware(os="windows", arch="x64", cpu_cores=8, gpu=roles.GPU_NONE)
ARM = roles.Hardware(os="windows", arch="arm64", cpu_cores=12, gpu=roles.GPU_NONE)
OFF = {
    "darwin-arm64": roles.Hardware(os="darwin", arch="arm64", cpu_cores=10,
                                   gpu=roles.GPU_APPLE),
    "linux-x64": roles.Hardware(os="linux", arch="x64", cpu_cores=8,
                                gpu=roles.GPU_NONE),
    "linux-arm64": roles.Hardware(os="linux", arch="arm64", cpu_cores=4,
                                  gpu=roles.GPU_NONE),
}

FAKE = textwrap.dedent('''\
    import json, os, sys
    provider, step = sys.argv[1], sys.argv[2]
    want = os.environ.get("FAKE_" + step.upper(), "ok")
    if want == "ok":
        print(json.dumps({"ok": True, "why": "", "adapter": "Fake GPU",
                          "vendor_id": 4318, "device_id": 2, "driver": "1"}))
    else:
        print(json.dumps({"ok": False, "why": want}))
    ''')
_fake = Path(tempfile.mkdtemp(prefix="vori-fake-probe-")) / "probe.py"
_fake.write_text(FAKE)
_accel._PROBE_ARGV = [os.environ.get("PYTHON", sys.executable), str(_fake)]
_real = _accel.PROVIDERS["dml"]
_model_id = {"value": "turbo-sha-1"}
_accel.PROVIDERS["dml"] = dataclasses.replace(
    _real, fingerprint=lambda: {"drivers": "fake", "os": "1", "runtime": "x"},
    decode_model=lambda: _model_id["value"],
    timeouts={"device": (10.0, 10.0), "decode": (10.0, 10.0)})


def probes(device="ok", decode="ok"):
    os.environ["FAKE_DEVICE"], os.environ["FAKE_DECODE"] = device, decode


def spawned(fn):
    before = _accel.spawns
    out = fn()
    return out, _accel.spawns - before


def place_weights() -> Path:
    d = D.model_dir()
    lay = kit.Layout(n_mels=128, dtype="float16", multilingual=True)
    kit.model_dir(lay, files=(D.FILES[0], D.FILES[1]), root=d)
    return d


# ---------------------------------------------------------------------------
print("\n\033[1m1. the module contract\033[0m")
check("filed under its own id, claims stt", (D.id, D.role) == ("whisper_dml",
                                                               roles.STT))
check("satisfies roles.Implementation", isinstance(D, roles.Implementation))
b, n = spawned(D.build)
check("build() touches no runtime and spawns nothing",
      b._m is None and n == 0)
check("the built object: id, device gpu, runtime, turbo, one-rung ladder",
      (b.id, b.device, b.runtime, b.tier, b.ladder)
      == ("whisper_dml", "gpu", "onnxruntime-dml", "turbo", (("turbo", 1.0),)))
check("it is an accelerated backend by the shared rule", roles.is_accelerated(b))
check("the shared decode contract, no repetition fallback",
      b.contract == roles.DecodeContract(fallback_temperature=None))
check("no barge_variant (D9) and no retier (D5)",
      not hasattr(b, "barge_variant") and not hasattr(b, "retier"))
check("five files, the fp16 turbo export", D.FILES == (
    "encoder_model_fp16.onnx", "decoder_model_merged_fp16.onnx",
    "tokenizer.json", "generation_config.json", "config.json"))

# ---------------------------------------------------------------------------
print("\n\033[1m2. available(): four answers, in order\033[0m")
for name, hw in OFF.items():
    av, n = spawned(lambda: D.available(hw))
    check(f"{name}: 'not Windows', nothing spawned", (av.ok, av.reason, n)
          == (False, "not Windows", 0), (av, n))

fresh_home()
probes(device="Microsoft Basic Render Driver only")
av, n = spawned(lambda: D.available(WIN))
check("no verdict yet: stage 1 runs once, and its failure is the reason",
      not av.ok and av.reason == "no DirectX 12 GPU passed the probe: "
      "Microsoft Basic Render Driver only" and n == 1, (av, n))
av, n = spawned(lambda: D.available(WIN))
check("...the cached failure answers the next boot without a probe",
      not av.ok and n == 0, (av, n))

fresh_home()
probes()
av, n = spawned(lambda: D.available(WIN))
check("stage 1 ok, files missing: weights not fetched, stage 2 not run",
      (av.ok, av.reason, n) == (False, roles.WEIGHTS_NOT_FETCHED, 1), (av, n))
place_weights()
probes(decode="decoded 'you you', expected 'checking the graphics card now'")
av, n = spawned(lambda: D.available(WIN))
check("files present, stage 2 fails: no, with the probe's sentence",
      not av.ok and av.reason.endswith("decoded 'you you', expected "
                                       "'checking the graphics card now'")
      and n == 1, (av, n))

fresh_home()
place_weights()
probes()
av, n = spawned(lambda: D.available(ARM))
check("stage 1 ok, files present, stage 2 ok: yes (arm64 too)",
      av.ok and n == 2, (av, n))
av, n = spawned(lambda: D.available(ARM))
check("...and a second boot asks no child", av.ok and n == 0, (av, n))
_model_id["value"] = None
av = D.available(ARM)
check("weights not pinned in this build: no, says so",
      not av.ok and "not pinned" in av.reason, av)
_model_id["value"] = "turbo-sha-1"

real_avail_probe = _accel.run_probe
red_proof(
    "selection waits for stage 2 (an available() that trusts stage 1 alone "
    "says yes to wrong words)",
    holds=lambda: (fresh_home(), place_weights(), probes(decode="wrong words"),
                   not D.available(WIN).ok)[-1],
    break_it=lambda: setattr(
        _accel, "run_probe",
        lambda p, step, *a, **k: real_avail_probe(p, "device", **{
            kk: v for kk, v in k.items() if kk == "target"})),
    fix_it=lambda: setattr(_accel, "run_probe", real_avail_probe),
)

# ---------------------------------------------------------------------------
print("\n\033[1m3. load and transcribe: every failure is AcceleratorFailed\033[0m")


def stt_on(layout, home_ok=True):
    fresh_home()
    d = place_weights()
    probes()
    D.available(WIN)                      # leaves ok verdicts in the cache
    lay_dir = kit.model_dir(layout, files=(D.FILES[0], D.FILES[1]), root=d)
    return D.WhisperDmlSTT(model_dir_=lay_dir, target="windows-x64")


def decode_verdict():
    return _accel.verdict(_accel.cache_key("dml", "decode", "turbo-sha-1"))


good = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                  words=("checking", "the", "card"))
s = stt_on(good)
check("the adapter comes from the stage-1 verdict, by index",
      (s.device_id, s.adapter) == (2, "Fake GPU"), (s.device_id, s.adapter))
with kit.install(good):
    text = s.transcribe(np.zeros(16_000, dtype=np.float32), None)
check("a healthy fake transcribes", text == "checking the card", text)
enc = good.sessions[0]
check("both sessions asked for DirectML on that adapter and nothing else",
      all(x.asked == [("DmlExecutionProvider", {"device_id": 2})]
          for x in good.sessions[:2]), [x.asked for x in good.sessions[:2]])
check("...no memory pattern, no CPU fallback, sequential",
      enc.opts.enable_mem_pattern is False
      and enc.opts.entries.get("session.disable_cpu_ep_fallback") == "1"
      and enc.opts.execution_mode == "seq")

cpu_only = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                      providers_after_open=("CPUExecutionProvider",))
s = stt_on(cpu_only)
err = None
with kit.install(cpu_only):
    try:
        s._load()
    except Exception as e:                                  # noqa: BLE001
        err = e
check("CPU-only providers after open: _load raises AcceleratorFailed",
      isinstance(err, roles.AcceleratorFailed)
      and "providers after open" in err.verdict_reason, repr(err))
check("...and writes a failed stage-2 verdict, so the next boot says no",
      decode_verdict() is not None and not decode_verdict().ok
      and not D.available(WIN).ok, decode_verdict())

for exc in (OSError("[WinError 126] DirectML.dll not found"),
            ImportError("DLL load failed while importing onnxruntime_pybind11"),
            RuntimeError("D3D12 device removed")):
    lay = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                     open_error=exc)
    s = stt_on(lay)
    err = None
    with kit.install(lay):
        try:
            s.transcribe(np.zeros(16_000, dtype=np.float32), None)
        except Exception as e:                              # noqa: BLE001
            err = e
    check(f"{type(exc).__name__} at open becomes AcceleratorFailed (F4) "
          "with a failed verdict",
          isinstance(err, roles.AcceleratorFailed)
          and not isinstance(err, (OSError, ImportError))
          and decode_verdict() is not None and not decode_verdict().ok,
          repr(err))

mid = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                 run_error=RuntimeError("DXGI_ERROR_DEVICE_REMOVED"))
s = stt_on(mid)
err = None
with kit.install(mid):
    try:
        s.transcribe(np.zeros(16_000, dtype=np.float32), None)
    except Exception as e:                                  # noqa: BLE001
        err = e
check("an error mid-pass is AcceleratorFailed, naming the error",
      isinstance(err, roles.AcceleratorFailed)
      and "DXGI_ERROR_DEVICE_REMOVED" in err.verdict_reason, repr(err))

def _raises_accel(exc) -> bool:
    lay = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                     open_error=exc)
    s_ = stt_on(lay)
    with kit.install(lay):
        try:
            s_._load()
        except roles.AcceleratorFailed:
            return True
        except Exception:                                   # noqa: BLE001
            return False
    return False


real_fail = D.WhisperDmlSTT._fail
red_proof(
    "the wrapper is what turns OSError into AcceleratorFailed",
    holds=lambda: _raises_accel(OSError("x")),
    break_it=lambda: setattr(D.WhisperDmlSTT, "_fail", lambda self, e: e),
    fix_it=lambda: setattr(D.WhisperDmlSTT, "_fail", real_fail),
)


# ---------------------------------------------------------------------------
print("\n\033[1m4. the decode call and the report\033[0m")
src = ast.parse((ROOT / "vori/inference/backends/stt_whisper_dml.py").read_text())
own = [n for n in ast.walk(src) if isinstance(n, ast.Call)
       and isinstance(n.func, ast.Attribute) and n.func.attr == "_decode"]
check("whisper_dml has no decode call of its own: it runs the shared loop",
      own == [])
shared = ast.parse((ROOT / "vori/inference/backends/_onnx_whisper.py").read_text())
calls = [n for n in ast.walk(shared) if isinstance(n, ast.Call)
         and isinstance(n.func, ast.Attribute) and n.func.attr == "_decode"
         and any(k.arg == "temperature" for k in n.keywords)
         and getattr(n.func.value, "id", "") == "self"]
kw = {k.arg: k.value for k in calls[0].keywords} if calls else {}
check("...whose transcribe decode passes temperature=0.0 and "
      "condition_on_prev_tokens=False as literals",
      len(calls) >= 1 and getattr(kw.get("temperature"), "value", None) == 0.0
      and getattr(kw.get("condition_on_prev_tokens"), "value", None) is False)
check("...and the class really inherits it",
      issubclass(D.WhisperDmlSTT, D.OnnxWhisperLoop)
      and "transcribe" in D.OnnxWhisperLoop.__dict__)

fake_ort = type(sys)("onnxruntime")
fake_ort.__version__ = "1.30.0"
real_mod = sys.modules.get("onnxruntime")
sys.modules["onnxruntime"] = fake_ort
try:
    name = report._runtime_name(D.build())
finally:
    if real_mod is None:
        sys.modules.pop("onnxruntime", None)
    else:
        sys.modules["onnxruntime"] = real_mod
check("report._runtime_name prints 'onnxruntime-dml <version>'",
      name == "onnxruntime-dml 1.30.0", name)
check("...and a plain runtime name is unchanged",
      _runtime_info.version("not_loaded_runtime") == "not_loaded_runtime")

# ---------------------------------------------------------------------------
print("\n\033[1m5. the caches stay on the GPU: IOBinding (W10)\033[0m")
from vori.inference.backends import _onnx_whisper as OW  # noqa: E402
from vori.inference.backends import stt_whisper_onnx as W  # noqa: E402

WORDS = ("checking", "the", "graphics", "card", "now")
AUDIO = np.zeros(16_000 * 2, dtype=np.float32)


def bound_run(stt=None):
    lay = kit.Layout(n_mels=128, dtype="float16", multilingual=True, words=WORDS)
    s_ = stt or stt_on(lay)
    with kit.install(lay):
        text = s_.transcribe(AUDIO, None)
    return lay, s_, text


lay, s, text = bound_run()
enc_s, dec_s = lay.sessions[0], lay.sessions[1]
check("bound path transcribes", text == " ".join(WORDS), text)
check("the decoder's run() is never called: nothing travels as a feed",
      dec_s.feeds == [] and enc_s.feeds == [], (len(dec_s.feeds), len(enc_s.feeds)))
io = dec_s.bindings[0]
binds = lambda name: [e for e in io.log if e[:2] == ("ortvalue_input", name)]  # noqa: E731
check("one IOBinding per utterance on the decoder", len(dec_s.bindings) == 1)
check("encoder_hidden_states is bound once, from GPU memory",
      binds("encoder_hidden_states") == [("ortvalue_input",
                                          "encoder_hidden_states", "dml")],
      binds("encoder_hidden_states"))
enc_names = [n for n in kit.FakeSession._cache_names(dec_s, "past_key_values")
             if ".encoder." in n]
dec_names = [n for n in kit.FakeSession._cache_names(dec_s, "past_key_values")
             if ".decoder." in n]
check("each encoder-half cache is bound once per utterance (after step 0)",
      all(len(binds(n)) == 1 for n in enc_names),
      {n: len(binds(n)) for n in enc_names})
steps = len(dec_s.bound_feeds)
check(f"each decoder-half cache is rebound output-to-input every step "
      f"({steps} steps)", all(len(binds(n)) == steps - 1 for n in dec_names),
      {n: len(binds(n)) for n in dec_names})
check("...always from device memory, never via the host",
      all(e[2] == "dml" for e in io.log if e[0] == "ortvalue_input"))
outs = {e[1]: e[2] for e in io.log if e[0] == "output"}
check("only logits are bound to the host; every present.* to the device",
      outs.get("logits") == "cpu"
      and all(v == "dml" for k, v in outs.items() if k != "logits"), outs)
check("the encoder's own output was bound to the device too",
      enc_s.bindings and enc_s.bindings[0].outputs
      and enc_s.bindings[0].outputs[0][1] == "dml")


def unbound_text():
    lay2 = kit.Layout(n_mels=128, dtype="float16", multilingual=True, words=WORDS)
    d = kit.model_dir(lay2, files=(OW.TURBO_FP16_ENCODER, OW.TURBO_FP16_DECODER))

    class _CpuTurbo(W.OnnxWhisperSTT):
        encoder_file, decoder_file = OW.TURBO_FP16_ENCODER, OW.TURBO_FP16_DECODER

    with kit.install(lay2):
        c = _CpuTurbo(model_dir=d, tier="small")
        t = c.transcribe(AUDIO, None)
        m = c._load()
        feats = c._features(AUDIO).astype(m.feat_dtype)
        enc = c._encode(m, feats)
        toks = c._decode(m, enc, c._prefix(m, "a prompt"), max_new=20,
                         temperature=0.0, condition_on_prev_tokens=False)
    return t, toks, lay2


cpu_text, cpu_toks, lay2 = unbound_text()
check("the unbound path, same fake: same transcript", cpu_text == text,
      (cpu_text, text))
with kit.install(lay):
    m = s._load()
    feats = s._features(AUDIO).astype(m.feat_dtype)
    b_toks = s._decode(m, s._encode(m, feats), s._prefix(m, "a prompt"),
                       max_new=20, temperature=0.0,
                       condition_on_prev_tokens=False)
check("...and the same tokens, prompt and all", b_toks == cpu_toks,
      (b_toks, cpu_toks))
check("whisper_onnx (CPU) never touches IOBinding", all(
    x.bindings == [] for x in lay2.sessions))
check("whisper_onnx has no bind device", W.OnnxWhisperSTT.bind_device is None)


def _no_feeds_after_step0() -> bool:
    lay_ = kit.Layout(n_mels=128, dtype="float16", multilingual=True, words=WORDS)
    s_ = stt_on(lay_)
    if _unbind["on"]:
        s_.bind_device = None
    with kit.install(lay_):
        s_.transcribe(AUDIO, None)
    return lay_.sessions[1].feeds == []


_unbind = {"on": False}
red_proof(
    "the no-feed check sees an unbound DML backend",
    holds=_no_feeds_after_step0,
    break_it=lambda: _unbind.__setitem__("on", True),
    fix_it=lambda: _unbind.__setitem__("on", False),
)

# ---------------------------------------------------------------------------
print("\n\033[1m6. verify_device(): what the benchmark trusts (W17)\033[0m")
lay_ok = kit.Layout(n_mels=128, dtype="float16", multilingual=True)
s_ok = stt_on(lay_ok)
with kit.install(lay_ok):
    ok, found = s_ok.verify_device()
check("both sessions on DirectML: verified", ok and "DmlExecutionProvider" in found,
      found)
lay_cpu = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                     decoder_providers_after_open=("CPUExecutionProvider",))
s_cpu = stt_on(lay_cpu)
with kit.install(lay_cpu):
    ok, found = s_cpu.verify_device()
check("a decoder that landed on the CPU: not verified, says what it found",
      not ok and "providers after open" in found, found)

_accel.PROVIDERS["dml"] = _real
print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
