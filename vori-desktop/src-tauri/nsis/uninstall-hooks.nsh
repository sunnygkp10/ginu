; Ginu install/uninstall hooks. Two macros live here, wired the same way:
; tauri.windows.conf.json's bundle.windows.nsis.installerHooks names this one
; file, and Tauri's bundler `!include`s it, expanding whichever of its four
; documented macro names (NSIS_HOOK_PRE/POSTINSTALL, NSIS_HOOK_PRE/POSTUNINSTALL)
; are defined here at the matching point in the generated installer.nsi. A
; hook file defining only some of the four is normal — the template supplies
; empty fallbacks for the rest.
;
; NSIS_HOOK_PREINSTALL below is a stop-everything-
; running-out-of-$INSTDIR guard. The plan puts
; a *second*, unrelated use of the same hook point (refusing an install on an
; ARM64 host whose Windows build is below the AVX2-emulation floor) — that
; work should extend this macro, not redefine it; NSIS does not allow two
; `!macro NSIS_HOOK_PREINSTALL` in one included file.
;
; NSIS_HOOK_POSTUNINSTALL is the uninstall cleanup.
; Wired the same way, expanded at the point documented in tauri-utils' own
; config.rs: "runs after files, registry keys and shortcuts have been
; removed" — i.e. after the generated uninstall section has already deleted
; every file *it* installed and made its own (non-recursive)
; `RMDir "$INSTDIR"` attempt.

