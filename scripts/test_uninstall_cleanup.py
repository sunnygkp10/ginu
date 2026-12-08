#!/usr/bin/env python3
"""Windows uninstall leaves data behind (uninstclean, proven).

A clean-box Windows uninstall test found three things a ticked "delete
application data" checkbox did not remove: `%LOCALAPPDATA%\\vori`'s
run-time `__pycache__` residue (NSIS only ever removes files *it*
installed), `%USERPROFILE%\\.vori` (vori's own home — vault, logs, state,
models), and `hexgrad/Kokoro-82M`'s weights, which land in the OS-shared
`~/.cache/huggingface/hub` instead of vori's own models tree.
This proves the piece that can be proven without a real Windows box
(not available here — see the module docstring in
`vori-desktop/src-tauri/nsis/uninstall-hooks.nsh` for exactly what that
means for confidence in the hook, and the bottom of this file's output for
what stays unverified). A stock NSIS compiler (`makensis`, `brew install
makensis`) *is* available on this machine as of uninstguard
and is run below, when present, to compile-check the hook body in isolation — proving
the macro is syntactically valid NSIS and every label/jump resolves — but
not to execute the resulting installer, since that still needs Windows or
Wine (neither present here) to observe real file-system effects.

Kokoro's weights are NOT handled here. A lazy `HF_HUB_CACHE` redirect was
tried and pulled before merge: set inside Kokoro's load, it moved the
cache out from under smart-turn's `local_files_only` lookup and
Whisper's repo-id fetch in the same process.
  `vori-desktop/src-tauri/nsis/uninstall-hooks.nsh`'s text (uninstguard): the
  install-directory delete only recurses when
     `$INSTDIR`'s leaf name is vori's own product folder — a user who
     pointed the installer at a parent folder (`C:\\`, `C:\\Program Files`,
     their profile) gets a bounded, non-destructive fallback instead. The
     vori-home delete is reachable only through an explicit `IDYES` answer
     to a MessageBox naming what it deletes in plain language, defaulting
     to the "No" (keep the data) button — and that prompt is never even
     offered when the resolved home path is empty, is `$PROFILE` itself, or
     is a bare drive root.

Run:  python scripts/test_uninstall_cleanup.py
"""
from __future__ import annotations

