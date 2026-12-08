#!/usr/bin/env python3
"""Windows re-test findings B and 3-encoding (cloud install test, "Windows
re-test" section):

  B. `cli_bridge.ClaudeBridge.start()` handed `subprocess.Popen` a bare
     binary name (`CFG.CLAUDE_BIN`, `"claude"` by default). Windows'
     `CreateProcess` only ever auto-appends `.exe` to a bare name, so it
     never finds npm's `claude.cmd`/`codex.cmd` global-bin shim even when
     it is sitting right on `PATH` — the documented `npm install -g
     @anthropic-ai/claude-code` leaves a correctly-installed user hitting
     the same "not installed" refusal as someone with nothing installed
     at all. Fixed by resolving argv[0] through `shutil.which` (which
     honours `PATHEXT`) before ever handing it to `Popen`.

  New finding — vault-seeded files were written with whatever
  `write_text`/`open` falls back to when no `encoding=` is given:
  `locale.getpreferredencoding()`, which on an English-locale Windows box
  is cp1252, not UTF-8. `defaults.py`'s settings document has a real
  em-dash; cp1252 encodes it as the single byte 0x97, and the later
  explicit `read_text(encoding="utf-8")` in `models.py` chokes on it.
  Fixed by adding `encoding="utf-8"` to every text-mode
  `write_text`/`read_text`/`open`/`fdopen` call in `vori/`.

Three checks:
  (a) the launcher resolves a bare name through `shutil.which` (proving a
      `.cmd` shim on PATH would be found) and still refuses cleanly, with
      no process ever spawned, when `which()` finds nothing;
  (b) a static, package-wide scan that every text-mode
      `write_text`/`read_text`/`open`/`fdopen` call under `vori/` passes
      `encoding=` explicitly (binary modes excluded) — this is the same
      scan that fails loudly against the pre-fix tree (see
      `--prove-red-against <ref>`, used once by hand to confirm it
      actually catches the bug before trusting it as a regression test);
  (c) an end-to-end round-trip: `vault.create()` with `Path.write_text`'s
      own encoding fallback poisoned to cp1252 (the Windows-box condition)
      still produces a `settings/settings.yaml` that reads back cleanly as
      UTF-8, em-dash intact.

Run:  .venv/bin/python scripts/test_windows_encoding_and_launch.py
      .venv/bin/python scripts/test_windows_encoding_and_launch.py --prove-red-against HEAD
"""
from __future__ import annotations

import ast
import locale
import os
import pathlib
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

# `resolve_binary` also checks ~/.local/bin (and other known install
# locations) when PATH has nothing; an empty HOME keeps "which() found
# nothing" meaning nothing on whatever machine this runs on.
os.environ["HOME"] = tempfile.mkdtemp(prefix="vori-winenc-home-")

TOTAL = 0
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global TOTAL, FAILED
    TOTAL += 1
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# == (a) the launcher resolves a bare name via shutil.which =================