; ---------------------------------------------------------------------------
; NSIS_HOOK_PREINSTALL — stop everything running out of $INSTDIR
; ---------------------------------------------------------------------------
;
; winengine, 2026-09-28: a real Windows 11 ARM64 Surface, an install over a
; running Ginu. The install script's `taskkill /IM ginu-desktop.exe` (window
; only) left the bundled `runtime\python.exe` engine running underneath it —
; nothing ties the engine's life to the window's, so it survived, kept the
; runtime tree's DLLs and .pyd files open, and a silent (`/S`) install could
; not replace them. The new window then answered on port 8765 by *attaching*
; to that stale engine (`supervisor.rs`'s `attach_or_spawn`) instead of the
; one it just installed, so the old PortAudio bug kept happening after the
; "fixed" build was on disk. `supervisor.rs`'s `assign_kill_on_close_job` /
; `linux_spawn` / `spawn_parent_death_reaper` close the process-outliving
; hole itself for anything spawned *after* that fix ships; this hook is the
; defence for everything already on disk when it does — an old build has no
; way to retroactively gain that protection, and this also covers a person
; killing Ginu by hand (Task Manager) moments before running the installer.
;
; Matched by executable PATH under $INSTDIR, not by image name: a filter on
; "python.exe" would end every unrelated Python process on the machine, not
; just Ginu's own. The path is handed to PowerShell through an environment
; variable rather than interpolated into the command text, so a space (or,
; in principle, a quote — Windows paths can't actually contain one) in
; $INSTDIR can't break the quoting; this mirrors a merged, real-world Tauri
; NSIS hook doing the same thing for one named process (cline#14006).
;
; Interactive: ask once, then stop — a person mid-conversation should get to
; close Ginu themselves, and the dialog says what will happen if they'd
; rather not. Silent (`/S`): no UI is possible, so it stops them directly,
; matching what `/S` already asked for. Both branches end by giving the OS a
; moment to release the file handles before NSIS starts copying.
!macro NSIS_HOOK_PREINSTALL
  System::Call 'kernel32::SetEnvironmentVariable(t "VORI_INSTDIR", t "$INSTDIR")'

  IfSilent vori_preinst_force vori_preinst_check

  vori_preinst_check:
    nsExec::ExecToStack `powershell.exe -NoProfile -NonInteractive -Command "if (Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($env:VORI_INSTDIR, [System.StringComparison]::OrdinalIgnoreCase) }) { exit 1 } else { exit 0 }"`
    Pop $R7
    Pop $R8
    StrCmp $R7 "0" vori_preinst_done

    MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION "Ginu is currently running and needs to close before installing.$\r$\n$\r$\nClick OK to close it and continue, or Cancel to stop the install." IDOK vori_preinst_force
    Abort "Ginu is still running. Close it and run the installer again."

  vori_preinst_force:
    nsExec::ExecToStack `powershell.exe -NoProfile -NonInteractive -Command "Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($env:VORI_INSTDIR, [System.StringComparison]::OrdinalIgnoreCase) } | Stop-Process -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 300"`
    Pop $R7
    Pop $R8

  vori_preinst_done:
!macroend

; ---------------------------------------------------------------------------
; NSIS_HOOK_POSTUNINSTALL — remove what NSIS itself never tracked
; ---------------------------------------------------------------------------
;
; Two things survive that, proven on a clean Windows box:
;
;   1. $INSTDIR itself. The bundled Python interpreter writes
;      __pycache__/*.pyc under its runtime tree at run time — files NSIS
;      never installed and so never lists for removal, which is why its
;      own `RMDir` (non-recursive) left a 5 MB residue behind instead of
;      deleting the now-"empty" directory. Finishing with `/r` here is
;      safe: every file NSIS tracked is already gone, and Windows allows
;      recursively removing a directory that still contains an
;      already-unlinked, still-running uninstall.exe (its directory entry
;      is gone the moment `Delete` ran on it above; the bytes free on
;      process exit).
;
;      That is only safe, though, when $INSTDIR is actually Ginu's own
;      folder (`installMode: "currentUser"` still lets a user browse to
;      any path, including a parent one — C:\, C:\Program Files, or their
;      profile root). The guard added the leaf-name check
;      below: `/r "$INSTDIR"` only runs when the last path component is
;      "Ginu" (tauri.conf.json's `productName`, compared case-insensitively).
;      Otherwise this falls back to deleting only the bundled runtime tree
;      (`resources\runtime`, where the __pycache__ residue above actually
;      lives — scripts/runtime_tree.py) and a plain `RMDir "$INSTDIR"` that
;      only succeeds if that leaves the folder empty.
;
;   2. Ginu's home (`%USERPROFILE%\.vori`, or `VORI_HOME` if the user set
;      it — `vori/storage/paths.py::home()` and this hook resolve it the
;      same way). NSIS never installed any of it either, but unlike
;      $INSTDIR this is real user data: the vault (a git repo), session
;      logs, local state, and downloaded models (Whisper, Kokoro) — 1.5 GB
;      on the same test box. It is deleted only on an explicit yes below,
;      never silently and never by default, so declining an uninstall
;      prompt never costs a conversation history or a vault.
;
;      The guard also stopped the prompt from ever being
;      offered when the resolved path is empty, is $PROFILE itself
;      (`VORI_HOME` pointed at the whole profile), or is a bare drive root
;      like "C:\" — a misconfigured VORI_HOME must never turn "delete
;      Ginu's data" into "delete everything".
;
; NOT DONE: this does not reuse or relabel whatever built-in "delete
; application data" checkbox the NSIS uninstall-confirmation page already
; offers (proven on the same test box to correctly remove
; `AppData\Local\ai.ginu.app`, Tauri's own per-app webview data
; folder — a different location from Ginu's home). That checkbox's backing
; variable and translation-string key are internal to tauri-bundler's
; generated installer.nsi, which is compiled into the tauri-cli binary and
; was not available to read from this machine (no network fetch of the
; tauri-bundler crate source, no Windows/NSIS toolchain to compile a probe
; against). Guessing the identifier wrong would not just fail to fix this
; bug — an undefined `Var` or string key stops the whole NSIS script from
; compiling, breaking every future Windows build for something that today
; only leaves data on disk. The MessageBox below is a second, independent
; prompt instead: functionally equivalent (opt-in, plain language, default
; button is "No"), built only out of hook points tauri-utils' own config.rs
; documents as public contract. Left for whoever next touches this with
; real Windows/NSIS access: fold this into that stock checkbox and its
; label instead of a second dialog, if its internals turn out to be as
; expected.

!macro NSIS_HOOK_POSTUNINSTALL
  ; Guard 1 — $INSTDIR may be a folder the user chose, not one Ginu chose.
  ; Recursing `/r` over it is only safe when its leaf name is Ginu's own
  ; product folder; otherwise (they picked C:\, C:\Program Files, or their
  ; profile root as the install dir) that would delete everything else
  ; living there too. Find the leaf without FileFunc.nsh — stock
  ; StrCpy/StrCmp/IntOp only, so an unmet !include never breaks the build.
  StrCpy $R0 "$INSTDIR"
  StrCmp $R0 "" vori_uninst_leaf_whole
  StrLen $R1 $R0
  IntOp $R1 $R1 * -1
  StrCpy $R2 -1
  vori_uninst_leaf_loop:
    StrCpy $R3 $R0 1 $R2
    StrCmp $R3 "\" vori_uninst_leaf_found
    StrCmp $R2 $R1 vori_uninst_leaf_whole
    IntOp $R2 $R2 - 1
    Goto vori_uninst_leaf_loop
  vori_uninst_leaf_found:
    IntOp $R2 $R2 + 1
    StrCpy $R3 $R0 "" $R2
    Goto vori_uninst_leaf_done
  vori_uninst_leaf_whole:
    StrCpy $R3 $R0
  vori_uninst_leaf_done:

  ; "Ginu" is `productName` in vori-desktop/src-tauri/tauri.conf.json —
  ; keep this literal in sync with that value. StrCmp is case-insensitive.
  StrCmp $R3 "Ginu" vori_uninst_instdir_is_ours vori_uninst_instdir_not_ours

  vori_uninst_instdir_is_ours:
    RMDir /r "$INSTDIR"
    Goto vori_uninst_instdir_done

  vori_uninst_instdir_not_ours:
    ; $INSTDIR is a parent folder, not Ginu's own — remove only what we
    ; know we put there: the bundled runtime tree (where the run-time
    ; __pycache__ residue this hook exists for actually accumulates,
    ; scripts/runtime_tree.py's `resources/runtime` layout), then try a
    ; plain, non-recursive RMDir that only succeeds if nothing else of
    ; ours was left behind.
    RMDir /r "$INSTDIR\resources\runtime"
    RMDir "$INSTDIR"

  vori_uninst_instdir_done:

  ; Guard 2 — resolve Ginu's home the same way paths.py::home() does.
  ReadEnvStr $0 "VORI_HOME"
  StrCmp $0 "" 0 vori_uninst_have_home
    StrCpy $0 "$PROFILE\.vori"
  vori_uninst_have_home:

  ; Never even offer to delete it when the resolved path is empty, is
  ; $PROFILE itself (VORI_HOME pointed at the whole profile), or is a bare
  ; drive root such as "C:\" — any of those would turn "delete Ginu's data"
  ; into "delete everything".
  StrCmp $0 "" vori_uninst_skip_home
  StrCmp $0 "$PROFILE" vori_uninst_skip_home

  ; Never ask during an update or a passive (/P) uninstall — the template's
  ; own app-data delete skips updates the same way, and a reinstall that
  ; removes the old version first must not stop to offer wiping the vault.
  ; $UpdateMode and $PassiveMode are the template's own Vars (un.onInit).
  StrCmp $UpdateMode 1 vori_uninst_skip_home
  StrCmp $PassiveMode 1 vori_uninst_skip_home

  StrLen $R4 $0
  StrCmp $R4 3 vori_uninst_home_checkdrive vori_uninst_home_prompt
  vori_uninst_home_checkdrive:
    StrCpy $R5 $0 1 1
    StrCpy $R6 $0 1 2
    StrCmp $R5 ":" 0 vori_uninst_home_prompt
    StrCmp $R6 "\" vori_uninst_skip_home

  vori_uninst_home_prompt:
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also delete Ginu's saved data?$\r$\n$\r$\nThis permanently deletes your conversations, memory and any downloaded voice models, stored at:$\r$\n$0$\r$\n$\r$\nChoose No to keep this data — for example, to reinstall Ginu later without losing it." /SD IDNO IDYES vori_uninst_delete_home
  Goto vori_uninst_skip_home

  vori_uninst_delete_home:
    RMDir /r "$0"

  vori_uninst_skip_home:
!macroend
