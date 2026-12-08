#!/usr/bin/env python3
"""Windows run 3 (cloud install test): the "warming up" hang,
and the engine CLI that could never launch.
  1. The hang. `oneshot.run` spawned the engine CLI with no `stdin=`, so
     the child inherited vori's own stdin. When that stdin is a pipe (any
     non-console launch: WinRM, a service, a supervisor), the CLI sits in
     a synchronous `ReadFile` on it. OpenBLAS's DLL init — reached from
     `import scipy.linalg` inside Kokoro's load, on the "warming up"
     thread — calls `fstat(0)`, which on a pipe is `PeekNamedPipe`, which
     Windows serialises behind the pending read on the same file object.
     Proven on the box with cdb: the load-voice thread parked in
     `ntdll!LdrpCallInitRoutine -> libscipy_openblas -> ucrtbase!common_fstat
     -> KERNELBASE!PeekNamedPipe` for minutes at flat CPU. A one-shot call
     must not inherit stdin; its prompt is handed over as `input=` (argv
     overflowed on Windows), which closes it after the text.

  2. The launch. `ClaudeBridge` passed the session's whole system prompt
     (~40k characters) inline as `--append-system-prompt <text>`. Windows
     caps a command line at 32,767 characters (8,191 through a `.cmd`
     shim, which is what npm installs), so `Popen` raised
     `FileNotFoundError` (WinError 206, "The filename or extension is too
     long") and vori refused with "the `claude` CLI is not installed". On
     Windows the prompt now travels as `--append-system-prompt-file`.

Checks:
  (a) behavioural: `oneshot.run` against a fake CLI that reads stdin to EOF
      before answering, from a process whose own stdin is a pipe that is
      never closed. Inherited stdin -> the fake blocks until the timeout
      and the call returns "". DEVNULL -> it answers at once.
  (b) the Codex one-shot path hands its prompt over as `input=`, not stdin inheritance.
  (c) with the file form on, a 40k-character prompt yields an argv whose
      command line fits under the 8,191 `.cmd` ceiling, names a file that
      holds the prompt byte for byte, and never carries the prompt inline.
  (d) with it off (macOS, Linux), argv is unchanged: inline
      `--append-system-prompt`.
  (e) the file form is on by default exactly on Windows.

Run:  .venv/bin/python scripts/test_windows_startup_hang.py
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def _fake_cli(tmp: str) -> str:
    """A stand-in engine CLI that, like `claude -p` or the cloud test's
    stub, reads stdin to EOF before it says anything."""
    body = os.path.join(tmp, "fake_cli.py")
    with open(body, "w", encoding="utf-8") as fh:
        fh.write("import sys\nsys.stdin.read()\nprint('answered')\n")
    if os.name == "nt":
        path = os.path.join(tmp, "fake_cli.cmd")
        with open(path, "w", encoding="ascii") as fh:
            fh.write(f'@echo off\r\n"{sys.executable}" "{body}" %*\r\n')
    else:
        path = os.path.join(tmp, "fake_cli")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f'#!/bin/sh\nexec "{sys.executable}" "{body}" "$@"\n')
        os.chmod(path, 0o755)
    return path


_CHILD = textwrap.dedent("""
    import json, os, sys, time
    sys.path.insert(0, {root!r})
    from vori import cli_discovery, models, oneshot
    oneshot.BARE_DIR = os.path.join({tmp!r}, "oneshot")
    models.engine_status = lambda: {{"platform": "claude"}}
    models.resolve = lambda role: "stub-model"
    cli_discovery.resolve_binary = lambda binary: {cli!r}
    t = time.monotonic()
    out = oneshot.run("hello", timeout=4.0)
    print(json.dumps({{"out": out, "secs": time.monotonic() - t}}), flush=True)
