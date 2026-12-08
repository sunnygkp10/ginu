#!/usr/bin/env python3
"""GPU speech's files on Linux x64, and their gate. Linux plan L29.

    python scripts/test_weights_cuda_gate.py

The cuBLAS libraries (and ct2's turbo weights, on a machine that dropped
to `small`) are offered only on Linux x64, with faster-whisper installed,
after the CUDA driver check (stage A) has passed. They are never part of the
start-up prefetch the ears wait on: `prefetch_optional()` fetches them in
the background and the next start uses them.

Nothing touches the real network: a small fake wheel is served on loopback
through `weights_testkit.loopback_urls`. Every failure is proved to leave
the CPU serving (no exception, a line, retried next start).
"""
from __future__ import annotations

import importlib.util
import io
import os
import pathlib
import re
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import weights_testkit as kit  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: object = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"  — {detail}" if detail != "" and not ok else ""))
    if not ok:
        FAILS.append(what)


def fresh_home() -> pathlib.Path:
    home = pathlib.Path(tempfile.mkdtemp(prefix="vori-test-cuda-gate-"))
    os.environ["VORI_HOME"] = str(home)
    return home


fresh_home()
from vori import capability  # noqa: E402
from vori.inference import tier, weights  # noqa: E402
from vori.inference.backends import _accel  # noqa: E402
from vori.storage import paths  # noqa: E402

REAL_WHEEL = dict(weights._CUDA_LIBS_WHEEL)


@contextmanager
def on_target(target: str, *, faster_whisper: bool = True):
    real = importlib.util.find_spec

    def fake(name, *a, **kw):
        if name == "faster_whisper":
            return object() if faster_whisper else None
        if name == "transformers":
            return None
        return real(name, *a, **kw)

    with mock.patch.object(capability, "target_key", lambda *a, **k: target), \
            mock.patch("importlib.util.find_spec", side_effect=fake):
        yield


def driver_verdict(ok: bool) -> None:
    _accel.record(_accel.cache_key("cuda", "driver"),
                  _accel.Verdict(ok=ok, stage="cuda-driver", provider="cuda",
                                 why="" if ok else "no NVIDIA driver"))


def backends(rows) -> set:
    return {(r["role"], r["backend"]) for r in rows}


# ---------------------------------------------------------------------------
print("\n\033[1mthe gate\033[0m")
fresh_home()
driver_verdict(True)
for t in ("darwin-arm64", "linux-arm64", "windows-x64"):
    with on_target(t):
        check(weights._optional_weights() == [],
              f"{t}, with an ok driver verdict lying on disk: no rows")
fresh_home()
with on_target("linux-x64"):
    check(weights._optional_weights() == [], "linux-x64, no driver verdict: no rows")
    driver_verdict(False)
    check(weights._optional_weights() == [], "linux-x64, a failed driver "
          "verdict: no rows")
    driver_verdict(True)
    rows = weights._optional_weights()
    check(backends(rows) == {("accel", "cuda12")}, "linux-x64, driver ok, CPU "
          "tier turbo: the cuBLAS row alone", backends(rows))
with on_target("linux-x64", faster_whisper=False):
    check(weights._optional_weights() == [], "no faster-whisper: no rows")

w = REAL_WHEEL
check(re.fullmatch(r"[0-9a-f]{64}", w["sha256"]) is not None and w["size"] > 0
      and w["version"] in w["url"] and w["url"].startswith(
          "https://files.pythonhosted.org/"),
      "the wheel is pinned: version in the URL, a 64-char sha256 and a size")
check(set(map(weights._unpacked_name, w["members"]))
      >= set(weights.CUDA_LIBS) | {"License.txt"},
      "it unpacks both cuBLAS libraries and NVIDIA's licence beside them")
check(all(not k.startswith("nvidia/cudnn") for k in w["members"]),
      "no cuDNN: the shipped ctranslate2 does not reference it")
check(str(weights.cuda_libs_dir()).endswith(os.path.join("models", "accel",
                                                         "cuda12")),
      "they land in ~/.vori/models/accel/cuda12/")

with on_target("linux-x64"):
    tier._persist(tier.TierState(tier="small", reason=tier.REASON_MEASURED,
                                 target="linux-x64", accelerated=False,
                                 measured_s=3.0, measured_at=1.0,
                                 trigger=tier.TRIGGER_FIRST_BOOT, backend="ct2",
                                 measured_tier="turbo"))
    rows = weights._optional_weights()
    turbo = [r for r in rows if r["backend"] == "ct2"]
    check(backends(rows) == {("accel", "cuda12"), ("stt", "ct2")}
          and {r["tier"] for r in turbo} == {"turbo"}
          and len(turbo) == len(weights._CT2_FILES["turbo"]),
          "a machine that dropped to small on its CPU is also offered turbo")
    req = weights._resolved_weights(include_fallback=True)
    check(not any(r.get("optional") for r in req)
          and {r["tier"] for r in req if r["backend"] == "ct2"} == {"small"},
          "none of it is in the start-up prefetch the ears wait on",
          [(r["backend"], r["tier"]) for r in req])
    check(weights.total_bytes(include_fallback=True) == sum(
        r["size"] for r in req if not weights._file_present(r)),
          "...nor in the bytes the start-up screen says it owes")

    notes = []
    with mock.patch.object(weights, "_note", lambda n, t: notes.append(t)), \
            mock.patch.object(weights.shutil, "disk_usage",
                              lambda p: mock.Mock(free=2 * 10**9)):
        low = weights._optional_weights()
    check(low == [] and len(notes) == 1 and "GB free" in notes[0]
          and "stays on the CPU" in notes[0],
          "low disk space: no rows, one logged reason", notes)

