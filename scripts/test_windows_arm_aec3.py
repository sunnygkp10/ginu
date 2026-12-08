"""win_arm64's bundled AEC3: the build refuses without it, the runtime
degrades without it, and the self-test can tell a canceller from a fake.
Four things, all offline:

1. **The gate.** `runtime_tree.verify()` refuses a windows-arm64 tree that
   has no `vori.platform._apm._bundled`, *even with*
   `VORI_ALLOW_MISSING_APM=1` — that waiver was for a component that did
   not exist, and windows-arm64 now builds one. x64 and Linux keep the
   waiver until theirs is built. This is the check that goes red when the
   canceller is missing on a platform that should have it.
2. **The hand-over.** `place_bundled_apm` copies the built module into the
   tree where `_apm.BINDINGS` looks first, and refuses anything else.
3. **The fallback.** A canceller that fails to open closes the stream it
   was opened against and refuses with the reason; selection moves on
   rather than shipping a raw stream labelled `wasapi_apm`.
4. **The self-test** (`python -m vori.platform._apm.selftest`, which the ARM
   workflow runs on the built module and again in the installed bundle):
   exit 4 with nothing to load, exit 3 for a binding that passes the echo
   through or mutes the talker. When a real build is at hand
   (`VORI_AEC3_MODULE`, or `native/aec3/build*/_bundled*`), exit 0 on it.

Run:  python scripts/test_windows_arm_aec3.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import runtime_tree as rt  # noqa: E402
import test_windows_audio as twa  # noqa: E402  (the FakePortAudio room)

from vori.platform import _apm, select  # noqa: E402
from vori.platform.windows import audio as wa  # noqa: E402
from vori.platform.windows import audio_apm  # noqa: E402

ARM = rt.TARGETS["windows-arm64"]
WIN = rt.TARGETS["windows"]
LINUX = rt.TARGETS["linux"]
BUNDLED = "vori/platform/_apm/_bundled.pyd"
WORKFLOW = ROOT / ".github" / "workflows" / "windows-arm64.yml"

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def plant(root: Path, *rels: str) -> None:
    for rel in rels:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 64)


def windows_tree(td: str) -> tuple[Path, Path]:
    runtime = Path(td) / "runtime"
    site = runtime / "Lib" / "site-packages"
    plant(runtime, "python.exe")
    plant(site, "vori/__init__.py", "vori/platform/_apm/__init__.py")
    return runtime, site


def apm_problems(target, runtime: Path) -> list[str]:
    pin = rt.load_pin(target)
    return [p for p in rt.verify(target, pin, runtime)
            if "vori.platform._apm._bundled" in p]


# ---------------------------------------------------------------------------


def test_gate() -> None:
    print("1. windows-arm64 refuses a tree with no AEC3, waiver or not")
    saved = os.environ.get(rt.ALLOW_MISSING_APM)
    try:
        os.environ[rt.ALLOW_MISSING_APM] = "1"
        with tempfile.TemporaryDirectory() as td:
            runtime, site = windows_tree(td)
            problems = apm_problems(ARM, runtime)
            check("windows-arm64 with no _bundled is refused even with "
                  "VORI_ALLOW_MISSING_APM=1", bool(problems), str(problems))
            check("…and the refusal says the waiver does not apply and where "
                  "the module comes from",
                  bool(problems) and "does not apply to windows-arm64" in problems[0]
                  and "native/aec3" in problems[0], str(problems))
            check("x64 Windows keeps the test-build waiver (its AEC3 is not "
                  "built yet)", apm_problems(WIN, runtime) == [],
                  str(apm_problems(WIN, runtime)))
            plant(site, BUNDLED)
            check("windows-arm64 with _bundled.pyd in the tree passes the gate",
                  apm_problems(ARM, runtime) == [], str(apm_problems(ARM, runtime)))
        del os.environ[rt.ALLOW_MISSING_APM]
        with tempfile.TemporaryDirectory() as td:
            runtime, _ = windows_tree(td)
            check("without the waiver every Windows target refuses, as before",
                  bool(apm_problems(ARM, runtime)) and bool(apm_problems(WIN, runtime)))
    finally:
        if saved is None:
            os.environ.pop(rt.ALLOW_MISSING_APM, None)
        else:
            os.environ[rt.ALLOW_MISSING_APM] = saved
    check("only windows-arm64 has given up the waiver",
          [t.name for t in rt.TARGETS.values() if not t.apm_gap_allowed] == ["windows-arm64"])


def test_handover() -> None:
    print("2. place_bundled_apm puts the built module where BINDINGS looks first")
    said: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        _, site = windows_tree(td)
        built = Path(td) / "out" / "_bundled.pyd"
        plant(built.parent, built.name)
        check("unset is a no-op (verify is the one that refuses)",
              rt.place_bundled_apm(site, said.append, env={}) is None)
        dest = rt.place_bundled_apm(site, said.append, env={rt.APM_MODULE: str(built)})
        check("the module lands in vori/platform/_apm under its own name",
              dest == site / BUNDLED and dest.is_file(), str(dest))
        check("…and the build log says so", any("bundled AEC3" in s for s in said), str(said))
        plant(built.parent, "vori_aec3.dll")
        for bad, why in ((Path(td) / "nope.pyd", "a missing file"),
                         (built.parent / "vori_aec3.dll", "a file that is not _bundled")):
            try:
                rt.place_bundled_apm(site, said.append, env={rt.APM_MODULE: str(bad)})
                check(f"{why} is refused", False)
            except rt.TreeError as e:
                check(f"{why} is refused", rt.APM_MODULE in str(e), str(e))


def test_fallback() -> None:
    print("3. a canceller that fails to open closes its stream and refuses")
    saved = _apm.open

    def broken(rate, frame, noise_suppression=False):
        raise RuntimeError("AudioProcessingBuilder().Create() returned no processor")

    try:
        _apm.open = broken
        api, dev = twa.build(cls=audio_apm.wasapi_apm)
        try:
            dev.start()
            check("start() raises WasapiUnavailable", False)
        except wa.WasapiUnavailable as e:
            check("start() raises WasapiUnavailable, with the canceller's reason",
                  "did not open" in str(e) and "no processor" in str(e), str(e))
        except Exception as e:
            check("start() raises WasapiUnavailable", False, repr(e))
        check("…the stream it had opened is closed, not left running raw",
              len(api.streams) == 1 and api.streams[0].closed and not dev.alive)

        class Module:
            @staticmethod
            def build():
                dev = audio_apm.wasapi_apm(twa.FakePortAudio())
                dev.start()
                return dev

        cand = select.Candidate("wasapi_apm", "windows.audio_apm")
        built, why = select._build(Module, cand, "audio")
        check("the selector gets (None, reason) and moves on — no exception "
              "reaches boot", built is None and "did not open" in why, why)
    finally:
        _apm.open = saved


FAKE_PASSTHROUGH = '''
class AudioProcessingModule:
    def __init__(self, **kw): pass
    def set_stream_format(self, *a): pass
    def set_reverse_stream_format(self, *a): pass
    def set_stream_delay_ms(self, ms): pass
    def process_reverse_stream(self, b): return b
    def process_stream(self, b): return {body}
'''


def selftest(*args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run([sys.executable, "-m", "vori.platform._apm.selftest", *args],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=240)


def real_module() -> str | None:
    named = os.environ.get("VORI_AEC3_MODULE")
    if named:
        return named
    found = sorted((ROOT / "native" / "aec3").glob("build*/_bundled*"))
    found = [p for p in found if p.is_file() and p.suffix in (".pyd", ".so")]
    return str(found[0]) if found else None


def test_selftest() -> None:
    print("4. the AEC3 self-test tells a canceller from its absence and from fakes")
    r = selftest()
    check("nothing loadable: exit 4, naming what was tried",
          r.returncode == 4 and "vori.platform._apm._bundled" in r.stderr,
          f"{r.returncode} {r.stderr.strip()}")
    with tempfile.TemporaryDirectory() as td:
        for label, body in (("passes the echo straight through", "b"),
                            ("mutes everything", "bytes(len(b))")):
            fake = Path(td) / f"fake_{len(body)}.py"
            fake.write_text(FAKE_PASSTHROUGH.format(body=body), encoding="utf-8")
            r = selftest("--module", str(fake))
            check(f"a binding that {label}: exit 3, not a pass",
                  r.returncode == 3, f"{r.returncode} {r.stdout.strip()} {r.stderr.strip()}")
    path = real_module()
    if path is None:
        print("  skip  a real built AEC3: none at VORI_AEC3_MODULE or "
              "native/aec3/build*/ (build it: native/aec3/meson.build)")
        return
    r = selftest("--module", path)
    check(f"the real AEC3 build ({Path(path).name}) cancels: exit 0",
          r.returncode == 0, f"{r.returncode} {r.stdout.strip()} {r.stderr.strip()}")
    print(f"        {r.stdout.strip()}")


def test_workflow() -> None:
    print("5. the ARM workflow builds AEC3 and no longer waives it")
    text = WORKFLOW.read_text(encoding="utf-8")
    sets = [form for form in ("VORI_ALLOW_MISSING_APM:", "VORI_ALLOW_MISSING_APM=",
                              "$env:VORI_ALLOW_MISSING_APM")
            if form in text]
    check("windows-arm64.yml does not set VORI_ALLOW_MISSING_APM", not sets, str(sets))
    check("…it builds native/aec3 and hands the module to runtime_tree",
          "native/aec3" in text and "VORI_APM_MODULE" in text)
    check("…and the installed bundle runs the AEC3 self-test",
          "vori.platform._apm.selftest" in text)


def test_wrap_patch() -> None:
    print("6. the webrtc wrap carries the MSVC arm64 FPCR patch")
    sub = ROOT / "native" / "aec3" / "subprojects"
    wrap = (sub / "webrtc-audio-processing.wrap").read_text(encoding="utf-8")
    names = [ln.split("=", 1)[1].strip() for ln in wrap.splitlines()
             if ln.split("=", 1)[0].strip() == "diff_files"]
    patches = [n for f in names for n in f.split(",")]
    check("wrap lists a diff_files entry", bool(patches))
    for name in patches:
        path = sub / "packagefiles" / name.strip()
        check(f"…{name.strip()} exists", path.is_file())
    text = "".join((sub / "packagefiles" / n.strip()).read_text(encoding="utf-8")
                   for n in patches if (sub / "packagefiles" / n.strip()).is_file())
    check("…it swaps the GCC asm for _ReadStatusReg/_WriteStatusReg(ARM64_FPCR)",
          "denormal_disabler.cc" in text and "_ReadStatusReg(ARM64_FPCR)" in text
          and "_WriteStatusReg(ARM64_FPCR" in text and "defined(_M_ARM64)" in text)


def test_noise_suppression() -> None:
    print("7. the Windows path runs AEC3 noise suppression at moderate; a failed NS degrades")
    import types
    seen: list[dict] = []
    refuse_ns = {"on": False}

    class APM:
        def __init__(self, **kw):
            seen.append(kw)
            if kw.get("enable_ns") and refuse_ns["on"]:
                raise RuntimeError("ns would not initialise")
        def set_stream_format(self, *a): pass
        def set_reverse_stream_format(self, *a): pass
        def set_stream_delay_ms(self, ms): pass
        def process_reverse_stream(self, b): return b
        def process_stream(self, b): return b

    fake = types.ModuleType("fake_apm_ns")
    fake.AudioProcessingModule = APM
    sys.modules["fake_apm_ns"] = fake
    saved = _apm.BINDINGS
    _apm.BINDINGS = (_apm.Binding("fake_apm_ns", "BSD-3-Clause", "a recording fake"),)
    try:
        check("the chosen level is moderate", _apm.NS_LEVEL == "moderate")
        dev = audio_apm.wasapi_apm(twa.FakePortAudio())
        dev.start()
        try:
            check("wasapi_apm opens AEC3 with enable_ns=True",
                  bool(seen) and seen[-1].get("enable_ns") is True, str(seen))
            check("…and still no AGC and no VAD",
                  seen[-1].get("enable_agc") is False and seen[-1].get("enable_vad") is False)
        finally:
            dev.stop()
        seen.clear()
        _apm.open(16000, 160)
        check("the wrapper's default stays NS-off (Linux is not changed)",
              seen[-1].get("enable_ns") is False, str(seen))
        seen.clear()
        refuse_ns["on"] = True
        dev = audio_apm.wasapi_apm(twa.FakePortAudio())
        try:
            dev.start()
            check("NS failing to initialise: the canceller still opens, NS off",
                  [k.get("enable_ns") for k in seen] == [True, False], str(seen))
        except Exception as e:
            check("NS failing to initialise: the canceller still opens, NS off",
                  False, f"{type(e).__name__}: {e}")
        finally:
            dev.stop()
    finally:
        _apm.BINDINGS = saved
        sys.modules.pop("fake_apm_ns", None)
    src = (ROOT / "native" / "aec3" / "vori_aec3.cc").read_text(encoding="utf-8")
    check("the native binding pins the NS level to kModerate", "Level::kModerate" in src)


def main() -> int:
    test_gate()
    test_handover()
    test_fallback()
    test_selftest()
    test_workflow()
    test_wrap_patch()
    test_noise_suppression()
    print(f"\n{'all passed' if not FAILED else f'{FAILED} FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
