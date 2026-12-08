#!/usr/bin/env python3
"""Windows field bug, found on a real Surface (winengine).

An install script's `taskkill /IM vori-desktop.exe` killed only the window;
nothing tied the bundled `runtime\\python.exe` engine's life to it, so it kept
running, held the runtime tree's DLLs/.pyd files locked, and a silent (`/S`)
NSIS install could not replace them. The new window then attached to that
stale engine (`supervisor.rs`'s `attach_or_spawn` answers to *any* process on
port 8765) instead of the one it just installed.

Two fixes landed for this:

  1. `vori-desktop/src-tauri/src/supervisor.rs` ties the engine's life to
     this process's own, per platform (`assign_kill_on_close_job` on
     Windows, `linux_spawn` on Linux, `spawn_parent_death_reaper` on macOS)
     — proven by `cargo test` in that crate, not here.
  2. `vori-desktop/src-tauri/nsis/uninstall-hooks.nsh`'s `NSIS_HOOK_PREINSTALL`
     macro, which this file checks: a defence for everything already
     installed when fix 1 ships (an old build has no way to retroactively
     gain it), and for a person killing vori by hand moments before running
     the installer.

Same confidence split as `test_uninstall_cleanup.py`: what a Mac can prove
(the hook is wired, the macro exists, its NSIS is syntactically valid) versus
what only a Windows box can (the PowerShell actually runs, actually stops
the right processes, and actually unblocks the file copy that follows).

Run:  python scripts/test_preinstall_stop.py
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILS: list[str] = []
TOTAL = 0


def check(ok: bool, what: str, detail: str = "") -> None:
    global TOTAL
    TOTAL += 1
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mpreinstall-stop: the NSIS pre-install hook\033[0m\n")

    tauri_root = ROOT / "vori-desktop" / "src-tauri"
    conf = (tauri_root / "tauri.windows.conf.json").read_text(encoding="utf-8")
    check('"installerHooks": "nsis/uninstall-hooks.nsh"' in conf,
          "tauri.windows.conf.json wires installerHooks to the hook file")

    hook_path = tauri_root / "nsis" / "uninstall-hooks.nsh"
    check(hook_path.is_file(), "the referenced hook file exists on disk")
    hook = hook_path.read_text(encoding="utf-8")

    macro_match = re.search(
        r"!macro NSIS_HOOK_PREINSTALL(.*?)!macroend", hook, re.S)
    check(macro_match is not None,
          "the file defines the NSIS_HOOK_PREINSTALL macro tauri-utils "
          "documents (\"runs before copying files\")")
    body = macro_match.group(1) if macro_match else ""

    # The general property, not two hard-coded names: the task this hook
    # exists for is "stop vori-desktop.exe AND runtime\python.exe AND
    # anything else under $INSTDIR" — a filter that hard-coded those two
    # image names would already be wrong for a third exe added later, and
    # dangerously wrong the other way for "python.exe": every unrelated
    # Python process on the machine is also named that, and a bare
    # image-name kill would end all of them, not just vori's own. So the
    # match has to be a PATH prefix under $INSTDIR, which vori-desktop.exe
    # and runtime\python.exe both satisfy by construction, along with
    # anything else vori ever puts under its own install directory.
    check('SetEnvironmentVariable(t "VORI_INSTDIR", t "$INSTDIR")' in body,
          "$INSTDIR is handed to the stop logic through an environment "
          "variable, not interpolated into a command string a space or "
          "quote in the path could break")
    check(bool(re.search(r'\.Path\.StartsWith\(\$env:VORI_INSTDIR', body)),
          "the running-process check matches by executable PATH under "
          "$INSTDIR, not by a bare image name — a name filter on "
          "\"python.exe\" would end every unrelated Python process on the "
          "machine, not just vori's own")
    check(body.count('Stop-Process') >= 1,
          "the hook actually stops the matched processes (Stop-Process), "
          "not just detects them")
    check('-Force' in body,
          "the stop is forced — a graceful close has no one left to ask "
          "once the installer is mid-copy")

    # Interactive vs silent (§ the task this closes: "ask-then-kill for
    # interactive, forced for silent").
    check('IfSilent' in body,
          "the hook branches on silent vs interactive install")
    check(bool(re.search(r'MessageBox\s+MB_OKCANCEL', body)),
          "the interactive path asks with an OK/Cancel dialog rather than "
          "killing vori with no warning")
    check(bool(re.search(r'Abort\s+"', body)),
          "declining the interactive prompt aborts the install rather than "
          "silently proceeding against a locked file")

    ask_pos = body.find('vori_preinst_check:')
    force_pos = body.find('vori_preinst_force:')
    check(ask_pos != -1 and force_pos != -1 and ask_pos < force_pos,
          "the check-and-ask branch is defined before the force branch it "
          "falls through to on IDOK")

    # A silent install must never block on a dialog nobody can answer.
    silent_lead_in = body[:body.find('vori_preinst_force:', 0)]
    check('IfSilent vori_preinst_force' in body,
          "a silent (/S) install goes straight to the force branch, never "
          "through the interactive MessageBox")

    check('Start-Sleep' in body,
          "the hook gives the OS a moment to release file handles after "
          "stopping a process, before NSIS starts copying")

    # Doesn't collide with the uninstall macro already in this file, and
    # both are still present.
    check('!macro NSIS_HOOK_POSTUNINSTALL' in hook,
          "the existing uninstall-cleanup macro is untouched by this change")

    # Compile-check for real wherever the compiler is here — text
    # assertions alone already missed the difference between "syntactically
    # plausible" and "makensis will actually accept this" once before
    # (test_uninstall_cleanup.py's own history).
    makensis = shutil.which("makensis")
    if makensis:
        stub = ('Unicode true\nOutFile "probe.exe"\n'
                f'!include "{hook_path}"\n'
                'Section\n  !insertmacro NSIS_HOOK_PREINSTALL\n'
                '  WriteUninstaller "$INSTDIR\\u.exe"\nSectionEnd\n'
                'Section Uninstall\nSectionEnd\n')
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "probe.nsi").write_text(stub)
            done = subprocess.run([makensis, "-V1", "probe.nsi"], cwd=tmp,
                                  capture_output=True, text=True)
        check(done.returncode == 0,
              "makensis compiles the hook inside a stub install section",
              done.stdout + done.stderr)
    else:
        print("  (makensis not found — the hook was NOT compile-checked)")

    print(f"\n  {TOTAL - len(FAILS)}/{TOTAL} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")

    if not FAILS:
        print("  NOT provable here, only on a real Windows box:")
        print("    1. Install vori. Start it so the engine is running.")
        print("       Run the installer again (or an update) while it's")
        print("       live — interactively: a dialog should appear and")
        print("       offer to close it; OK should let the install")
        print("       proceed and leave neither vori-desktop.exe nor")
        print("       runtime\\python.exe running under the old $INSTDIR.")
        print("    2. Same, with the installer run `/S`: no dialog, both")
        print("       processes gone, install succeeds without a file-in-")
        print("       use error.")
        print("    3. With vori NOT running, both paths install cleanly")
        print("       and neither hangs waiting on a process that was")
        print("       never there.\n")

    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