def check_launcher_resolution() -> None:
    from vori import cli_bridge, cli_discovery
    from vori.config import CFG

    print("(a) launcher resolves a bare CLI name via shutil.which")

    # -- resolve_binary itself, isolated from any real process spawn -------
    _orig_which = cli_discovery.shutil.which
    try:
        cli_discovery.shutil.which = lambda name: (
            r"C:\Users\vori\AppData\Roaming\npm\claude.cmd" if name == "claude" else None
        )
        resolved = cli_discovery.resolve_binary("claude")
        check("a bare name resolves through shutil.which (finds the .cmd shim)",
              resolved == r"C:\Users\vori\AppData\Roaming\npm\claude.cmd", repr(resolved))

        # An explicit CFG override (a path with a directory component) is
        # trusted as given, never re-looked-up on PATH. Uses a POSIX-style
        # path deliberately: `os.path.dirname`'s notion of "has a directory
        # component" is native to whatever OS this test itself runs on, and
        # this suite runs cross-platform — the Windows-native equivalent
        # (`C:\claude.cmd`) is exercised for real on the Windows box, not
        # simulated here.
        override = cli_discovery.resolve_binary("/opt/vori-fake/claude.cmd")
        check("an explicit path override is passed through unresolved",
              override == "/opt/vori-fake/claude.cmd", repr(override))

        cli_discovery.shutil.which = lambda name: None
        missing = cli_discovery.resolve_binary("claude")
        check("which() returning nothing resolves to None, not a guess",
              missing is None)
    finally:
        cli_discovery.shutil.which = _orig_which

    # -- the real path: start() must use the resolved path, and never call
    #    Popen at all when resolution fails -------------------------------
    captured_argv: list[list[str]] = []

    class _FakeProc:
        def __init__(self, argv):
            # Real (empty) iterables, not None: `_read_stdout`/`_read_stderr`
            # run on daemon threads the instant `start()` returns and assert
            # `self.proc.stdout`/`.stderr` truthy before iterating — this is
            # a stand-in for a CLI that started and immediately produced no
            # output, not a process with no pipes at all.
            import io
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")
            self.pid = 4242

    def fake_popen(argv, **kw):
        captured_argv.append(list(argv))
        return _FakeProc(argv)

    _orig_which = cli_discovery.shutil.which
    _orig_popen = cli_bridge.subprocess.Popen
    _orig_bin = CFG.CLAUDE_BIN
    try:
        cli_discovery.shutil.which = lambda name: (
            r"C:\Users\vori\AppData\Roaming\npm\claude.cmd" if name == "claude" else None
        )
        cli_bridge.subprocess.Popen = fake_popen
        CFG.CLAUDE_BIN = "claude"
        bridge = cli_bridge.ClaudeBridge(on_text=lambda t: None)
        # start() also spawns reader threads against a real proc; give it
        # something with no stdout/stderr to read so they exit immediately.
        try:
            bridge.start()
        except Exception as e:
            check("a resolved .cmd shim launches without EngineNotFound",
                  False, f"raised {type(e).__name__}: {e}")
        else:
            check("a resolved .cmd shim launches without EngineNotFound", True)
            check("Popen received the RESOLVED path, not the bare name",
                  captured_argv and captured_argv[0][0] ==
                  r"C:\Users\vori\AppData\Roaming\npm\claude.cmd",
                  captured_argv[0][0] if captured_argv else "Popen never called")

        captured_argv.clear()
        cli_discovery.shutil.which = lambda name: None
        bridge2 = cli_bridge.ClaudeBridge(on_text=lambda t: None)
        ok, msg = False, ""
        try:
            bridge2.start()
        except cli_bridge.EngineNotFound as e:
            ok, msg = True, str(e)
        except Exception as e:
            msg = f"raised {type(e).__name__}: {e}"
        check("which() finding nothing still refuses cleanly with EngineNotFound",
              ok, msg)
        check("...naming the configured binary", "claude" in msg, msg)
        check("...and Popen was never called (refused before ever spawning)",
              not captured_argv, captured_argv)
    finally:
        cli_discovery.shutil.which = _orig_which
        cli_bridge.subprocess.Popen = _orig_popen
        CFG.CLAUDE_BIN = _orig_bin


# == (b) static scan: every text-mode write_text/read_text/open/fdopen ======
#        call under vori/ passes encoding= explicitly ======================

_OPEN_SIG_KEYWORDS = {"mode", "buffering", "encoding", "errors", "newline",
                      "closefd", "opener"}


def _literal_str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _mode_arg(call: ast.Call, mode_index: int) -> ast.expr | None:
    """The AST node passed as `mode`, positionally or by keyword — or
    `None` when no mode was given at all (which means text mode, the
    default for `open()`/`Path.open()`/`os.fdopen()` alike)."""
    for kw in call.keywords:
        if kw.arg == "mode":
            return kw.value
    if len(call.args) > mode_index:
        return call.args[mode_index]
    return None


def _has_encoding(call: ast.Call) -> bool:
    return any(kw.arg == "encoding" for kw in call.keywords)


def _looks_like_file_open(call: ast.Call) -> bool:
    """True for a `.open(...)` call shaped like `open()`/`Path.open()` —
    zero args, or a leading mode string, or only open()-shaped keywords.
    Filters out same-named methods that are not file I/O at all (an audio
    device's `.open(input=..., output=...)`, a remote session's
    `.open(duration_seconds)`, an AEC processor's `.open(rate, frame)`)."""
    for kw in call.keywords:
        if kw.arg is not None and kw.arg not in _OPEN_SIG_KEYWORDS:
            return False
    if call.args and _literal_str(call.args[0]) is None:
        return False
    return True


def find_encoding_violations(root: Path) -> list[str]:
    """Every text-mode write_text/read_text/open/fdopen call under `root`
    that has no explicit `encoding=`. Binary modes ("rb"/"wb"/"ab"/"xb",
    with or without a "+"/"t") are excluded. A call whose mode is a
    variable rather than a literal is left alone rather than guessed at —
    a static scan that cannot prove a call is text-mode should not fail
    the build over it."""
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        rel = path.relative_to(root.parent)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            # kind, and where `mode` sits positionally for THIS call shape:
            # builtin open(file, mode) and os.fdopen(fd, mode) both put it
            # at index 1; Path.open(mode) puts it at index 0.
            kind = mode_index = None
            if isinstance(func, ast.Attribute) and func.attr in ("write_text", "read_text"):
                kind = func.attr
            elif isinstance(func, ast.Attribute) and func.attr == "fdopen":
                kind, mode_index = "fdopen", 1
            elif isinstance(func, ast.Attribute) and func.attr == "open":
                if _looks_like_file_open(node):
                    kind, mode_index = "open", 0
            elif isinstance(func, ast.Name) and func.id == "open":
                kind, mode_index = "open", 1
            if kind is None:
                continue
            if _has_encoding(node):
                continue
            if mode_index is not None:
                mode_node = _mode_arg(node, mode_index)
                if mode_node is not None:
                    mode_literal = _literal_str(mode_node)
                    if mode_literal is None:
                        continue        # dynamic mode — can't prove text-mode
                    if "b" in mode_literal:
                        continue        # binary mode — not our concern
            violations.append(f"{rel}:{node.lineno}: {kind}() with no encoding=")
    return violations


