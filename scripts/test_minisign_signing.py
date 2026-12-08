#!/usr/bin/env python3
"""minisign really signs and verifies SHA256SUMS (tasks.md 6.4, FR-20).

Everything else in this project's signing story is either mocked (the
rehearsal path in `scripts/test_release.py`) or waits on the user's real key
(task 6.1). This is the one place a real minisign binary actually signs and
verifies something, so it is the only test that can catch "the command
line shape release.py uses doesn't work against the real tool" — which is
exactly what it caught once already: `minisign -S` does not read
`MINISIGN_PASSWORD` (fixed in `scripts/release.py`'s `step_checksums`,
which now pipes the password over stdin instead).

The keypair is generated fresh into a `tempfile.TemporaryDirectory`,
deleted automatically when the `with` block exits — nothing this test
touches is ever written into the repo.

A test that only proves the happy path proves nothing (the task's own
words), so this also proves three ways verification must fail: a
byte flipped in the signed file, a byte flipped in the signature, and
checking against a key that never signed anything here.

Run:  python3 scripts/test_minisign_signing.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def generate_keypair(tmp: Path, name: str, password: str) -> tuple[Path, Path]:
    """Mirrors `pnpm tauri signer generate`'s output shape: a
    password-protected Ed25519 keypair. `-G`'s prompts go over stdin —
    the same non-interactive path `step_checksums` relies on for signing.
    """
    pub, sec = tmp / f"{name}.pub", tmp / f"{name}.key"
    proc = subprocess.run(
        ["minisign", "-G", "-f", "-p", str(pub), "-s", str(sec)],
        input=f"{password}\n{password}\n", text=True, capture_output=True)
    check(f"generates a throwaway keypair ({name})", proc.returncode == 0,
          proc.stdout + proc.stderr)
    return pub, sec


def sign(sums: Path, sec: Path, password: str) -> subprocess.CompletedProcess:
    """The exact shape `scripts/release.py`'s `step_checksums` uses:
    `minisign -Sm <file> -s <key>`, password over stdin, default sig path."""
    return subprocess.run(
        ["minisign", "-Sm", str(sums), "-s", str(sec)],
        input=f"{password}\n", text=True, capture_output=True)


def verify(sums: Path, sig: Path, pub: Path) -> subprocess.CompletedProcess:
    """The exact shape `_verify_own_signature` uses, and FR-20's acceptance
    line: `minisign -Vm SHA256SUMS -x SHA256SUMS.minisig`."""
    return subprocess.run(
        ["minisign", "-Vm", str(sums), "-x", str(sig), "-p", str(pub)],
        capture_output=True, text=True)


def main() -> int:
    if shutil.which("minisign") is None:
        check("minisign is on PATH", False,
              "install it — `brew install minisign`, or see "
              "https://jedisct1.github.io/minisign/ for a direct binary. "
              "Task 6.4 cannot be proven without the real tool.")
        print(f"\n  {FAILED} failed")
        return 1

    with tempfile.TemporaryDirectory(prefix="vori-minisign-test-") as td:
        tmp = Path(td)
        password = "vori-test-password-never-reused-nor-written-anywhere-else"

        print("generate")
        pub, sec = generate_keypair(tmp, "throwaway", password)
        other_pub, _ = generate_keypair(tmp, "unrelated", password)

        print("sign a SHA256SUMS-shaped file")
        sums = tmp / "SHA256SUMS"
        sums.write_text(
            "a" * 64 + "  vori-0.2.0-aarch64.dmg\n"
            + "b" * 64 + "  vori-0.2.0-aarch64.app.tar.gz\n",
            encoding="utf-8")
        signed = sign(sums, sec, password)
        sig = tmp / "SHA256SUMS.minisig"
        check("signing succeeds", signed.returncode == 0, signed.stdout + signed.stderr)
        check("it writes the signature at the default <file>.minisig path",
              sig.exists())

        print("verify — the happy path")
        good = verify(sums, sig, pub)
        check("a genuine signature verifies against the matching public key",
              good.returncode == 0, good.stdout + good.stderr)

        print("verify — three ways it must FAIL")
        original_sums = sums.read_bytes()
        tampered = bytearray(original_sums)
        tampered[0] ^= 0xFF
        sums.write_bytes(bytes(tampered))
        bad_content = verify(sums, sig, pub)
        check("a single flipped byte in the signed file fails verification",
              bad_content.returncode != 0, bad_content.stdout + bad_content.stderr)
        sums.write_bytes(original_sums)  # restore for the next case

        original_sig = sig.read_bytes()
        tampered_sig = bytearray(original_sig)
        tampered_sig[-1] ^= 0xFF
        sig.write_bytes(bytes(tampered_sig))
        bad_sig = verify(sums, sig, pub)
        check("a single flipped byte in the signature fails verification",
              bad_sig.returncode != 0, bad_sig.stdout + bad_sig.stderr)
        sig.write_bytes(original_sig)  # restore for the next case

        wrong_key = verify(sums, sig, other_pub)
        check("verifying against a key that never signed this fails",
              wrong_key.returncode != 0, wrong_key.stdout + wrong_key.stderr)

        print("the untampered pair still verifies (the tamper checks above "
              "restored state rather than just happening to fail)")
        final = verify(sums, sig, pub)
        check("clean once more", final.returncode == 0, final.stdout + final.stderr)

    check("the temp directory (and both throwaway keypairs) is gone",
          not tmp.exists())

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
