#!/usr/bin/env python3
"""The Windows ARM64 latency work: ONNX Whisper and Kokoro, the tier ladder,
the opening clause, and the start-up inference report.

Why: measured latency on low-power hardware.

Offline by default — no weights, no network. Sections 8 and 9 run the real
models when pointed at them, and say SKIP otherwise:

    VORI_TEST_WHISPER_ONNX=<dir holding small/ base/ tiny/>   (each with
        encoder_model_int8.onnx, decoder_model_merged.onnx, tokenizer.json,
        generation_config.json)
    VORI_TEST_KOKORO_ONNX=<path to model_uint8.onnx>

Run:  python scripts/test_inference_onnx.py
"""
from __future__ import annotations

import ast
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL, SKIP = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m", "\033[33mSKIP\033[0m"
_results: list[bool] = []


def check(name: str, ok, detail: object = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail != "":
        print(f"        {detail}")


def skip(name: str, why: str) -> None:
    print(f"{SKIP}  {name} — {why}")


def fresh_home() -> str:
    home = tempfile.mkdtemp(prefix="vori-test-onnx-")
    os.environ["VORI_HOME"] = home
    return home


fresh_home()
import numpy as np  # noqa: E402

from vori import capability as cap  # noqa: E402
from vori.inference import report, roles, select, tier, weights  # noqa: E402
from vori.inference.backends import (  # noqa: E402
    _runtime_info, stt_whisper_onnx as W, tts_kokoro_onnx as K,
    tts_kokoro_torch as KT)

ARM = roles.Hardware(os="windows", arch="arm64", cpu_cores=12,
                     gpu=roles.GPU_NONE)
LADDER = W.LADDER


# ---------------------------------------------------------------------------
print("\n\033[1m1. stt_whisper_onnx — the contract, without weights\033[0m")
check("filed under its own id, claims stt", (W.id, W.role) == ("whisper_onnx", roles.STT))
check("satisfies roles.Implementation", isinstance(W, roles.Implementation))
av = W.available(ARM)
check("no weights fetched → WEIGHTS_NOT_FETCHED, never a download",
      (av.ok, av.reason) == (False, roles.WEIGHTS_NOT_FETCHED), av)
check("the ladder is small, base, tiny — largest first, costs falling",
      [t for t, _ in LADDER] == ["small", "base", "tiny"]
      and LADDER[0][1] == 1.0
      and all(a[1] > b[1] > 0 for a, b in zip(LADDER, LADDER[1:])), LADDER)
check("an unmeasured machine (or ct2's 'turbo') loads the top of the ladder",
      (W.resolve_tier("turbo"), W.resolve_tier(""), W.resolve_tier("base"))
      == ("small", "small", "base"))
built = W.build()
check("build() opens nothing — lazy, like its siblings", built._m is None)
check("built object reports id, device, runtime, tier, threads",
      (built.id, built.device, built.runtime, built.tier)
      == ("whisper_onnx", "cpu", "onnxruntime", "small")
      and isinstance(built.threads, int) and built.threads >= 1)
check("the shared decode contract", built.contract == roles.DecodeContract(fallback_temperature=None))
check("retier() refuses a tier off the ladder", built.retier("turbo") is False)
check("retier() refuses a tier whose files are not on disk, and keeps its own",
      built.retier("base") is False and built.tier == "small")
check("new-token cap: 32 + 8/s of audio, never past the context",
      (W._max_new_tokens(16_000 * 3, 2), W._max_new_tokens(16_000 * 30, 2),
       W._max_new_tokens(16_000 * 60, 300)) == (56, 272, 148))
os.environ["VORI_INFER_THREADS"] = "4"
check("VORI_INFER_THREADS overrides the thread count", W._threads() == 4)
os.environ["VORI_INFER_THREADS"] = "zero"
check("...and a value that is not a positive integer is ignored",
      W._threads() == W.split_threads(select.probe().cpu_cores)[0])
os.environ.pop("VORI_INFER_THREADS", None)

src = ast.parse((ROOT / "vori/inference/backends/_onnx_whisper.py").read_text())
calls = [n for n in ast.walk(src) if isinstance(n, ast.Call)
         and isinstance(n.func, ast.Attribute) and n.func.attr == "_decode"]
kw = {k.arg: k.value for k in calls[0].keywords} if len(calls) == 1 else {}
check("exactly one decode call, with temperature=0.0 and "
      "condition_on_prev_tokens=False as literals",
      len(calls) == 1
      and getattr(kw.get("temperature"), "value", None) == 0.0
      and getattr(kw.get("condition_on_prev_tokens"), "value", None) is False,
      ast.dump(calls[0]) if calls else "no call")

# The features against transformers' own extractor, where it is installed.
try:
    from transformers import WhisperFeatureExtractor
except Exception:
    WhisperFeatureExtractor = None
if WhisperFeatureExtractor is None:
    skip("log-mel matches WhisperFeatureExtractor", "transformers not installed")
else:
    rng = np.random.default_rng(7)
    audio = (rng.standard_normal(16_000 * 4) * 0.1).astype(np.float32)
    built._filters = W._mel_filters()
    built._window = np.hanning(W._N_FFT + 1)[:-1].astype(np.float32)
    ours = built._features(audio)
    ref = WhisperFeatureExtractor(feature_size=80)(
        audio, sampling_rate=16_000, return_tensors="np").input_features
    err = float(np.max(np.abs(ours - ref)))
    check(f"log-mel matches WhisperFeatureExtractor (max err {err:.1e})",
          ours.shape == ref.shape == (1, 80, 3000) and err < 1e-4, err)

# ---------------------------------------------------------------------------
print("\n\033[1m1b. the shared loop reads the export's shape from its own "
      "files (W03)\033[0m")
sys.path.insert(0, str(ROOT / "scripts"))
import onnx_whisper_testkit as kit  # noqa: E402
from vori.inference.backends import _onnx_whisper as OW  # noqa: E402


def _open_fake(layout, cls=None):
    d = kit.model_dir(layout, files=(W.ENCODER, W.DECODER))
    with kit.install(layout):
        stt = (cls or W.OnnxWhisperSTT)(model_dir=d, tier="small")
        m = stt._load()
        text = stt.transcribe(np.zeros(16_000, dtype=np.float32), None)
        prompted = stt._prefix(m, "Ginu")
    return stt, m, text, prompted


turbo = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                   words=("graphics", "card"))
t_stt, t_m, t_text, t_prompted = _open_fake(turbo)
check("a 128-bin fp16 multilingual export: prefix is sot, en, transcribe, "
      "notimestamps", t_stt._prefix(t_m, None)
      == [kit.SOT, kit.LANG_EN, kit.TRANSCRIBE, kit.NO_TS],
      t_stt._prefix(t_m, None))
check("...and a prompt goes before it, the head kept whole",
      t_prompted[0] == kit.PREV and t_prompted[-4:]
      == [kit.SOT, kit.LANG_EN, kit.TRANSCRIBE, kit.NO_TS], t_prompted)
check("...its empty caches are float16, read off the graph's own inputs",
      {v.dtype for v in t_m.empty.values()} == {np.dtype("float16")},
      {k: v.dtype for k, v in t_m.empty.items()})
check("...the features it fed the encoder were 128 bins of float16 (the fake "
      "asserts both)", t_text == "graphics card", t_text)
check("...and the filterbank it loaded has 128 rows",
      t_stt._filters.shape == (128, 201), getattr(t_stt._filters, "shape", None))

dot_en = kit.Layout(n_mels=80, dtype="float32", multilingual=False)
e_stt, e_m, e_text, _ = _open_fake(dot_en)
check("an 80-bin fp32 .en export: prefix is sot, notimestamps, as before W03",
      e_stt._prefix(e_m, None) == [kit.SOT, kit.NO_TS], e_stt._prefix(e_m, None))
check("...float32 caches, as before",
      {v.dtype for v in e_m.empty.values()} == {np.dtype("float32")})
check("...and it transcribes", e_text == "hello world", e_text)

# A .en export with no config.json (whisper_onnx never fetches one) is 80 bins
# and English-only, whatever its tokenizer happens to carry.
bare = kit.Layout(n_mels=80, multilingual=True)
d = kit.model_dir(bare, files=(W.ENCODER, W.DECODER))
(d / "config.json").unlink()
with kit.install(bare):
    b_stt = W.OnnxWhisperSTT(model_dir=d, tier="small")
    b_m = b_stt._load()
check("no config.json: 80 bins and the .en prefix, even if the tokenizer has "
      "<|en|>", (b_stt._filters.shape[0], b_stt._prefix(b_m, None))
      == (80, [kit.SOT, kit.NO_TS]), (b_stt._filters.shape, b_stt._prefix(b_m, None)))

f80, f128 = OW._mel_filters(80), OW._mel_filters(128)
check("the vendored 128-bin filterbank is (128, 201)", f128.shape == (128, 201),
      f128.shape)
check("...covering the same FFT bins as the 80-bin one, every filter "
      "non-empty and non-negative",
      ((f128.sum(0) > 0).sum() == (f80.sum(0) > 0).sum()
       and bool((f128 >= 0).all()) and bool((f128.sum(1) > 0).all())),
      ((f128.sum(0) > 0).sum(), (f80.sum(0) > 0).sum()))
try:
    import mlx_whisper as _mw
    _src = pathlib.Path(_mw.__file__).parent / "assets" / "mel_filters.npz"
    with np.load(_src) as _d:
        check("...and it is Whisper's own mel_128, value for value",
              np.array_equal(_d["mel_128"].astype(np.float64), f128))
except ImportError:
    skip("the 128-bin filterbank equals Whisper's own", "mlx_whisper not installed")
check("...and the default is still the 80-bin file",
      np.array_equal(OW._mel_filters(), f80))

# ---------------------------------------------------------------------------
print("\n\033[1m2. tts_kokoro_onnx — the contract, without weights\033[0m")
check("filed under its own id, claims tts", (K.id, K.role) == ("kokoro_onnx", roles.TTS))
check("satisfies roles.Implementation", isinstance(K, roles.Implementation))
av = K.available(ARM)
check("no graph fetched → WEIGHTS_NOT_FETCHED",
      (av.ok, av.reason) == (False, roles.WEIGHTS_NOT_FETCHED), av)
kb = K.build()
check("same voices as the torch sibling, and a real word clock",
      kb.voices == KT.KokoroTorchTTS.voices and kb.has_word_timing is True)
check("the 8-bit graph that measured fastest, not the ConvInteger one",
      (K.GRAPH, K.TIER) == ("model_uint8.onnx", "uint8"))
check("build() constructs nothing heavy", kb._session is None and kb._pipeline is None)

# ---------------------------------------------------------------------------
print("\n\033[1m3. tier.py — the ladder\033[0m")


def pick(pass_s, measured="small", target="windows-arm64"):
    return tier.decide(target, False, pass_s, trigger=tier.TRIGGER_FIRST_BOOT,
                       backend="whisper_onnx", measured_tier=measured,
                       ladder=LADDER)


check("small under the ceiling stays small", pick(1.5).tier == "small")
check("small at 2.5 s → base (predicted 0.9 s)", pick(2.5).tier == "base")
check("small at 5.0 s (the Surface's torch number) → base, just",
      pick(5.0).tier == "base")
check("small at 8 s → tiny", pick(8.0).tier == "tiny")
check("nothing fits → the smallest, never nothing", pick(60.0).tier == "tiny")
check("a fast pass on tiny climbs back to small", pick(0.3, "tiny").tier == "small")
check("the state records which backend and tier were measured",
      (pick(2.5).backend, pick(2.5).measured_tier) == ("whisper_onnx", "small"))
check("the Mac stays exempt even with a ladder",
      pick(9.0, target="darwin-arm64").reason == tier.REASON_MAC_EXEMPT)
check("no ladder is ct2's two-tier rule, unchanged",
      (tier.decide("linux-x64", False, 2.5, trigger="x").tier,
       tier.decide("linux-x64", False, 1.0, trigger="x").tier)
      == (tier.SMALL, tier.TURBO))
check("a measured tier not on the ladder falls back to ct2's rule",
      tier.decide("linux-x64", False, 2.5, trigger="x", measured_tier="turbo",
                  ladder=LADDER).tier == tier.SMALL)

fresh_home()
calls = []
tier.run("windows-arm64", False, lambda: calls.append(1) or 1.0,
         backend="torch_whisper", measured_tier="small")
check("first boot measures once", calls == [1])
tier.run("windows-arm64", False, lambda: calls.append(2) or 1.0,
         backend="torch_whisper", measured_tier="small")
check("same engine next boot: no measurement", calls == [1])
st = tier.run("windows-arm64", False, lambda: calls.append(3) or 3.0,
              backend="whisper_onnx", measured_tier="small", ladder=LADDER)
check("a new STT engine re-measures once (TRIGGER_BACKEND_CHANGED)",
      calls == [1, 3] and st.trigger == tier.TRIGGER_BACKEND_CHANGED
      and st.tier == "base", (calls, st))
tier.run("windows-arm64", False, lambda: calls.append(4) or 9.0,
         backend="whisper_onnx", measured_tier="base", ladder=LADDER)
check("...and not again after that", calls == [1, 3])
check("a caller that names no backend never sees that trigger",
      tier.should_measure("windows-arm64", False) is None)

fresh_home()
tier._persist(tier.TierState(tier="small", reason=tier.REASON_MEASURED,
                             target="windows-arm64", accelerated=False,
                             measured_s=5.1, measured_at=1.0,
                             trigger=tier.TRIGGER_FIRST_BOOT))
check("a record from before engines were recorded counts as a change, once",
      tier.should_measure("windows-arm64", False, backend="whisper_onnx")
      == tier.TRIGGER_BACKEND_CHANGED)


class Row:
    def __init__(self, s):
        self.measured_s, self.absent = s, ""
        self.backend, self.tier, self.ladder = "whisper_onnx", "small", LADDER
        self.device = "cpu"


class Rep:
    target, accelerated = "windows-arm64", False

    def __init__(self, s):
        self.roles = {roles.STT: Row(s)}


fresh_home()
switched = []
st = tier.run_from_report(Rep(4.0), on_switch=switched.append)
check("run_from_report reads backend, tier and ladder off the STT row",
      st.tier == "base" and st.backend == "whisper_onnx"
      and st.measured_tier == "small", st)
check("...and on_switch fires with the new state", [s.tier for s in switched] == ["base"])

# switch_live drives retier() on the live backend.
seen = []


class Live:
    def retier(self, t):
        seen.append(t)
        return True


real = tier._live_backend
tier._live_backend = lambda: Live()
try:
    tier.switch_live(st)
finally:
    tier._live_backend = real
check("switch_live moves the live backend to the new tier", seen == ["base"])
tier._live_backend = lambda: object()
try:
    tier.switch_live(st)       # no retier(): nothing happens, nothing raises
    ok = True
except Exception as e:
    ok = e
finally:
    tier._live_backend = real
check("...and a backend without retier() is left alone, silently", ok is True, ok)

# ---------------------------------------------------------------------------
print("\n\033[1m4. weights.py — the ONNX rows\033[0m")
real_target = cap.target_key


def rows_on(target, persisted=None):
    fresh_home()
    if persisted:
        tier._persist(tier.TierState(
            tier=persisted, reason="measured", target=target,
            accelerated=False, measured_s=1.0, measured_at=1.0,
            trigger="x", backend="whisper_onnx"))
    cap.target_key = lambda *a, **k: target
    try:
        return weights._builtin_weights()
    finally:
        cap.target_key = real_target


arm = rows_on("windows-arm64")
stt_rows = [w for w in arm if w["role"] == "stt" and w["backend"] == "whisper_onnx"]
check("windows-arm64, unmeasured: all three tiers, so a step-down never waits",
      sorted({w["tier"] for w in stt_rows}) == ["base", "small", "tiny"]
      and len(stt_rows) == 12, [(w["tier"], w["url"]) for w in stt_rows])
check("...each tier the four files the backend opens",
      all(sorted(w["url"].rsplit("/", 1)[1] for w in stt_rows if w["tier"] == t)
          == sorted(W.FILES) for t in ("small", "base", "tiny")))
check("...pinned to a commit, never a branch",
      all("/resolve/main/" not in w["url"] for w in arm
          if w["backend"] in ("whisper_onnx", "kokoro_onnx")))
check("...every row carries a sha256 and a size",
      all(len(w["sha256"]) == 64 and w["size"] > 0 for w in stt_rows))
check("...and the Kokoro graph", [w["url"].rsplit("/", 1)[1] for w in arm
                                 if w["backend"] == "kokoro_onnx"] == [K.GRAPH])
base_rows = {w["tier"] for w in rows_on("windows-arm64", "base")
             if w["backend"] == "whisper_onnx"}
check("after a step-down to base: base and tiny only", base_rows == {"base", "tiny"},
      base_rows)
for t in ("darwin-arm64", "linux-x64", "windows-x64"):
    check(f"{t} owes none of these bytes",
          not [w for w in rows_on(t) if w["backend"] in ("whisper_onnx", "kokoro_onnx")])
fresh_home()
cap.target_key = lambda *a, **k: "windows-arm64"
try:
    resolved = weights._resolved_weights(include_fallback=True)
finally:
    cap.target_key = real_target
check("whisper_onnx claims the stt role ahead of torch_whisper",
      {w["backend"] for w in resolved if w["role"] == "stt"} == {"whisper_onnx"})

# per-file presence: one file on disk of the right size is done, its
# missing siblings are owed.
fresh_home()
row = dict(stt_rows[3])  # a small file: generation_config.json
dest = weights._weight_path(row["role"], row["backend"], row["tier"],
                            row["url"].rsplit("/", 1)[1])
dest.parent.mkdir(parents=True, exist_ok=True)
dest.write_bytes(b"x" * row["size"])
check("a file on disk at its listed size counts as present, alone",
      weights._file_present(row) and not weights._file_present(stt_rows[0]))

# ---------------------------------------------------------------------------
print("\n\033[1m5. the opening clause\033[0m")
from vori.speech_filter import opening_clause, sentences  # noqa: E402
from vori.session import _open_with_clause  # noqa: E402

cases = {
    "Okay, so the latency on the Surface comes down to two things: Whisper "
    "and Kokoro both running slowly on the CPU.":
        ["Okay, so the latency on the Surface comes down to two things:",
         "Whisper and Kokoro both running slowly on the CPU."],
    "The status of your Chinese restaurant order is that it was confirmed "
    "twenty minutes ago and the driver is on the way now.":
        ["The status of your Chinese restaurant order is that it was "
         "confirmed twenty minutes ago", "and the driver is on the way now."],
    "Sure, let me check that for you and see what the latest status is.":
        ["Sure, let me check that for you and see what the latest status is."],
    "It cost 1,000 dollars in total and that was much more than we expected.":
        ["It cost 1,000 dollars in total and that was much more than we expected."],
    "Short, fine.": ["Short, fine."],
}
for text, want in cases.items():
    got = opening_clause(text)
    check(f"opening_clause: {text[:44]}…", got == want, got)
check("the halves are the sentence, word for word — nothing added or dropped",
      all(" ".join(opening_clause(t)).split() == t.split() for t in cases))

reply = ("Okay, so the latency on the Surface comes down to two things: "
         "Whisper and Kokoro both running slowly on the CPU. That is the short "
         "answer. Want the details?")
parts = _open_with_clause(reply)
items = [s for p in parts for s in sentences(p)]
check("_open_with_clause: clause first, then every later sentence as before",
      items == ["Okay, so the latency on the Surface comes down to two things:",
                "Whisper and Kokoro both running slowly on the CPU.",
                "That is the short answer.", "Want the details?"], items)
check("...and a reply with nothing to split is passed through untouched",
      _open_with_clause("Yes. Done.") == ["Yes. Done."])

# ---------------------------------------------------------------------------
print("\n\033[1m6. the start-up inference report\033[0m")
host = cap.detect_host_arch()
check("detect_host_arch() answers a normalised arch",
      host in ("arm64", "x64", "x86"), host)
info = subprocess.run(
    [sys.executable, "-c",
     "import sys; sys.path.insert(0, %r); "
     "from vori.inference.backends import _runtime_info as r; "
     "d = r.describe(); "
     "print(sorted(d), 'torch' in sys.modules, 'onnxruntime' in sys.modules)"
     % str(ROOT)],
    capture_output=True, text=True, timeout=120)
check("_runtime_info imports no runtime to describe one",
      info.stdout.strip() == "[] False False", info.stdout + info.stderr)
check("torch build settings parse",
      _runtime_info._torch_config(
          "Build settings: BLAS_INFO=open, CXX=x, USE_MKLDNN=OFF, USE_OPENMP=ON")
      == {"blas_info": "open", "use_mkldnn": "OFF", "use_openmp": "ON"})

rr = report.RoleReport(role="stt", backend="whisper_onnx", device="cpu",
                       measured_s=0.84, budget_s=0.7, met=False,
                       runtime="onnxruntime 1.29.0", threads=12, tier="base",
                       ladder=LADDER)
check("a role row prints tier, runtime and threads",
      rr.as_dict() == {"backend": "whisper_onnx", "device": "cpu", "tier": "base",
                       "runtime": "onnxruntime 1.29.0", "threads": 12,
                       "budget_s": 0.7, "measured_s": 0.84, "met": False},
      rr.as_dict())
check("...and the ladder stays off the wire", "ladder" not in rr.as_dict())
rpt = report.Report(target="windows-arm64", accelerated=False,
                    roles={"stt": rr},
                    machine={"process_arch": "arm64", "host_arch": "arm64",
                             "emulated": False, "cores": 12,
                             "runtimes": {"torch": {"cpu_capability": "NO AVX"}}})
lines = rpt.panel_lines()
check("the first panel line says native or emulated",
      lines[0] == "machine: windows-arm64 process on arm64 host (native) · "
                  "12 cores · torch kernels NO AVX", lines)
check("the stt line names tier, runtime, threads and the pass",
      lines[1] == "stt: whisper_onnx/base · onnxruntime 1.29.0 cpu · "
                  "12 threads · 0.84s (budget 0.7s)", lines)
emu = report.Report(target="windows-x64", accelerated=False, roles={},
                    machine={"process_arch": "x64", "host_arch": "arm64",
                             "emulated": True, "cores": 12})
check("an x64 process on an ARM host reads as emulated",
      emu.panel_lines()[0].startswith(
          "machine: windows-x64 process on arm64 host (emulated)"),
      emu.panel_lines())
check("as_dict carries the machine block", "machine" in rpt.as_dict())

# ---------------------------------------------------------------------------
print("\n\033[1m7. seam\033[0m")
seam = subprocess.run([sys.executable, str(ROOT / "scripts/check_seam_imports.py")],
                      capture_output=True, text=True, timeout=120)
check("no new seam violations", seam.returncode == 0, seam.stdout[-400:])

# ---------------------------------------------------------------------------
print("\n\033[1m8. real Whisper models (optional)\033[0m")
wdir = os.environ.get("VORI_TEST_WHISPER_ONNX")
if not wdir:
    skip("transcription on every tier", "VORI_TEST_WHISPER_ONNX not set")
else:
    import time
    from vori.inference import budget
    clip, _ = budget.load_fixture_audio()
    for t, _ in LADDER:
        stt = W.OnnxWhisperSTT(model_dir=pathlib.Path(wdir) / t, tier=t)
        silence = stt.transcribe(np.zeros(16_000, np.float32), None)
        t0 = time.perf_counter()
        out = stt.transcribe(clip, "Vori, Kokoro, Whisper")
        dt = time.perf_counter() - t0
        check(f"{t}: decodes silence and the fixture without raising "
              f"({dt:.2f}s, {stt.threads} threads)",
              isinstance(silence, str) and isinstance(out, str), (silence, out))
    speech = os.environ.get("VORI_TEST_SPEECH_WAV")
    if speech:
        import soundfile as sf
        a, sr = sf.read(speech, dtype="float32")
        stt = W.OnnxWhisperSTT(model_dir=pathlib.Path(wdir) / "tiny", tier="tiny")
        text = stt.transcribe(a, None).lower()
        check("tiny transcribes real speech", "restaurant" in text, text)
    # retier() against real files, through a fake home laid out like weights.py's.
    home = fresh_home()
    for t, _ in LADDER:
        d = pathlib.Path(home) / "models" / "stt" / "whisper_onnx" / t
        d.parent.mkdir(parents=True, exist_ok=True)
        d.symlink_to(pathlib.Path(wdir).resolve() / t)
    live = W.build()
    live.transcribe(np.zeros(16_000, np.float32), None)
    ok = live.retier("tiny")
    check("retier() switches a loaded model in place and opens the new one",
          ok and live.tier == "tiny" and live._m is not None
          and live.model.endswith("tiny"), (ok, live.tier, live.model))

print("\n\033[1m9. real Kokoro graph (optional)\033[0m")
kpath = os.environ.get("VORI_TEST_KOKORO_ONNX")
if not kpath:
    skip("synthesis with a word clock", "VORI_TEST_KOKORO_ONNX not set")
else:
    tts = K.KokoroOnnxTTS(model_path=pathlib.Path(kpath))
    chunks = list(tts.synthesise("Sure, let me check that.", "af_heart", 1.0))
    words = [w for c in chunks for w in c.words]
    check("audio at 24 kHz, and a word clock that starts at zero-ish and rises",
          chunks and all(c.sample_rate == 24_000 and c.audio.size for c in chunks)
          and [w.text for w in words][:2] == ["Sure", ","]
          and all(a.start_s <= b.start_s for a, b in zip(words, words[1:])),
          [(w.text, w.start_s) for w in words])

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
