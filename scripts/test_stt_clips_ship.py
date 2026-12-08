#!/usr/bin/env python3
"""0.4.0: speech recognition died at startup because the wheel shipped
without vori/inference/fixtures/*.wav (the root .gitignore's `*.wav` made
hatchling leave them out) and `Ears._warm` re-raised the FileNotFoundError.

Each block below fails on the v0.4.0 code. Hermetic: no microphone, no audio
device, no model; the one wheel build has a timeout.

Run:  python scripts/test_stt_clips_ship.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import wave
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

CLIPS = ["vori/inference/fixtures/warmup-3s.wav",
         "vori/inference/fixtures/probe-speech.wav"]
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def test_gitignore_does_not_ignore_the_clips():
    print("the root .gitignore no longer drops the clips")
    for c in CLIPS:
        r = subprocess.run(["git", "check-ignore", "--no-index", "-q", c],
                           cwd=ROOT, timeout=30)
        check(f"{c} is not ignored", r.returncode == 1, f"rc={r.returncode}")


def test_pyproject_names_the_clips():
    print("pyproject names the clips as wheel artifacts")
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())
    arts = cfg["tool"]["hatch"]["build"]["targets"]["wheel"]["artifacts"]
    for c in CLIPS:
        check(f"{c} in artifacts", c in arts)


def test_one_guard_covers_every_runtime_data_file():
    print("runtime_tree's one guard: every tracked non-.py file under vori/")
    import runtime_tree as rt
    files = rt.runtime_data_files(ROOT)
    for c in CLIPS + ["vori/mel_filters_80.npz", "vori/manifest/schema.json"]:
        check(f"{c} is required", c in files)
    check("the deliberately excluded internal docs are not required",
          "vori/docs_seed/vision.md" not in files)
    have = set(files) - {CLIPS[0]}
    check("a set lacking one clip is reported", rt.missing_runtime_data(ROOT, have) == [CLIPS[0]])
    check("a predicate works too", rt.missing_runtime_data(ROOT, lambda f: True) == [])


def test_built_wheel_carries_the_clips_and_guard_trips():
    print("a real wheel build carries both clips; the guard trips on a copy without one")
    import runtime_tree as rt
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "dist"
        r = subprocess.run(["uv", "build", "--wheel", "-o", str(out)], cwd=ROOT,
                           capture_output=True, text=True, timeout=300)
        wheels = list(out.glob("*.whl"))
        check("wheel built", r.returncode == 0 and len(wheels) == 1, r.stderr[-300:])
        if not wheels:
            return
        names = set(zipfile.ZipFile(wheels[0]).namelist())
        for c in CLIPS:
            check(f"{c} is in the wheel", c in names)
        try:
            rt.check_wheel(ROOT, wheels[0])
            ok = True
        except rt.TreeError as e:
            ok = False
            print("   ", e)
        check("guard passes the real wheel", ok)
        cut = Path(tmp) / "cut.whl"
        with zipfile.ZipFile(wheels[0]) as src, zipfile.ZipFile(cut, "w") as dst:
            for i in src.infolist():
                if i.filename != CLIPS[1]:
                    dst.writestr(i, src.read(i.filename))
        try:
            rt.check_wheel(ROOT, cut)
            raised = ""
        except rt.TreeError as e:
            raised = str(e)
        check("guard fails a wheel missing probe-speech.wav, naming it", CLIPS[1] in raised, raised)


class _Sel:
    absent = False

    def __init__(self, backend):
        self.backend = backend


class _Stt:
    id = "fake"

    def transcribe(self, audio, prompt):
        return ""


def test_missing_warmup_clip_does_not_kill_the_ears():
    print("Ears._warm with a missing or unreadable warm-up clip")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.ears import Ears
        from vori.inference import budget, roles
        e = Ears(on_utterance=lambda u: None)
        real = wave.open
        bad = Path(tmp) / "truncated.wav"
        bad.write_bytes(b"RIFF\x00\x00")
        cases = {
            "missing": lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("gone")),
            "truncated": lambda *a, **k: real(str(bad), "rb"),
        }
        for accelerated in (False, True):
            real_acc = roles.is_accelerated
            roles.is_accelerated = lambda b, v=accelerated: v
            try:
                for label, opener in cases.items():
                    wave.open = opener
                    try:
                        cad = e._warm({roles.STT: _Sel(_Stt())})
                        err = None
                    except BaseException as x:  # noqa: BLE001
                        cad, err = None, x
                    finally:
                        wave.open = real
                    check(f"{label} clip, accelerated={accelerated}: skipped, default cadence",
                          err is None and cad is not None and cad.pass_s is None, repr(err))
            finally:
                roles.is_accelerated = real_acc
        # a real load failure keeps its behaviour
        real_warm = budget.warm
        try:
            def boom(sel, **k):
                raise OSError("VCRUNTIME140_1.dll was not found")
            budget.warm = boom
            try:
                e._warm({})
                raised = False
            except OSError:
                raised = True
            check("a model-load OSError still propagates", raised)
        finally:
            budget.warm = real_warm
        os.environ.pop("VORI_HOME", None)


def test_missing_warmup_clip_says_so_at_quiet():
    print("Ears._warm names a missing warm-up clip in a QUIET warning")
    from vori import ui
    from vori.ears import CFG, Ears
    from vori.inference import roles
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        e = Ears(on_utterance=lambda u: None)
        real_open, real_event, real_acc = wave.open, ui.event, roles.is_accelerated
        real_debug = CFG.DEBUG
        CFG.DEBUG = False  # the old fallback only spoke up under DEBUG
        try:
            for accelerated in (False, True):
                seen = []
                roles.is_accelerated = lambda b, v=accelerated: v
                ui.event = lambda kind, text, level=1, *a, **k: seen.append((text, level))
                wave.open = lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("gone"))
                e._warm({roles.STT: _Sel(_Stt())})
                warned = [t for t, lv in seen if lv == ui.QUIET and "warm-up skipped, clip unavailable" in t]
                check(f"accelerated={accelerated}: a QUIET 'warm-up skipped' notice, naming the cause",
                      len(warned) == 1 and "warmup-3s.wav" in warned[0], repr(seen))
        finally:
            wave.open, ui.event, roles.is_accelerated = real_open, real_event, real_acc
            CFG.DEBUG = real_debug
            os.environ.pop("VORI_HOME", None)


def test_probe_degrades_on_a_missing_clip():
    print("_accel_probe with probe-speech.wav missing")
    from vori.inference import budget
    from vori.inference.backends import _accel_probe as ap
    real_path = budget.PROBE_SPEECH_PATH
    budget.PROBE_SPEECH_PATH = str(ROOT / "no-such-dir" / "probe-speech.wav")
    ap.STEPS["fake"] = {"decode": lambda argv: budget.load_clip(budget.PROBE_SPEECH_PATH) and {}}
    try:
        out = ap.run(["fake", "decode"])
    finally:
        budget.PROBE_SPEECH_PATH = real_path
        del ap.STEPS["fake"]
    check("a verdict, not a crash", out.get("ok") is False and "unavailable" in out["why"], repr(out))
    check("transient, so it is retried and not cached as a GPU rejection", out.get("transient") is True)
    check("both real probe steps read the clip through load_clip",
          "budget.load_fixture_audio(budget.PROBE_SPEECH_PATH)" not in
          (ROOT / "vori/inference/backends/_accel_probe.py").read_text())


def main() -> int:
    test_gitignore_does_not_ignore_the_clips()
    test_pyproject_names_the_clips()
    test_one_guard_covers_every_runtime_data_file()
    test_missing_warmup_clip_does_not_kill_the_ears()
    test_missing_warmup_clip_says_so_at_quiet()
    test_probe_degrades_on_a_missing_clip()
    test_built_wheel_carries_the_clips_and_guard_trips()
    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all passed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
