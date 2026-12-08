#!/usr/bin/env python3
"""ON-34 / §5.4 — a refusal is loud, and the one fatal refusal names itself.

Two different failures that both mean "no vault", and they must not be
treated the same way:

  - **corrupt, or a newer schema** — the session keeps running in text
    mode and `session.vault.error` carries the refusal text verbatim, so
    the screen can offer the two things the message already names. Nothing
    re-initialises: `bootstrap.py`'s hard rule 4 is untouched, and this
    checks the vault directory is still exactly as it was afterwards.
  - **the lock is held** — another vori owns the store, so the session
    refuses to run at all and `run()` exits 2 with the reason on the last
    line, which is what lets the supervisor show it (§3.3).

    python scripts/test_vault_refusal_exit.py
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def _tree_fingerprint(root: pathlib.Path) -> str:
    """Every path under `root` and the bytes of every file, hashed. Proves a
    refusal changed nothing rather than merely not deleting the top level."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def main() -> int:
    print("\n\033[1mvault refusals: loud, and one of them fatal\033[0m\n")

    from vori.storage import bootstrap

    print("the lock refusal has its own class")
    check(issubclass(bootstrap.VaultLockHeld, bootstrap.BootstrapRefused),
          "VaultLockHeld is a BootstrapRefused, so old handlers still catch it")

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        first = bootstrap.start()      # takes the lock and holds it
        check(first.vault.path.exists(), "the first boot opened a vault")
        try:
            bootstrap.start()
            check(False, "a second boot against a held lock refuses")
        except bootstrap.VaultLockHeld as e:
            check("already running" in str(e),
                  "a second boot against a held lock refuses", str(e))
        except bootstrap.BootstrapRefused as e:
            check(False, "…and refuses as VaultLockHeld, not a plain refusal",
                  str(e))

    print("\na corrupt vault refuses and changes nothing")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        vpath = pathlib.Path(tmp) / "vault"
        vpath.mkdir(parents=True)
        (vpath / "notes.md").write_text("a file, but no git repository\n")
        before = _tree_fingerprint(vpath)
        try:
            bootstrap.start(skip_lock=True)
            check(False, "a corrupt vault refuses")
        except bootstrap.VaultLockHeld:
            check(False, "a corrupt vault refuses as a plain refusal, not a lock")
        except bootstrap.BootstrapRefused as e:
            check("cannot be opened" in str(e), "a corrupt vault refuses", str(e))
            check("will not delete or re-initialise" in str(e),
                  "…and the message says so", str(e))
        check(_tree_fingerprint(vpath) == before,
              "the vault directory is byte-identical afterwards")

    print("\na newer schema refuses and changes nothing")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        report = bootstrap.start(skip_lock=True)
        vpath = report.vault.path
        (vpath / ".vori-schema").write_text("999\n")
        # Committed, so the vault is clean going in. An uncommitted change
        # is a *dirty* vault, which bootstrap repairs before it ever looks
        # at the schema — that repair is correct and would make this
        # fingerprint measure the repair rather than the refusal.
        from vori.storage import git as _git
        _git.add(vpath)
        _git.commit(vpath, "test: claim a schema this build cannot read")
        before = _tree_fingerprint(vpath)
        try:
            bootstrap.start(skip_lock=True)
            check(False, "a newer-schema vault refuses")
        except bootstrap.BootstrapRefused as e:
            check("newer Ginu" in str(e), "a newer-schema vault refuses", str(e))
        check(_tree_fingerprint(vpath) == before,
              "the vault directory is byte-identical afterwards")

    os.environ.pop("VORI_HOME", None)

    print("\nrun() exits 2 with the reason on the last line")
    with tempfile.TemporaryDirectory() as tmp:
        # A real second process against a really-held lock: the exit code
        # is a contract with the supervisor, and a mocked raise would not
        # prove the process leaves with it.
        holder = (
            "import sys; sys.path.insert(0, %r)\n"
            "from vori.storage import bootstrap\n"
            "bootstrap.start()\n"
            "print('held', flush=True)\n"
            "sys.stdin.readline()\n" % str(ROOT)
        )
        env = dict(os.environ, VORI_HOME=tmp, VORI_TRIGGERS="0")
        proc = subprocess.Popen([sys.executable, "-c", holder], env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True)
        try:
            line = proc.stdout.readline().strip()
            check(line == "held", "a holder process is holding the lock", line)

            runner = (
                "import sys; sys.path.insert(0, %r)\n"
                "from vori.session import VoiceSession\n"
                "VoiceSession(text_mode=True, no_ears=True).run()\n" % str(ROOT)
            )
            done = subprocess.run([sys.executable, "-c", runner], env=env,
                                  capture_output=True, text=True, timeout=180)
            check(done.returncode == 2,
                  "the session exits with code 2", f"exit {done.returncode}")
            tail = [ln for ln in (done.stdout + done.stderr).splitlines()
                    if ln.strip()]
            last = tail[-1] if tail else ""
            check("already running" in last,
                  "…and the reason is the last line", repr(last))
        finally:
            try:
                proc.stdin.write("\n")
                proc.stdin.flush()
            except (OSError, ValueError):
                pass
            proc.terminate()
            proc.wait(timeout=30)

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