# ---------------------------------------------------------------------------
print("\n\033[1mfetching it, on loopback\033[0m")


def fake_wheel(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


LIBS = {"nvidia/cublas/lib/libcublasLt.so.12": kit.body(40_000, 1),
        "nvidia/cublas/lib/libcublas.so.12": kit.body(9_000, 2),
        "nvidia_cublas_cu12-12.9.2.10.dist-info/licenses/License.txt":
            b"End User License Agreement\n"}
WHEEL = fake_wheel(LIBS)
PATH = "/packages/fake/nvidia_cublas_cu12-12.9.2.10-py3-none-manylinux_2_27_x86_64.whl"


def use_wheel(data: bytes, members=None) -> None:
    weights._CUDA_LIBS_WHEEL.update(
        url=f"https://files.pythonhosted.org{PATH}", size=len(data),
        sha256=kit.sha(data),
        members={k: len(v) for k, v in (members or LIBS).items()})


def run(bodies, data=WHEEL):
    use_wheel(data)
    with kit.serving(bodies) as (base, state), \
            kit.loopback_urls(weights, int(base.rsplit(":", 1)[1]),
                              host="files.pythonhosted.org"), \
            on_target("linux-x64"):
        errors = weights.prefetch_optional()
    return errors, state


def setup():
    global d, part
    fresh_home()
    with on_target("linux-x64"):
        driver_verdict(True)
    d = weights.cuda_libs_dir()
    part = weights._part_path(d / PATH.rsplit("/", 1)[-1])


setup()
errors, state = run({PATH: WHEEL})
check(errors == [] and weights.cuda_libs_present()
      and (d / "libcublas.so.12").read_bytes() == LIBS[
          "nvidia/cublas/lib/libcublas.so.12"]
      and (d / "License.txt").is_file(),
      "the wheel is fetched, checked and its libraries unpacked", errors)
check(not any(p.suffix == ".whl" or p.name.endswith(".part")
              for p in d.iterdir()),
      "...and the wheel itself is deleted", sorted(p.name for p in d.iterdir()))
check(not weights.state_path().exists(),
      "...without touching the start-up download-state file")
n = len(state.requests)
errors, state = run({PATH: WHEEL})
check(errors == [] and len(state.requests) == 0,
      "a second start fetches nothing", (errors, len(state.requests)))

setup()
errors, state = run({})
check(len(errors) == 1 and "404" in errors[0] and not weights.cuda_libs_present(),
      "download fails (404): one error line, nothing raised, no libraries; "
      "the CPU keeps serving", errors)
errors, _ = run({PATH: WHEEL})
check(errors == [] and weights.cuda_libs_present(),
      "...and the next start fetches it")

setup()
errors, _ = run({PATH: WHEEL[:-1] + b"X"}, data=WHEEL)
check(len(errors) == 1 and "sha256 mismatch" in errors[0]
      and not part.exists() and not weights.cuda_libs_present(),
      "a hash mismatch deletes the file", errors)

setup()
# An interrupted download: a .part left by an earlier start is resumed.
use_wheel(WHEEL)
d.mkdir(parents=True, exist_ok=True)
part.write_bytes(WHEEL[:5000])
errors, state = run({PATH: WHEEL})
check(errors == [] and weights.cuda_libs_present()
      and state.requests and state.requests[0]["start"] == 5000,
      "an interrupted download resumes from its .part next start",
      [r["start"] for r in state.requests])

setup()
bad = b"not a zip file at all" * 100
use_wheel(bad)
errors, _ = run({PATH: bad}, data=bad)
check(len(errors) == 1 and "could not unpack" in errors[0]
      and not weights.cuda_libs_present()
      and (not d.exists() or not any(d.iterdir())),
      "a wheel that will not unpack: one error, nothing left behind", errors)

setup()
use_wheel(WHEEL)
with mock.patch.object(weights.shutil, "copyfileobj",
                       side_effect=OSError(28, "No space left on device")):
    errors, _ = run({PATH: WHEEL})
check(len(errors) == 1 and "No space left" in errors[0]
      and not weights.cuda_libs_present()
      and not [p for p in d.iterdir() if not p.name.startswith(".")],
      "the disk fills while unpacking: partial files removed, one error",
      (errors, sorted(p.name for p in d.iterdir())))

setup()
with on_target("linux-x64"):
    driver_verdict(False)
errors, state = run({PATH: WHEEL})
check(errors == [] and len(state.requests) == 0,
      "no stage-A pass: prefetch_optional fetches nothing")

weights._CUDA_LIBS_WHEEL.clear()
weights._CUDA_LIBS_WHEEL.update(REAL_WHEEL)

# ---------------------------------------------------------------------------
print("\n\033[1mthe session starts it after the ears, off their path\033[0m")
src = (ROOT / "vori" / "session.py").read_text()
load = src[src.index("self.ears.load(accel_stage=_accel_stage)"):][:200]
check("self._start_optional_prefetch()" in load,
      "_load_ears starts the optional fetch right after Ears.load()")
body = src[src.index("def _start_optional_prefetch"):][:1500]
check("threading.Thread(" in body and "daemon=True" in body
      and "except Exception" in body,
      "...on a daemon thread that never raises")

print()
if FAILS:
    print(f"\033[31m{len(FAILS)} failed\033[0m")
    sys.exit(1)
print("\033[32mall passed\033[0m")