""")


def check_oneshot_does_not_share_stdin() -> None:
    print("(a) a one-shot call never reads the session's stdin")
    with tempfile.TemporaryDirectory() as tmp:
        cli = _fake_cli(tmp)
        code = _CHILD.format(root=str(ROOT), tmp=tmp, cli=cli)
        # The child's stdin is a pipe we hold open and never write to or
        # close — the shape of vori's stdin under WinRM or a supervisor.
        child = subprocess.Popen([sys.executable, "-c", code],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        # Not communicate(): that closes the child's stdin at once, which
        # hands the fake CLI the very EOF this check needs it not to get.
        box: list[str] = []
        reader = threading.Thread(target=lambda: box.append(child.stdout.read()),
                                  daemon=True)
        reader.start()
        reader.join(60)
        child.stdin.close()
        if child.poll() is None:
            child.kill()
        child.wait()
        out = box[0] if box else ""
        err = child.stderr.read()
        try:
            got = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            check("child reported", False, f"stdout={out!r} stderr={err[-800:]!r}")
            return
        check("the fake CLI answered", got["out"] == "answered", repr(got))
        check("and did not wait out the timeout", got["secs"] < 3.5,
              f"{got['secs']:.1f}s")


def check_codex_path_uses_devnull() -> None:
    print("(b) the Codex one-shot path owns its stdin too")
    from vori import oneshot
    seen: dict = {}

    class _Proc:
        returncode = 1
        stdout = ""

    real = subprocess.run

    def spy(*a, **k):
        # Only the call that carries the prompt is the one under test. Other
        # subprocess.run calls on the way (a binary-resolution probe, which
        # Linux makes and passes stdin=DEVNULL to) are not the one-shot's own
        # and must not be attributed to it.
        if "input" in k:
            seen.update(k)
        return _Proc()
    subprocess.run = spy
    try:
        oneshot._run_codex("hello", "m", "", 5.0)
    finally:
        subprocess.run = real
    check("prompt passed as input=, stdin not inherited",
          seen.get("input") == "hello" and "stdin" not in seen, repr(seen.get("input")))


def _bridge(prompt: str):
    from vori import cli_bridge
    return cli_bridge.ClaudeBridge(on_text=lambda *a, **k: None, system_prompt=prompt)


def check_bridge_prompt_file() -> None:
    from vori import cli_bridge
    prompt = ("You are vori. " + "Rules — keep them. " * 2200)[:40000]
    real = getattr(cli_bridge, "_PROMPT_VIA_FILE", None)

    print("(c) file form: the command line fits a .cmd shim")
    cli_bridge._PROMPT_VIA_FILE = True
    try:
        b = _bridge(prompt)
        argv = b._argv()
        line = subprocess.list2cmdline(argv)
        check("under the 8,191-character cmd.exe ceiling", len(line) < 8191,
              f"{len(line)} characters")
        check("the prompt is not inline", prompt not in argv)
        ok = "--append-system-prompt-file" in argv
        check("--append-system-prompt-file is passed", ok, repr(argv[:9]))
        if ok:
            path = argv[argv.index("--append-system-prompt-file") + 1]
            with open(path, encoding="utf-8") as fh:
                check("the file holds the prompt exactly", fh.read() == prompt)
            b._discard_prompt_file()
            check("and is removed when the bridge is done", not os.path.exists(path))
    finally:
        cli_bridge._PROMPT_VIA_FILE = real

    print("(d) inline form elsewhere: unchanged")
    cli_bridge._PROMPT_VIA_FILE = False
    try:
        argv = _bridge(prompt)._argv()
        i = argv.index("--append-system-prompt") if "--append-system-prompt" in argv else -1
        check("--append-system-prompt <text>", i >= 0 and argv[i + 1] == prompt)
        check("no file flag", "--append-system-prompt-file" not in argv)
    finally:
        cli_bridge._PROMPT_VIA_FILE = real

    print("(e) on by default exactly on Windows")
    check("_PROMPT_VIA_FILE == (os.name == 'nt')", real == (os.name == "nt"), repr(real))


def main() -> int:
    check_oneshot_does_not_share_stdin()
    check_codex_path_uses_devnull()
    check_bridge_prompt_file()
    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all passed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
