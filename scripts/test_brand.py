#!/usr/bin/env python3
"""The brand constants and the old-name leak scanner (vori → Ginu rename).

  §1  `vori/brand.py` and `vori-web/src/brand.ts` carry the same values, and
      none of them names the old product.
  §2  `scripts/brand_leaks.sh`, run with the real allowlist on a scratch tree,
      reports the old name where a person would see it (prose, hosts, the
      `vori://start` deep link, the desktop binary, a keychain ref) and leaves
      alone the names the rename keeps (VORI_*, ~/.vori, @vori/*, CSS
      classes, storage keys, Tauri event names, the package's own paths,
      comments and docstrings). It exits 1 on a leak, 0 clean, 2 on misuse.

Run:  python scripts/test_brand.py
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from vori import brand  # noqa: E402

SCANNER = REPO / "scripts" / "brand_leaks.sh"
ALLOWLIST = REPO / "scripts" / "brand-allowlist.txt"

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'ok ' if ok else 'FAIL'} {what}")
    if not ok:
        FAILS.append(what)


def _python_values() -> list[str]:
    out: list[str] = []
    for name, value in vars(brand).items():
        if not name.isupper() or name == "LEGACY_AUTOSTART_LABELS":
            continue  # the legacy labels are Mac-only cleanup, not public names
        if isinstance(value, str):
            out.append(value)
        elif isinstance(value, tuple):
            out.extend(value)
        elif isinstance(value, dict):
            out.extend(value.values())
    return out


def constants() -> None:
    print("§1 brand constants")
    ts = (REPO / "vori-web" / "src" / "brand.ts").read_text()
    ts = ts.replace("${SITE_ORIGIN}", "https://ginu.ai").replace("${SITE_HOST}", "ginu.ai")
    literals = set(re.findall(r"['`]([^'`\n]*)['`]", ts))
    missing = [v for v in _python_values() if v not in literals]
    check(not missing, f"every brand.py value is in brand.ts (missing: {missing})")
    old = [v for v in _python_values() if "vori" in v.lower()]
    check(not old, f"no brand value names the old product ({old})")
    check(brand.dmg_name("1.0.0", "aarch64") == "Ginu-1.0.0-aarch64.dmg", "dmg name")
    check(brand.dmg_volume_name("1.0.0") == "Ginu 1.0.0", "dmg volume name")
    check(
        brand.OAUTH_CALLBACKS["github"] == "https://ginu.ai/api/auth/callback/github",
        "OAuth callback",
    )


KEPT = """\
const model = process.env.VORI_MODEL;
window.__voriNative?.post();
import { x } from '@vori/protocol';
const dir = '~/.vori/logs';
<div className="vori-tap-min" data-theme='vori'>
localStorage.getItem('vori.view.v1');
tauriEvent.listen('vori://supervisor');
see vori/session.py and vori/state/ for the package
const agent = 'vori:agents/scribe';
// a comment that says vori is fine
/* and a block
   comment about vori */
"""

LEAKS = """\
<h1>Welcome to vori</h1>
fetch('https://remote.vori.dev/r/x');
open('vori://start');
kill('vori-desktop.exe');
const KEY = 'vori/account/session';
"""

PY = '''\
"""vori module docstring."""
def f():
    """What vori does."""
    # vori comment
    PROMPT = """
You are vori.
"""
def g():
    """Two lines,
    both about vori.
    """
    return "vori said so"
'''


def _scan(root: Path, *paths: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(root / "scripts" / "brand_leaks.sh"), *paths],
        capture_output=True, text=True, cwd=root, timeout=60,
    )


def scanner() -> None:
    print("§2 leak scanner")
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "scripts").mkdir()
        shutil.copy(SCANNER, root / "scripts" / "brand_leaks.sh")
        shutil.copy(ALLOWLIST, root / "scripts" / "brand-allowlist.txt")
        (root / "vori" / "state").mkdir(parents=True)
        (root / "web").mkdir()
        (root / "web" / "kept.tsx").write_text(KEPT)
        (root / "web" / "leaks.tsx").write_text(LEAKS)

        r = _scan(root, "web")
        lines = r.stdout.splitlines()
        check(r.returncode == 1, f"a leak exits 1 (got {r.returncode}: {r.stderr.strip()})")
        check(
            all(line.startswith("web/leaks.tsx:") for line in lines),
            f"no kept name is reported ({[l for l in lines if 'kept' in l]})",
        )
        check(
            [int(line.split(":")[1]) for line in lines] == [1, 2, 3, 4, 5],
            f"every leak is reported ({lines})",
        )
        check("5 leaking line(s) in 1 file(s)" in r.stderr, "summary counts lines and files")

        (root / "vori" / "mod.py").write_text(PY)
        r = _scan(root, "vori")
        check(
            r.stdout.splitlines() == [
                "vori/mod.py:6: You are vori.",
                'vori/mod.py:12: return "vori said so"',
            ],
            f"docstrings and comments pass, a prompt does not ({r.stdout!r})",
        )
        check("Use of" not in r.stderr, f"no perl warnings ({r.stderr[:200]!r})")

        (root / "a.ts").write_text("// vori\n")
        check(_scan(root, "a.ts").returncode == 0, "a comment is not a leak")
        check(_scan(root, "--comments", "a.ts").returncode == 1, "--comments counts it")

        (root / "notes").mkdir()
        (root / "notes" / "n.md").write_text("vori\n")
        (root / "LICENSE").write_text("VORI PROPRIETARY LICENCE\n")
        (root / "ok.md").write_text("Ginu listens.\n")
        r = _scan(root, "notes", "LICENSE", "ok.md")
        check(r.returncode == 0 and r.stdout == "", "notes/ and legal paths are skipped; clean exits 0")

        check(_scan(root).returncode == 2, "no path exits 2")
        check(_scan(root, "no-such-path").returncode == 2, "a missing path exits 2")


def main() -> int:
    print("brand constants and leak scanner")
    constants()
    scanner()
    if FAILS:
        print(f"\n{len(FAILS)} failed:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\nall good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