def check_static_encoding_scan() -> None:
    print("(b) static scan — every text-mode write_text/read_text/open/fdopen"
          " under vori/ has encoding=")
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    violations = find_encoding_violations(repo_root / "vori")
    check(f"no unencoded text-mode file calls remain under vori/ "
          f"({len(violations)} found)",
          not violations, "; ".join(violations[:8]))


def prove_red_against(ref: str) -> int:
    """Not part of the normal check run — a one-off, run by hand, that
    points the same scanner in `find_encoding_violations` at a historical
    commit's tree (extracted with `git archive`, never a checkout of this
    worktree) to prove it actually finds the bug before trusting it as a
    regression test."""
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as tmp:
        tar_path = os.path.join(tmp, "tree.tar")
        with open(tar_path, "wb") as tar_file:
            subprocess.run(
                ["git", "archive", ref, "--", "vori"],
                cwd=repo_root, stdout=tar_file, check=True,
            )
        extract_dir = os.path.join(tmp, "extracted")
        os.makedirs(extract_dir, exist_ok=True)
        subprocess.run(["tar", "-xf", tar_path, "-C", extract_dir], check=True)
        violations = find_encoding_violations(Path(extract_dir) / "vori")
        print(f"{ref}: {len(violations)} unencoded text-mode call(s) found")
        for v in violations[:20]:
            print(f"    {v}")
        if len(violations) > 20:
            print(f"    ... and {len(violations) - 20} more")
        return 0 if violations else 1


# == (c) round-trip through a hostile default encoding =======================

def check_hostile_locale_roundtrip() -> None:
    from vori.storage import vault

    print("(c) vault.create() round-trips settings.yaml under a cp1252 default")

    _orig_getpreferredencoding = locale.getpreferredencoding
    _orig_write_text = pathlib.Path.write_text
    locale.getpreferredencoding = lambda do_setlocale=True: "cp1252"

    def hostile_write_text(self, data, encoding=None, errors=None, newline=None):
        # The exact fallback a call site with no explicit `encoding=` hits:
        # `locale.getpreferredencoding()`, poisoned to cp1252 here the same
        # way an English-locale Windows box's ANSI codepage poisoned it in
        # the cloud install re-test. A call that DOES pass `encoding="utf-8"`
        # explicitly (the fix) is unaffected either way.
        if encoding is None:
            encoding = "cp1252"
        return _orig_write_text(self, data, encoding=encoding, errors=errors, newline=newline)

    pathlib.Path.write_text = hostile_write_text
    try:
        with tempfile.TemporaryDirectory() as tmp:
            vault_path = Path(tmp) / "vault"
            try:
                vault.create(vault_path, seed=False)
                created_ok = True
                detail = ""
            except Exception as e:
                created_ok = False
                detail = f"{type(e).__name__}: {e}"
            check("vault.create() succeeds with a hostile default encoding",
                  created_ok, detail)
            if not created_ok:
                return

            settings_path = vault_path / "settings" / "settings.yaml"
            raw = settings_path.read_bytes()
            check("the em-dash was written as UTF-8 bytes, not cp1252's 0x97",
                  b"\xe2\x80\x94" in raw and b"\x97" not in raw,
                  raw[:60])

            try:
                text = settings_path.read_text(encoding="utf-8")
                read_ok = True
                detail = ""
            except UnicodeDecodeError as e:
                read_ok = False
                text = ""
                detail = str(e)
            check("settings.yaml reads back cleanly as UTF-8 (models.py's own read)",
                  read_ok, detail)
            check("...with the em-dash intact",
                  read_ok and "\u2014" in text, text[:60] if read_ok else "")
    finally:
        pathlib.Path.write_text = _orig_write_text
        locale.getpreferredencoding = _orig_getpreferredencoding


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--prove-red-against":
        ref = sys.argv[2] if len(sys.argv) > 2 else "HEAD"
        return prove_red_against(ref)

    check_launcher_resolution()
    check_static_encoding_scan()
    check_hostile_locale_roundtrip()

    print(f"\n{TOTAL - FAILED}/{TOTAL} checks passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
