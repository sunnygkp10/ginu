#!/usr/bin/env python3
"""Put `aec_io` into a locally built Ginu.app — or refuse.

`pnpm tauri build` on its own produces a bundle with no
`Contents/MacOS/aec_io`: the helper is added by `scripts/release.py`
(`step_helper` / `step_app`), which a local build does not run. Without it
speaker mode has no echo canceller and the echo filter bins the user's own
speech. So a local build runs this after `pnpm tauri build`:

    python scripts/bundle_helper.py path/to/Ginu.app

The helper comes from, in order:
  1. `$VORI_AEC_IO`, a path to a built helper (taken as given — and if it
     is set but unusable that is an error, not a reason to try the rest);
  2. `swiftc`, from `native/aec_io.swift` (the release invocation);
  3. the installed `/Applications/Ginu.app/Contents/MacOS/aec_io`.
If none is available it exits 1 saying so. It never leaves a bundle
without the helper and says nothing.

The outer bundle is re-sealed ad hoc afterwards, since adding a file breaks
the seal. That is right for a local build and wrong for a release — a
release goes through `scripts/release.py`, which signs inside-out.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "native" / "aec_io.swift"
PLIST = REPO / "native" / "Info.plist"
INSTALLED = Path("/Applications/Ginu.app/Contents/MacOS/aec_io")
ENV = "VORI_AEC_IO"


class HelperUnavailable(Exception):
    pass


def _compile(out: Path) -> str | None:
    """Build the helper to `out`; return why not, or None on success."""
    if shutil.which("swiftc") is None:
        return "swiftc not found (xcode-select --install)"
    proc = subprocess.run(
        ["swiftc", "-O", str(SRC), "-o", str(out),
         "-Xlinker", "-sectcreate", "-Xlinker", "__TEXT",
         "-Xlinker", "__info_plist", "-Xlinker", str(PLIST)],
        capture_output=True, text=True)
    if proc.returncode != 0:
        return "swiftc failed:\n" + proc.stderr[-1500:]
    return None


def obtain(workdir: Path) -> tuple[Path, str]:
    """Return (helper path, where it came from) or raise HelperUnavailable."""
    override = os.environ.get(ENV)
    if override:
        p = Path(override)
        if not p.is_file():
            raise HelperUnavailable(f"${ENV}={override} is not a file")
        return p, f"${ENV}"
    tried = []
    if SRC.exists() and PLIST.exists():
        out = workdir / "aec_io"
        why = _compile(out)
        if why is None:
            return out, "built from native/aec_io.swift"
        tried.append(why)
    else:
        tried.append(f"source missing: {SRC} / {PLIST}")
    if INSTALLED.is_file():
        return INSTALLED, f"copied from {INSTALLED}"
    tried.append(f"{INSTALLED} does not exist")
    raise HelperUnavailable(
        "cannot obtain the AEC helper (aec_io); a bundle without it has no "
        "echo cancellation. Tried:\n  - " + "\n  - ".join(tried)
        + f"\nSet ${ENV} to a built aec_io, or install Xcode command line tools.")


def install(app: Path) -> str:
    if app.suffix != ".app" or not (app / "Contents").is_dir():
        raise HelperUnavailable(f"{app} is not a .app bundle")
    with tempfile.TemporaryDirectory() as tmp:
        src, origin = obtain(Path(tmp))
        dest = app / "Contents" / "MacOS" / "aec_io"
        shutil.copy2(src, dest)
    dest.chmod(0o755)
    if not dest.is_file() or dest.stat().st_size == 0:
        raise HelperUnavailable(f"{dest} is missing or empty after the copy")
    if sys.platform == "darwin":
        # A freshly linked helper is ad-hoc signed by the linker with the
        # right identifier; one copied from an install keeps its own seal.
        subprocess.run(["codesign", "--force", "--sign", "-", str(app)],
                       check=True, capture_output=True)
    return origin


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    try:
        origin = install(Path(argv[1]))
    except HelperUnavailable as e:
        print(f"bundle_helper: {e}", file=sys.stderr)
        return 1
    print(f"bundle_helper: aec_io in {argv[1]} ({origin})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