import os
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
    print("\n\033[1muninstall-clean: the NSIS uninstall hook\033[0m\n")

    # The Kokoro HF-cache redirect was pulled before merge: set lazily, it
    # moved HF_HUB_CACHE under smart-turn's local_files_only lookup and
    # Whisper's repo-id fetch. Its replacement is queued as its own task.
    print("1. vori-desktop/src-tauri: the NSIS uninstall hook")
    tauri_root = ROOT / "vori-desktop" / "src-tauri"
    conf = (tauri_root / "tauri.windows.conf.json").read_text(encoding="utf-8")
    check('"installerHooks": "nsis/uninstall-hooks.nsh"' in conf,
          "tauri.windows.conf.json wires installerHooks to the hook file")

    hook_path = tauri_root / "nsis" / "uninstall-hooks.nsh"
    check(hook_path.is_file(),
          "the referenced hook file exists on disk")
    hook = hook_path.read_text(encoding="utf-8")

    macro_match = re.search(
        r"!macro NSIS_HOOK_POSTUNINSTALL(.*?)!macroend", hook, re.S)
    check(macro_match is not None,
          "the file defines exactly the NSIS_HOOK_POSTUNINSTALL macro "
          "tauri-utils documents")
    body = macro_match.group(1) if macro_match else ""

    import json
    product_name = json.loads(
        (tauri_root / "tauri.conf.json").read_text(encoding="utf-8")
    )["productName"]

    # Guard 1 — $INSTDIR is only ever recursively deleted when its leaf
    # name is vori's own product folder; a user who pointed the installer
    # at a parent folder (C:\, C:\Program Files, their profile) must not
    # get RMDir /r over everything else living there.
    check(bool(re.search(
        rf'StrCmp\s+\$R3\s+"{re.escape(product_name)}"\s+\S+\s+\S+', body)),
        "the extracted leaf name of $INSTDIR is compared, with both an "
        f"equal and a not-equal branch, against productName {product_name!r} "
        "read live from tauri.conf.json (StrCmp is case-insensitive)")

    ours_match = re.search(
        r'vori_uninst_instdir_is_ours:(.*?)vori_uninst_instdir_not_ours:',
        body, re.S)
    ours_body = ours_match.group(1) if ours_match else ""
    check(bool(re.search(r'RMDir\s*/r\s*"\$INSTDIR"', ours_body)),
          "the leaf-matches-\"vori\" branch is the one that recursively "
          "deletes $INSTDIR")

    not_ours_match = re.search(
        r'vori_uninst_instdir_not_ours:(.*?)vori_uninst_instdir_done:',
        body, re.S)
    not_ours_body = not_ours_match.group(1) if not_ours_match else ""
    check(bool(re.search(r'RMDir\s*/r\s*"\$INSTDIR\\resources\\runtime"',
                          not_ours_body)),
          "a non-matching leaf recurses only into the known bundled-"
          "runtime subtree (resources\\runtime), never all of $INSTDIR")
    check('RMDir /r "$INSTDIR"' not in not_ours_body
          and bool(re.search(r'RMDir\s+"\$INSTDIR"', not_ours_body)),
          "and finishes with a plain, non-recursive RMDir on $INSTDIR "
          "itself, which only succeeds if that already left it empty")

    check('ReadEnvStr $0 "VORI_HOME"' in body,
          "VORI_HOME is honoured, the same override paths.py::home() reads")
    check('$PROFILE\\.vori' in body,
          "the default falls back to %USERPROFILE%\\.vori, matching "
          "paths.py::home()'s own default")

    # Guard 2 — the delete-vori's-data prompt is never even offered when
    # the resolved home path is empty, is $PROFILE itself (VORI_HOME
    # pointed at the whole profile), or is a bare drive root like "C:\".
    prompt_pos = body.find("vori_uninst_home_prompt:")
    guard2_body = body[:prompt_pos] if prompt_pos != -1 else body
    check(bool(re.search(r'StrCmp\s+\$0\s+""\s+vori_uninst_skip_home',
                          guard2_body)),
          "an empty resolved home path skips the prompt entirely, before "
          "any MessageBox")
    check(bool(re.search(r'StrCmp\s+\$0\s+"\$PROFILE"\s+vori_uninst_skip_home',
                          guard2_body)),
          "a home path equal to $PROFILE skips the prompt entirely, "
          "before any MessageBox")
    check(bool(re.search(r'StrLen\s+\$R4\s+\$0', guard2_body))
          and bool(re.search(r'StrCmp\s+\$R6\s+"\\"\s+vori_uninst_skip_home',
                              guard2_body)),
          "a bare drive root (3 characters, colon then backslash) skips "
          "the prompt entirely, before any MessageBox")
    for var in ("UpdateMode", "PassiveMode"):
        check(bool(re.search(rf'StrCmp\s+\${var}\s+1\s+vori_uninst_skip_home',
                              guard2_body)),
              f"${var} = 1 (the template's own flag) skips the prompt — "
              "an update or passive uninstall never offers to wipe the vault")
    check(bool(re.search(r'MessageBox[^\n]*/SD\s+IDNO\s+IDYES', body)),
          "a silent (/S) uninstall answers the prompt No, never Yes")

    yes_match = re.search(r"IDYES\s+(\S+)", body)
    check(yes_match is not None, "the prompt branches on an IDYES label")
    label = yes_match.group(1) if yes_match else ""
    label_def = re.search(rf"{re.escape(label)}:\s*\n\s*RMDir\s*/r\s*\"\$0\"",
                          body) if label else None
    check(label_def is not None,
          "the vori-home deletion sits behind that IDYES label, not "
          "inline with the guarded $INSTDIR delete",
          body)

    instdir_guard_pos = body.find('vori_uninst_instdir_is_ours:')
    home_rmdir = label_def and re.search(r'RMDir\s*/r\s*"\$0"', body)
    check(bool(home_rmdir and instdir_guard_pos != -1
               and home_rmdir.start() > instdir_guard_pos),
          "the gated home delete is textually after the guarded "
          "$INSTDIR delete, matching POSTUNINSTALL's documented order")

    check("MB_DEFBUTTON2" in body,
          "the confirmation defaults to the button NSIS treats as \"No\" "
          "(MB_DEFBUTTON2 on a YESNO box) — declining costs nothing")
    for word in ("conversations", "memory", "models"):
        check(word in body,
              f"the prompt names {word!r} in plain language, not just "
              "\"application data\"")

    # Text checks alone once passed a hook makensis refused to compile (a
    # misplaced /SD) — compile it for real whenever the compiler is here.
    makensis = shutil.which("makensis")
    if makensis:
        stub = ('Unicode true\nOutFile "probe.exe"\nVar UpdateMode\n'
                'Var PassiveMode\n'
                f'!include "{hook_path}"\n'
                'Section\n  WriteUninstaller "$INSTDIR\\u.exe"\nSectionEnd\n'
                'Section Uninstall\n'
                '  !insertmacro NSIS_HOOK_POSTUNINSTALL\nSectionEnd\n')
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "probe.nsi").write_text(stub)
            done = subprocess.run([makensis, "-V1", "probe.nsi"], cwd=tmp,
                                  capture_output=True, text=True)
        check(done.returncode == 0,
              "makensis compiles the hook inside a stub uninstall section",
              done.stdout + done.stderr)
    else:
        print("  (makensis not found — the hook was NOT compile-checked)")

    print(f"\n  {TOTAL - len(FAILS)}/{TOTAL} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
