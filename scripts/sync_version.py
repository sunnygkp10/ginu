#!/usr/bin/env python3
"""The one version, written into the three files that still hold a copy.

`vori/__init__.py:1` is the version of record (updates-and-distribution
design §1.1). `pyproject.toml:68-69` already derives the wheel's version
from it, and `vori/state/server.py` already imports it for `hello`, so
those two need nothing. Three copies remain and this script owns them:

    vori-desktop/src-tauri/Cargo.toml   [package] version
    vori-web/package.json               top-level "version"
    vori-desktop/package.json           top-level "version"

A fourth copy — `tauri.conf.json`'s `"version"` — was **deleted** rather
than added here (design §1.2): Tauri falls back to `Cargo.toml` when the
field is absent, and a copy that does not exist cannot drift.

    python scripts/sync_version.py            # write all three from __init__.py
    python scripts/sync_version.py --check    # fail if any disagrees

`--check` is the `pnpm build` gate, in the same shape as `package.json:7`'s
`generate:check` — it's what the Windows CodeBuild lane's `pre_build` phase
runs too (`pnpm run version:check`, buildspec_windows_runtime.yml), so a
tree whose Cargo.toml wasn't bumped alongside `vori/__init__.py` fails there
before Rust ever compiles. The one copy that gate used to miss was
`vori-desktop/package.json`: Tauri's bundler never reads it (Cargo.toml is
the only version Tauri consults), so it could drift forever with nothing
red-lighting it. It is enforced here anyway — an unenforced copy is a
landmine for whatever next reads it (an `npm version`, a workspace tool, a
future updater manifest keyed off `package.json`), and "Tauri doesn't read
it today" was never a reason to leave a hand-edit target with no gate on it.
`--check` failing here is the actual fix for a build that "stays on the old
version": the version of record moved and this didn't run, not a number
that needs typing into any one file by hand.

`--check` is the cheap gate; the one that actually catches a build started
some other way is `vori-desktop/src-tauri/build.rs` (§1.3), which panics at
`cargo` time regardless of how the build was started — but it only checks
Cargo.toml against `vori/__init__.py`, so it can't see either package.json.

All three copies are edited textually rather than parsed-and-re-emitted. A
`json.dump` of `package.json` would reformat a file nobody asked it to
touch, and there is no TOML writer in the tree at all; a single anchored
substitution keeps the diff to the one line that changed.
"""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

SOURCE = ROOT / "vori" / "__init__.py"
CARGO_TOML = ROOT / "vori-desktop" / "src-tauri" / "Cargo.toml"
WEB_PACKAGE_JSON = ROOT / "vori-web" / "package.json"
DESKTOP_PACKAGE_JSON = ROOT / "vori-desktop" / "package.json"

#: `__version__ = "0.1.0"` — the same expression `build.rs` reads, and the
#: same one `pyproject.toml`'s hatch version hook matches.
_VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.M)

#: Cargo's `[package]` version, and nothing else in the file. Anchored on
#: the section header so a dependency's own `version = "2.3"` (there are
#: several) can never be the thing that gets rewritten.
_CARGO_RE = re.compile(
    r'(?P<head>^\[package\]\n(?:(?!^\[).*\n)*?version\s*=\s*")'
    r'(?P<version>[^"]*)(?P<tail>")', re.M)

#: A package.json's own version: the first `"version": "…"` at one level of
#: indentation, i.e. a top-level key. A nested `"version"` inside
#: `dependencies` would be indented further and is not matched. Shared by
#: both WEB_PACKAGE_JSON and DESKTOP_PACKAGE_JSON — same shape, same rule.
_PACKAGE_JSON_RE = re.compile(
    r'(?P<head>^  "version"\s*:\s*")(?P<version>[^"]*)(?P<tail>")', re.M)


class Drift(RuntimeError):
    """A derived file disagrees with the version of record."""


def version_of_record() -> str:
    """`vori/__init__.py`'s `__version__`. Read textually, not imported —
    importing `vori` pulls the whole package in, and this script has to run
    from a bare checkout during a build."""
    m = _VERSION_RE.search(SOURCE.read_text(encoding="utf-8"))
    if m is None:
        raise Drift(f"no __version__ in {SOURCE}")
    return m.group(1)


def _rewrite(path: pathlib.Path, pattern: re.Pattern[str],
             version: str, *, check: bool) -> tuple[bool, str]:
    """Returns (changed_or_disagreed, the version currently in the file).

    In `--check` mode nothing is written; the boolean is "this file
    disagrees". Otherwise the boolean is "this file was rewritten"."""
    text = path.read_text(encoding="utf-8")
    m = pattern.search(text)
    if m is None:
        raise Drift(f"no version field found in {path}")
    found = m.group("version")
    if found == version:
        return False, found
    if not check:
        path.write_text(
            text[:m.start()] + m.group("head") + version + m.group("tail")
            + text[m.end():], encoding="utf-8")
    return True, found


def main(argv: list[str]) -> int:
    check = "--check" in argv[1:]
    version = version_of_record()
    disagreed: list[str] = []
    changed: list[str] = []

    for path, pattern in ((CARGO_TOML, _CARGO_RE),
                          (WEB_PACKAGE_JSON, _PACKAGE_JSON_RE),
                          (DESKTOP_PACKAGE_JSON, _PACKAGE_JSON_RE)):
        moved, found = _rewrite(path, pattern, version, check=check)
        rel = path.relative_to(ROOT)
        if not moved:
            continue
        if check:
            disagreed.append(f"  {rel} says {found!r}, "
                             f"vori/__init__.py says {version!r}")
        else:
            changed.append(f"  {rel}: {found} → {version}")

    if disagreed:
        print(f"version drift ({len(disagreed)} file"
              f"{'' if len(disagreed) == 1 else 's'}):", file=sys.stderr)
        for line in disagreed:
            print(line, file=sys.stderr)
        print("\nrun `python scripts/sync_version.py` to fix it.",
              file=sys.stderr)
        return 1

    if check:
        print(f"version in sync at {version}")
        return 0

    if changed:
        print(f"synced to {version}:")
        for line in changed:
            print(line)
    else:
        print(f"already at {version}; nothing to write")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Drift as e:
        print(f"sync_version: {e}", file=sys.stderr)
        sys.exit(2)
