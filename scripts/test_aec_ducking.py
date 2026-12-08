#!/usr/bin/env python3
"""The Mac AEC helper stops VoiceProcessingIO ducking every other app.
With voice processing on and ducking unconfigured, macOS ducks all other
audio for as long as `native/aec_io` runs — YouTube played very quietly and
came back the instant vori exited. The fix turns other-audio
ducking down to min before the unit is initialised. Four parts:

  1. Source: the live path calls `disableOtherAudioDucking(input.audioUnit…)`
     after `setVoiceProcessingEnabled(true)` and before `engine.prepare()`.
     Order matters — before VP is enabled the unit is rebuilt and the setting
     lost; after prepare the unit is already initialised.
  2. Source: the config asks for advanced ducking OFF and level MIN (10).
  3. Behaviour (macOS with swiftc only): compile the helper to a temp dir and
     run `--check-ducking`, which applies that same config to a bare,
     never-initialised VPIO unit and reads it back. Proves the OS accepts and
     keeps the setting. It never opens the mic or starts audio.
  4. The `ducking:` line reaches the session log outside DEBUG.

NOT covered: that the running engine keeps the setting after initialisation
(the helper logs `ducking: stage=running …` for that), and that `.min`
actually leaves other apps at full volume — that needs ears or a meter.

Run:  python scripts/test_aec_ducking.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VORI_HOME", os.path.join(
    tempfile.mkdtemp(prefix="vori-aecducking-"), "home"))

SRC = os.path.join(ROOT, "native", "aec_io.swift")

PASS, FAIL, SKIP = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m", "\033[33mskip\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def _code() -> str:
    """The helper's source with comments stripped, so a call that survives
    only in a comment does not count."""
    with open(SRC, encoding="utf-8") as f:
        text = f.read()
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(re.sub(r"//.*$", "", ln) for ln in text.splitlines())


def part_live_path_order() -> None:
    code = _code()
    vp = code.find("output.setVoiceProcessingEnabled(true)")
    call = re.search(r"\bdisableOtherAudioDucking\(\s*input\.audioUnit\b", code)
    prepare = code.find("engine.prepare()")
    check("the live path calls disableOtherAudioDucking on the VPIO unit",
          call is not None)
    if call is None:
        return
    check("...after voice processing is enabled on both nodes",
          0 <= vp < call.start(), f"vp at {vp}, call at {call.start()}")
    check("...and before engine.prepare() initialises the unit",
          0 <= call.start() < prepare, f"call at {call.start()}, prepare at {prepare}")


def part_config_values() -> None:
    code = _code()
    body = re.search(r"func otherAudioDuckingConfig\(\)[^{]*\{(.*?)\n\}", code, re.S)
    check("a single config builder exists", body is not None)
    if body is None:
        return
    b = body.group(1)
    check("...advanced ducking is off",
          re.search(r"mEnableAdvancedDucking:\s*false", b) is not None, b.strip())
    level = re.search(r"\blet DUCKING_LEVEL_MIN: UInt32 = (\d+)", code)
    check("...level is kAUVoiceIOOtherAudioDuckingLevelMin (10)",
          level is not None and level.group(1) == "10"
          and "DUCKING_LEVEL_MIN" in b, b.strip())
    check("the property set is OtherAudioDuckingConfiguration",
          "kAUVoiceIOProperty_OtherAudioDuckingConfiguration" in code)


def part_os_accepts_it() -> None:
    if sys.platform != "darwin" or shutil.which("swiftc") is None:
        print(f"{SKIP}  --check-ducking (needs macOS with swiftc)")
        return
    with tempfile.TemporaryDirectory(prefix="aecduck-") as tmp:
        binary = os.path.join(tmp, "aec_io")
        built = subprocess.run(["swiftc", "-O", SRC, "-o", binary],
                               capture_output=True, text=True)
        check("helper compiles", built.returncode == 0, built.stderr[-800:])
        if built.returncode != 0:
            return
        run = subprocess.run([binary, "--check-ducking"],
                             capture_output=True, text=True, timeout=30)
        line = next((ln for ln in run.stderr.splitlines() if "ducking:" in ln), "")
        check("--check-ducking exits 0", run.returncode == 0, run.stderr.strip())
        check("...the set returned noErr", " status=0 " in line, line)
        check("...and the unit reads back advanced=0 level=10",
              "readback_status=0" in line and "advanced=0" in line
              and line.rstrip().endswith("level=10"), line)


def part_line_is_published() -> None:
    from vori import ui
    from vori.platform.darwin.audio import coreaudio_vpio

    class _Proc:
        stderr = [b"[aec_io] ducking: stage=running readback_status=0 advanced=0 level=10\n"]

    helper = coreaudio_vpio.__new__(coreaudio_vpio)
    helper._stderr_lines = []
    with mock.patch.object(ui, "event") as ev:
        helper._read_stderr_lines(_Proc())
    published = [c for c in ev.call_args_list
                 if "ducking:" in c.args[1] and c.args[2] == ui.QUIET]
    check("the ducking line is published at QUIET (outside DEBUG)",
          len(published) == 1, str(ev.call_args_list))


def main() -> int:
    part_live_path_order()
    part_config_values()
    part_os_accepts_it()
    part_line_is_published()
    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
