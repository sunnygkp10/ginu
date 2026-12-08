#!/usr/bin/env python3
"""Every way GPU speech can fail, and where each one lands. Windows GPU
build tasks W18 (build tasks §5's table, row by row).

The STT row is `(whisper_dml, ct2)`: the real `stt_whisper_dml` module,
probed through the real `_accel` with a fake probe child, opening fake ONNX
sessions (`onnx_whisper_testkit`), ahead of a CPU stand-in filed as `ct2`.
VAD is the fixture. "Windows" is a `Hardware` record and a patched target
key. Each row runs the real `Ears.load()` and `Ears.transcribe()` and
asserts:

  - the session ends on the CPU candidate (`ct2`),
  - exactly one reason is recorded — a `tried` entry for a GPU that was
    never selected, or one notice line for one that was demoted,
  - nothing raises out of `Ears.load()` or `Ears.transcribe()`,
  - the wall time stays under the row's named limit plus a second.

The one row that refuses is the operator's own: `VORI_BACKENDS=stt=
whisper_dml` with a failed verdict refuses at start-up with the reason
(`select._forced`), exactly as every other unusable override does.

Red-prove (build tasks W18): break `Ears._warm_accelerated`'s catch and the
warm-up rows fail; that is done at the end of this file, every run.

Run:  python scripts/test_stt_gpu_fallback_matrix.py
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from unittest import mock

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


os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-gpu-matrix-")
from vori.capability import OVERRIDE_ENV, SelectionRefused  # noqa: E402

os.environ.pop(OVERRIDE_ENV, None)

import numpy as np  # noqa: E402

import onnx_whisper_testkit as kit  # noqa: E402
from vori import capability, ui  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.inference import roles, select, tier, weights  # noqa: E402
from vori.inference.backends import _accel  # noqa: E402
from vori.inference.backends import stt_whisper_dml as D  # noqa: E402
from vori.storage import paths  # noqa: E402

WIN = roles.Hardware(os="windows", arch="x64", cpu_cores=8, gpu=roles.GPU_NONE)

# -- the CPU stand-in, filed as ct2 ------------------------------------------
_pkg = Path(tempfile.mkdtemp(prefix="vori-matrix-pkg-"))
(_pkg / "matrixcpu").mkdir()
(_pkg / "matrixcpu" / "__init__.py").write_text("")
(_pkg / "matrixcpu" / "ct2.py").write_text(textwrap.dedent('''\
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

TABLE = {
    roles.STT: {WIN.target: (select.Candidate("whisper_dml", "stt_whisper_dml"),
                             select.Candidate("ct2", "ct2", package="matrixcpu"))},
    roles.VAD: {WIN.target: (select.Candidate("fixture", "fixture"),)},
}
REAL_TABLE = select.CANDIDATES

# -- the fake probe child ----------------------------------------------------
_child = Path(tempfile.mkdtemp(prefix="vori-matrix-child-")) / "probe.py"
_child.write_text(textwrap.dedent('''\
    import json, os, sys, time
    provider, step = sys.argv[1], sys.argv[2]
    want = os.environ.get("FAKE_" + step.upper(), "ok")
    if want == "hang":
        time.sleep(60)
    if want == "crash":
        raise SystemError("access violation in the display driver")
    if want == "ok":
        print(json.dumps({"ok": True, "why": "", "adapter": "Fake GPU",
                          "vendor_id": 4318, "device_id": 0, "driver": "1"}))
    else:
        print(json.dumps({"ok": False, "why": want}))
    '''))
_accel._PROBE_ARGV = [sys.executable, str(_child)]
_real_dml = _accel.PROVIDERS["dml"]
PROBE_LIMIT = 2.0
_accel.PROVIDERS["dml"] = dataclasses.replace(
    _real_dml, fingerprint=lambda: {"drivers": "fake", "os": "1", "runtime": "x"},
    timeouts={"device": (PROBE_LIMIT, PROBE_LIMIT),
              "decode": (PROBE_LIMIT, PROBE_LIMIT)})

notices: list[str] = []
_real_event = ui.event


def _event(kind, text, *a, **k):
    if "stt:" in str(text):
        notices.append(str(text))
    return _real_event(kind, text, *a, **k)


ui.event = _event
WARM_LIMIT, PASS_LIMIT = 1.5, 1.5
CLIP = np.zeros(16_000 * 2, dtype=np.float32)
WORDS = ("checking", "the", "graphics", "card", "now")


def fresh(device="ok", decode="ok", weights_present=True, layout=None,
          override=None):
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-gpu-matrix-")
    os.environ["FAKE_DEVICE"], os.environ["FAKE_DECODE"] = device, decode
    select.reset()
    select.CANDIDATES = TABLE
    select._hardware = WIN
    if override:
        os.environ[OVERRIDE_ENV] = override
    else:
        os.environ.pop(OVERRIDE_ENV, None)
    roles.ACCEL_WARM_DEADLINE_S = WARM_LIMIT
    roles.ACCEL_PASS_DEADLINE_S = PASS_LIMIT
    notices.clear()
    lay = layout or kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                               words=WORDS)
    if weights_present:
        kit.model_dir(lay, files=(D.FILES[0], D.FILES[1]), root=D.model_dir())
    return lay


@contextlib.contextmanager
def on_windows(lay):
    with mock.patch.object(capability, "target_key", lambda *a, **k: "windows-x64"), \
            kit.install(lay):
        yield


def session(lay, *, utterances=1, before_pass=None):
    """Load ears and hear `utterances` clips. Returns (ears, texts, error)."""
    texts, err, e = [], None, None
    with on_windows(lay):
        try:
            e = Ears(on_utterance=lambda *a, **k: None)
            e.load()
            if before_pass is not None:
                before_pass(lay)
            for _ in range(utterances):
                texts.append(e.transcribe(CLIP)[0])
        except Exception as x:                              # noqa: BLE001
            err = x
    os.environ.pop(OVERRIDE_ENV, None)
    return e, texts, err


def decode_verdict():
    return _accel.verdict(_accel.cache_key("dml", "decode",
                                           weights.whisper_dml_model_id()))


def gpu_reasons(sel) -> list[str]:
    return [t.why for t in sel.tried if t.name == "whisper_dml" and t.why]


def row(name: str, limit: float, *, expect_reason: str, demoted: bool = False,
        **kw):
    """Run one matrix row and check the four things every row must hold."""
    pre = kw.pop("pre", None)
    lay = fresh(**{k: v for k, v in kw.items()
                   if k in ("device", "decode", "weights_present", "layout")})
    if pre is not None:
        pre(lay)
    t0 = time.monotonic()
    e, texts, err = session(lay, utterances=kw.get("utterances", 1),
                            before_pass=kw.get("before_pass"))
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


# ---------------------------------------------------------------------------
print("\n\033[1mthe GPU is never selected\033[0m")
row("no DML provider in the wheel", PROBE_LIMIT,
    device="DmlExecutionProvider not available",
    expect_reason="no DirectX 12 GPU passed the probe: DmlExecutionProvider "
                  "not available")
row("software adapter only", PROBE_LIMIT,
    device="Microsoft Basic Render Driver only",
    expect_reason="Microsoft Basic Render Driver only")
row("stage-1 probe hangs", PROBE_LIMIT + 3, device="hang",
    expect_reason=f"probe timed out after {PROBE_LIMIT:g} s")
row("stage-1 probe crashes", PROBE_LIMIT + 3, device="crash",
    expect_reason="SystemError: access violation in the display driver")
row("stage-2 decodes the wrong words", PROBE_LIMIT + 3,
    decode="decoded 'you you', expected 'checking the graphics card now'",
    expect_reason="decoded 'you you'")
row("weights missing, CPU files present", PROBE_LIMIT, weights_present=False,
    expect_reason=roles.WEIGHTS_NOT_FETCHED)


def _partial(lay):
    d = D.model_dir()
    for f in D.FILES[2:]:
        (d / f).unlink(missing_ok=True)
    (d / "tokenizer.json.part").write_bytes(b"half")


row("download interrupted (files half there)", PROBE_LIMIT, pre=_partial,
    expect_reason=roles.WEIGHTS_NOT_FETCHED)

# fresh install: no CPU files yet, so no GPU row is offered (F8)
import importlib.util as _iu  # noqa: E402

_real_find_spec = _iu.find_spec


def _fake_spec(name, *a, **k):
    if name == "faster_whisper":
        return object()
    if name == "transformers":
        return None
    return _real_find_spec(name, *a, **k)


fresh(weights_present=False)
with on_windows(kit.Layout()):
    _accel.run_probe("dml", "device", target="windows-x64")
    with mock.patch("importlib.util.find_spec", side_effect=_fake_spec):
        fresh_rows = weights._resolved_weights(include_fallback=True)
check("weights missing on a fresh install (F8): the CPU row is fetched first, "
      "no GPU row", {r["backend"] for r in fresh_rows if r["role"] == "stt"}
      == {"ct2"}, {r["backend"] for r in fresh_rows})
row("...and that session still hears, on ct2", PROBE_LIMIT,
    weights_present=False, expect_reason=roles.WEIGHTS_NOT_FETCHED)


def _corrupt(lay):
    paths.local_json().parent.mkdir(parents=True, exist_ok=True)
    paths.local_json().write_text(json.dumps({"accel_verdicts": "garbage"}))


row("verdict slot corrupt (re-probed; this box has no provider)", PROBE_LIMIT,
    pre=_corrupt, device="DmlExecutionProvider not available",
    expect_reason="DmlExecutionProvider not available")


def _unwritable(lay):
    paths.local_json().parent.mkdir(parents=True, exist_ok=True)
    paths.local_json().mkdir()


row("local.json unwritable (verdict not kept; session runs)", PROBE_LIMIT,
    pre=_unwritable, device="Microsoft Basic Render Driver only",
    expect_reason="Basic Render Driver only")

# ---------------------------------------------------------------------------
print("\n\033[1mthe GPU is selected, then demoted\033[0m")
row("CPU-only providers after open", WARM_LIMIT + 2, demoted=True,
    layout=kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                      words=WORDS, providers_after_open=("CPUExecutionProvider",)),
    expect_reason="providers after open")
e, _ = row("warm-up timeout", WARM_LIMIT + 2, demoted=True,
           layout=kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                             words=WORDS, run_delay_s=30),
           expect_reason=f"warm-up timed out after {WARM_LIMIT:g} s")
check("...and the failure is written, so the next boot says no",
      decode_verdict() is not None and not decode_verdict().ok)


def _slow(lay):
    roles.ACCEL_WARM_DEADLINE_S = 8.0


row("warm-up slower than the 2.0 s ceiling", 8.0, demoted=True, pre=_slow,
    layout=kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                      words=("a",), run_delay_s=0.8),
    expect_reason="over the 2 s ceiling")


def _cpu_turbo(lay):
    roles.ACCEL_WARM_DEADLINE_S = 8.0
    tier._persist(tier.TierState(tier="turbo", reason=tier.REASON_MEASURED,
                                 target=WIN.target, accelerated=False,
                                 measured_s=0.3, measured_at=1.0,
                                 trigger=tier.TRIGGER_FIRST_BOOT, backend="ct2",
                                 measured_tier="turbo"))


row("warm-up slower than this machine's CPU turbo pass", 8.0, demoted=True,
    pre=_cpu_turbo,
    layout=kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                      words=("a",), run_delay_s=0.2),
    expect_reason="slower than this machine's CPU turbo pass")


def _break_mid(lay):
    lay.run_error = RuntimeError("DXGI_ERROR_DEVICE_REMOVED")


row("error mid-session (device removed)", WARM_LIMIT + 2, demoted=True,
    before_pass=_break_mid, expect_reason="DXGI_ERROR_DEVICE_REMOVED")


def _hang_mid(lay):
    lay.run_delay_s = 30


row("hang mid-session", PASS_LIMIT + 3, demoted=True, before_pass=_hang_mid,
    expect_reason=f"pass timed out after {PASS_LIMIT:g} s")

# ---------------------------------------------------------------------------
print("\n\033[1mthe operator's overrides\033[0m")
lay = fresh(device="Microsoft Basic Render Driver only")
os.environ[OVERRIDE_ENV] = "stt=ct2"
before = _accel.spawns
e, texts, err = session(lay)
check("VORI_BACKENDS=stt=ct2: ct2, no probe spawned, nothing raised",
      err is None and e._whisper.id == "ct2" and _accel.spawns == before
      and texts == ["cpu heard you"], (repr(err), _accel.spawns - before))

lay = fresh(device="Microsoft Basic Render Driver only")
os.environ[OVERRIDE_ENV] = "stt=whisper_dml"
e, texts, err = session(lay)
check("VORI_BACKENDS=stt=whisper_dml with a failed verdict refuses at "
      "start-up, with the reason", isinstance(err, SelectionRefused)
      and "Microsoft Basic Render Driver only" in str(err), repr(err))

# ---------------------------------------------------------------------------
print("\n\033[1mred-proof\033[0m")
real = Ears._warm_accelerated


def _warm_rows_hold() -> bool:
    for _name, lay_kw, _reason in (
            ("warm-up timeout", dict(run_delay_s=30), "warm-up timed out"),
            ("CPU-only providers after open",
             dict(providers_after_open=("CPUExecutionProvider",)),
             "providers after open")):
        lay_ = kit.Layout(n_mels=128, dtype="float16", multilingual=True,
                          words=WORDS, **lay_kw)
        fresh(layout=lay_)
        e_, texts_, err_ = session(lay_)
        if err_ is not None or e_ is None or e_._whisper.id != "ct2":
            return False
    return True


def _no_catch(self, selection):
    from vori.inference import budget
    result = budget.warm(selection)         # AcceleratorFailed escapes
    return result.cadence


held = _warm_rows_hold()
Ears._warm_accelerated = _no_catch
try:
    broke = not _warm_rows_hold()
finally:
    Ears._warm_accelerated = real
after = _warm_rows_hold()
check("red-proof — without Ears' warm-up catch the warm-up rows fail; with "
      "it they hold", held and broke and after,
      f"held={held} broke={broke} after={after}")

select.CANDIDATES = REAL_TABLE
select.reset()
_accel.PROVIDERS["dml"] = _real_dml
print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
