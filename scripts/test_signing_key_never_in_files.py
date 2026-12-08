#!/usr/bin/env python3
"""The update signing key never lands in a file (tasks.md 6.3).

The house rule is at `pyproject.toml:46-47`: "secrets go to the OS
keychain, never files." The release command's own compliance is task 6.3;
this is the regression guard that keeps it true after this file is
forgotten.

Three checks, each catching a different way the rule breaks:

1. `TAURI_SIGNING_PRIVATE_KEY`/`_PASSWORD` — the two names the private
   half is read into (design §8) — never appear on a line that also writes
   a file, anywhere in `scripts/`. They exist only as subprocess `env`
   entries, set for exactly the artefact-signing step and popped after
   (`step_update_artefact`), never as arguments to `open()`/`.write()`/
   `.write_text()`.
2. The one legitimate exception — `minisign -S` has no non-interactive
   password flag, so the raw secret from `_keychain_secret()` is written
   to a temp file for its `-s` flag — is always inside a `try` whose
   `finally` unlinks it, on every commit, not just the one that wrote it
   correctly. A future edit that moves the write out of the `try` or drops
   the `finally` is caught here, not in a leaked temp file.
3. No file **tracked by git** anywhere in the repo carries minisign's own
   secret-key marker — the backstop for both of the above: even if 1 and 2
   both had bugs, an actual committed key is caught directly.

Run:  python3 scripts/test_signing_key_never_in_files.py
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent

#: The two env var names the private half is read into (design §8, 6.3).
ENV_NAMES = ("TAURI_SIGNING_PRIVATE_KEY", "TAURI_SIGNING_PRIVATE_KEY_PASSWORD")

#: What a file-writing line looks like, textually. Deliberately broad —
#: false positives just mean a line gets a second look, false negatives
#: mean a leaked key. No allowlist: a line naming one of ENV_NAMES has no
#: legitimate reason to also write a file, so any overlap is the fault.
WRITE_MARKERS = ("write_text(", ".write(", "open(")

#: minisign's own header line for a secret key file (encrypted or not —
#: both contain this substring). If this ever appears in a tracked file,
#: a real key was committed.
# Assembled rather than written out, so this file does not contain the very
# string it hunts for. Spelling it literally made the scanner flag itself —
# and the tempting fix, skipping this file, would have left the one place a
# careless paste is most likely to land as the one place never checked.
SECRET_KEY_MARKER = "minisign" + " secret " + "key"

#: The first line of every minisign *signature* — a public file published
#: beside each release (SHA256SUMS.minisig) — names the key that made it:
#: "untrusted comment: signature from <marker>". That is not a key. A
#: backup of the live 0.3.3 objects committed carries one.
SIGNATURE_HEADER = "untrusted comment: signature from "


#: A key file's own header: "untrusted comment: " then the tool's words for
#: it — "minisign encrypted …", "rsign encrypted …" (what the Tauri signer
#: writes), or the bare marker. All of them end in the two words below.
KEY_HEADER = "untrusted comment: "
KEY_WORDS = "secret" + " key"


def _is_key_header(line: str) -> bool:
    line = line.strip()
    return (line.startswith(KEY_HEADER) and KEY_WORDS in line
            and not line.startswith(SIGNATURE_HEADER))


FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def check_env_names_never_written(scripts_dir: Path) -> None:
    print("1. the private key's env vars are never written to a file")
    offenders = []
    for path in sorted(scripts_dir.glob("*.py")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not any(name in line for name in ENV_NAMES):
                continue
            if any(marker in line for marker in WRITE_MARKERS):
                offenders.append(f"{path.name}:{lineno}: {line.strip()}")
    check("no line names the key's env var and writes a file in the same breath",
          not offenders, "\n".join(offenders))
    # And the positive case: the names are actually used somewhere, so this
    # check is exercising something real rather than vacuously passing.
    used = any(name in (scripts_dir / "release.py").read_text(encoding="utf-8")
              for name in ENV_NAMES)
    check("...and the env vars really are used (a vacuous pass proves nothing)", used)


class _ParentAttacher(ast.NodeVisitor):
    def generic_visit(self, node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            child.parent = node  # type: ignore[attr-defined]
        super().generic_visit(node)


def _enclosing_try(node: ast.AST) -> ast.Try | None:
    cur = node
    while True:
        parent = getattr(cur, "parent", None)
        if parent is None:
            return None
        if isinstance(parent, ast.Try) and cur in parent.body:
            return parent
        cur = parent


def _is_unlink_call(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
           and node.func.attr == "unlink")


def _names_holding_a_keychain_secret(tree: ast.AST) -> set[str]:
    """Local names assigned from `_keychain_secret(...)`, or from anything
    built out of one of those names (`secret = secret.strip()`). A write of
    `secret` carries the key just as much as a write of the call itself."""
    tainted: set[str] = set()
    changed = True
    while changed:
        changed = False
        for n in ast.walk(tree):
            if not isinstance(n, ast.Assign):
                continue
            carries = any(
                (isinstance(v, ast.Call) and isinstance(v.func, ast.Name)
                 and v.func.id == "_keychain_secret")
                or (isinstance(v, ast.Name) and v.id in tainted)
                for v in ast.walk(n.value))
            if not carries:
                continue
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id not in tainted:
                    tainted.add(t.id)
                    changed = True
    return tainted


def check_keychain_secret_writes_are_scoped(scripts_dir: Path) -> None:
    print("2. the one file that does carry the raw key is always try/finally-unlinked")
    found_any = False
    offenders = []
    for path in sorted(scripts_dir.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        _ParentAttacher().visit(tree)
        tainted = _names_holding_a_keychain_secret(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr in ("write_text", "write")):
                continue
            carries_secret = any(
                (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                 and n.func.id == "_keychain_secret")
                or (isinstance(n, ast.Name) and n.id in tainted)
                for n in ast.walk(node))
            if not carries_secret:
                continue
            found_any = True
            where = f"{path.name}:{node.lineno}"
            try_node = _enclosing_try(node)
            if try_node is None:
                offenders.append(f"{where}: not inside any try block")
                continue
            unlinked = any(_is_unlink_call(n) for stmt in try_node.finalbody
                           for n in ast.walk(stmt))
            if not unlinked:
                offenders.append(f"{where}: the enclosing try's finally does not unlink")
    check("every write of a keychain secret is try/finally-unlinked",
          not offenders, "\n".join(offenders))
    check("...and there is at least one such write to actually check "
          "(a vacuous pass proves nothing)", found_any)


def check_no_secret_key_committed() -> None:
    print("3. no tracked file anywhere in the repo carries a real minisign private key")
    proc = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT,
                          capture_output=True, text=True, check=True)
    tracked = [REPO_ROOT / p for p in proc.stdout.splitlines() if p]
    offenders = []
    for path in tracked:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary or unreadable — not where a text key file would live
        if any(_is_key_header(line) for line in text.splitlines()):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    check(f"{len(tracked)} tracked files scanned, none carry {SECRET_KEY_MARKER!r}",
          not offenders, ", ".join(offenders))


def main() -> int:
    check_env_names_never_written(SCRIPTS)
    check_keychain_secret_writes_are_scoped(SCRIPTS)
    check_no_secret_key_committed()
    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
