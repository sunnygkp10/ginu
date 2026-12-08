#!/usr/bin/env python3
"""`scripts/bench_stt_role.py` — the headless speech benchmark (Windows GPU
build tasks W17). Hermetic: the fixture backend, and fake GPU backends on a
fake Windows `Hardware`.

Run:  python scripts/test_bench_stt_role.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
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


os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-bench-")

print("\n\033[1m1. end to end on the fixture backend\033[0m")
env = dict(os.environ, VORI_BACKENDS="stt=fixture")
t0 = time.monotonic()
# A one-clip corpus from the synthetic speech fixture the package ships, so the
# test never depends on recorded voices.
CLIPS = Path(tempfile.mkdtemp(prefix="vori-test-bench-clips-"))
(CLIPS / "probe.wav").write_bytes(
    (ROOT / "vori" / "inference" / "fixtures" / "probe-speech.wav").read_bytes())
(CLIPS / "corpus.json").write_text(json.dumps({"clips": [
    {"id": "probe", "wav": "probe.wav", "text": "Checking the graphics card now."}]}))
r = subprocess.run([sys.executable, str(ROOT / "scripts" / "bench_stt_role.py"),
                    "--clips", str(CLIPS)],
                   capture_output=True, text=True, env=env, timeout=120)
took = time.monotonic() - t0
try:
    out = json.loads(r.stdout)
except ValueError:
    out = {}
check(f"VORI_BACKENDS=stt=fixture runs end to end in under 10 s ({took:.1f} s), "
      "exit 0, one JSON object", r.returncode == 0 and out and took < 10,
      (r.returncode, r.stderr[-400:]))
check("...it names the backend, its device and every clip",
      out.get("backend") == "fixture" and out.get("device") == "cpu"
      and len(out.get("clips", [])) > 0, {k: out.get(k) for k in ("backend",
                                                                   "device")})
check("...WER is pooled from corpus.json's references",
      isinstance(out.get("wer"), float))
if out.get("target", "").startswith(("windows-", "linux-x64")):
    # Windows has the DirectML block, Linux x64 the CUDA one: each is a real
    # provider block there, not a "not here" list.
    print("  (on Windows / Linux x64: the not-here check does not apply)")
else:
    check("on the Mac the GPU block says 'not Windows' and 'not Linux x64'",
          out.get("gpu") == {"not_here": {"dml": "not Windows",
                                          "cuda": "not Linux x64"}},
          out.get("gpu"))

print("\n\033[1m2. it never claims a GPU it cannot prove\033[0m")
from vori.capability import OVERRIDE_ENV  # noqa: E402
from vori.inference import roles, select  # noqa: E402

import bench_stt_role as bench  # noqa: E402

os.environ.pop(OVERRIDE_ENV, None)
pkg = Path(tempfile.mkdtemp(prefix="vori-bench-pkg-"))
(pkg / "benchfake").mkdir()
(pkg / "benchfake" / "__init__.py").write_text("")
SRC = textwrap.dedent('''\
    from vori.inference import roles
    id = {id!r}
    role = roles.STT
    device = "gpu"

    class _S:
        id = {id!r}
        device = "gpu"
        tier = "turbo"
        adapter = "Fake GPU"
        contract = roles.DecodeContract(fallback_temperature=None)
        def transcribe(self, audio, prompt):
            return "hello"
        {verify}

    def available(hw):
        return roles.Availability.yes()

    def build():
        return _S()
    ''')
(pkg / "benchfake" / "proven.py").write_text(SRC.format(
    id="proven", verify="def verify_device(self):\n            return True, 'dml on both'"))
(pkg / "benchfake" / "landed.py").write_text(SRC.format(
    id="landed", verify="def verify_device(self):\n"
                        "            return False, \"['CPUExecutionProvider']\""))
(pkg / "benchfake" / "silent.py").write_text(SRC.format(id="silent", verify="pass"))
sys.path.insert(0, str(pkg))
WIN = roles.Hardware(os="windows", arch="x64", cpu_cores=8, gpu=roles.GPU_NONE)
real = select.CANDIDATES
clips = Path(tempfile.mkdtemp(prefix="vori-bench-clips-"))
import shutil  # noqa: E402

from vori.inference import budget  # noqa: E402

shutil.copy(budget.PROBE_SPEECH_PATH, clips / "probe.wav")


def bench_with(name):
    select.reset()
    select.CANDIDATES = {roles.STT: {WIN.target: (
        select.Candidate(name, name, package="benchfake"),)}}
    select._hardware = WIN
    try:
        return bench.run(clips, None)
    finally:
        select.CANDIDATES = real
        select.reset()


got = bench_with("proven")
check("a GPU backend that proves the work is on the GPU prints device gpu "
      "and its adapter", (got["device"], got["adapter"]) == ("gpu", "Fake GPU"),
      got)
got = bench_with("landed")
check("one whose sessions landed on the CPU prints 'unverified' and what it "
      "found", got["device"] == "unverified"
      and "CPUExecutionProvider" in got["device_check"], got)
got = bench_with("silent")
check("one with no way to prove it prints 'unverified'",
      got["device"] == "unverified", got)
check("...and the clip still ran", got["clips"][0]["text"] == "hello"
      and got["median_pass_s"] is not None)

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
