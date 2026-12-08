#!/usr/bin/env python3
"""Build `native/tmux/tmux` — the copy vori bundles inside a Mac build so a
clean machine's Prerequisites screen never reports tmux missing (macprereq).

    python scripts/build_tmux.py            # build if missing or stale
    python scripts/build_tmux.py --force    # build regardless
    python scripts/build_tmux.py --check    # say what it would do, build
                                             # nothing, exit non-zero if stale

Mirrors `build_helper.py`'s shape — a developer runs this once, a release
runs the same recipe from `scripts/release.py`'s `step_tmux` (which imports
`build()` from here rather than duplicating the multi-step configure/make
pipeline the way `step_helper` duplicates the AEC helper's one-line
`swiftc` — this recipe is long enough that a second copy would drift).

## What ships, and why nothing here is GPL
- **tmux** itself: ISC ("Permission to use, copy, modify, and distribute
  this software for any purpose with or without fee...", `COPYING` in the
  tarball) — the one thing this script actually links vori to at runtime.
- **libevent**, statically linked (`libevent.a`): 3-clause BSD.
- **utf8proc**, statically linked (`libutf8proc.a`, built from source
  here — Homebrew ships it as a dylib only): MIT, plus a permissive
  Unicode-data notice for `utf8proc_data.c`. `--enable-utf8proc` is what
  the vendor's own `configure` recommends for correct emoji/wide-character
  handling on macOS (`--disable-utf8proc` is the alternative it offers;
  bundling the tiny static lib was cheaper than living with the "poor"
  Unicode support it warned about otherwise).
- **ncurses**: measured (real arm64 build), the *linked*
  binary depends on `/usr/lib/libncurses.5.4.dylib` — macOS's own base-
  system copy, present on every Mac as part of the OS, not something this
  script fetches or ships. `NCURSES_LIBS` below points `configure` at
  Homebrew's static archive for the *build*, but tmux's own `configure.ac`
  resolves the actual link-time `-lncurses` search independently of that
  variable (measured; not a documented contract) and macOS's own linker
  search path wins. Recorded here rather than silently relied upon: if a
  future tmux or toolchain version changes that resolution and the build
  starts requiring Homebrew's ncurses, this stops being true and
  `THIRD_PARTY_NOTICES.md`'s ncurses entry stops being optional.
- Full text of all of the above: `THIRD_PARTY_NOTICES.md` (repo root).

`otool -L` on the built binary is the actual proof, not this docstring —
`build()` runs it and refuses to ship a binary that names anything outside
`/usr/lib/` and `/System/` (a Homebrew dylib path leaking in would mean the
binary silently depends on this machine's Homebrew layout, which the next
Mac it runs on will not have).

Nothing here compiles or fetches anything from inside a shipped app
(NFR-7's rule for the AEC helper applies here too): a release runs this at
build time; the packaged binary is what ships.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import Callable

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE_TMUX_DIR = REPO_ROOT / "native" / "tmux"
OUT_BIN = NATIVE_TMUX_DIR / "tmux"

#: Pinned, verified against a real arm64 Mac build (see this
#: file's docstring and the release runbook). Bumping either version means
#: re-running the build once by hand, reading the new tarball's licence
#: file for a change, and updating the sha256 here — never trust-on-first-
#: use inside a release.
TMUX_VERSION = "3.4"
TMUX_SHA256 = "551ab8dea0bf505c0ad6b7bb35ef567cdde0ccb84357df142c254f35a23e19aa"
TMUX_URL = (f"https://github.com/tmux/tmux/releases/download/"
           f"{TMUX_VERSION}/tmux-{TMUX_VERSION}.tar.gz")

UTF8PROC_VERSION = "2.9.0"
UTF8PROC_SHA256 = "bd215d04313b5bc42c1abedbcb0a6574667e31acee1085543a232204e36384c4"
UTF8PROC_URL = (f"https://github.com/JuliaStrings/utf8proc/releases/download/"
                f"v{UTF8PROC_VERSION}/utf8proc-{UTF8PROC_VERSION}.tar.gz")

#: Every non-system path the final binary may depend on. Anything else in
#: `otool -L`'s output means a Homebrew (or other developer-machine) dylib
#: leaked into the link and the binary would break on a Mac without it.
_ALLOWED_DYLIB_PREFIXES = ("/usr/lib/", "/System/")


class BuildError(RuntimeError):
    pass


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch(url: str, sha256: str, dest: pathlib.Path, *, say: Callable[[str], None]) -> None:
    say(f"fetching {url}")
    subprocess.run(["curl", "-fsSL", "-o", str(dest), url, "--max-time", "120"],
                   check=True)
    got = _sha256(dest)
    if got != sha256:
        raise BuildError(
            f"{dest.name}: sha256 {got} does not match the pin {sha256} — "
            f"refusing to build from an unverified download")


def _brew_prefix(formula: str) -> str:
    try:
        out = subprocess.run(["brew", "--prefix", formula], capture_output=True,
                             text=True, timeout=15, check=True)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        raise BuildError(
            f"`brew --prefix {formula}` failed — install it with "
            f"`brew install {formula}` before building tmux: {e}") from None
    return out.stdout.strip()


def _check_dylibs(binary: pathlib.Path, *, say: Callable[[str], None]) -> None:
    """Refuse a binary that would depend on this machine's own Homebrew (or
    any other non-system) layout — the whole point of bundling is that the
    next Mac has none of that."""
    out = subprocess.run(["otool", "-L", str(binary)], capture_output=True,
                         text=True, check=True).stdout
    lines = [ln.strip().split(" ", 1)[0] for ln in out.splitlines()[1:] if ln.strip()]
    bad = [ln for ln in lines if not ln.startswith(_ALLOWED_DYLIB_PREFIXES)]
    if bad:
        raise BuildError(
            "the built tmux depends on binaries outside /usr/lib and "
            "/System — it would break on a Mac without this exact "
            "developer setup:\n  " + "\n  ".join(bad))
    say("otool -L: " + ", ".join(lines))


def build(work_dir: pathlib.Path, *, say: Callable[[str], None] = print) -> pathlib.Path:
    """Fetch, verify and build tmux; return the path to the built binary
    (inside `work_dir`, uncopied and unsigned — the caller places and signs
    it). Raises `BuildError` on anything that should stop a release."""
    if sys.platform != "darwin":
        raise BuildError(f"tmux is bundled for macOS only (this is {sys.platform})")
    for tool in ("curl", "make", "cc", "otool", "codesign"):
        if shutil.which(tool) is None:
            raise BuildError(f"{tool!r} is required to build tmux and is not on PATH")

    libevent_prefix = _brew_prefix("libevent")
    ncurses_prefix = _brew_prefix("ncurses")

    work_dir.mkdir(parents=True, exist_ok=True)
    tmux_tarball = work_dir / f"tmux-{TMUX_VERSION}.tar.gz"
    _fetch(TMUX_URL, TMUX_SHA256, tmux_tarball, say=say)
    utf8proc_tarball = work_dir / f"utf8proc-{UTF8PROC_VERSION}.tar.gz"
    _fetch(UTF8PROC_URL, UTF8PROC_SHA256, utf8proc_tarball, say=say)

    with tarfile.open(tmux_tarball) as tf:
        tf.extractall(work_dir, filter="data")
    with tarfile.open(utf8proc_tarball) as tf:
        tf.extractall(work_dir, filter="data")
    tmux_src = work_dir / f"tmux-{TMUX_VERSION}"
    utf8proc_src = work_dir / f"utf8proc-{UTF8PROC_VERSION}"

    say("building utf8proc (static)")
    subprocess.run(["make", "libutf8proc.a"], cwd=utf8proc_src, check=True,
                   capture_output=True)
    utf8proc_lib = utf8proc_src / "libutf8proc.a"
    if not utf8proc_lib.exists():
        raise BuildError("utf8proc build did not produce libutf8proc.a")

    say("configuring tmux")
    # `NCURSES_LIBS` is passed for completeness (and to document intent) but
    # measured NOT to be what the final link uses (see this file's
    # docstring) — tmux's own `configure.ac` resolves `-lncurses` through
    # its own AC_SEARCH_LIBS check, independent of this variable, and
    # macOS's linker search path resolves that to the OS's own
    # `/usr/lib/libncurses.5.4.dylib`. `_check_dylibs` is the real guard.
    configure = subprocess.run(
        ["./configure", "--enable-utf8proc",
         f"LIBEVENT_CFLAGS=-I{libevent_prefix}/include",
         f"LIBEVENT_LIBS={libevent_prefix}/lib/libevent.a",
         f"NCURSES_CFLAGS=-I{ncurses_prefix}/include",
         f"NCURSES_LIBS={ncurses_prefix}/lib/libncurses.a",
         f"LIBUTF8PROC_CFLAGS=-I{utf8proc_src}",
         f"LIBUTF8PROC_LIBS={utf8proc_lib}"],
        cwd=tmux_src, capture_output=True, text=True,
    )
    if configure.returncode != 0:
        raise BuildError("tmux ./configure failed:\n" + configure.stdout[-4000:]
                         + configure.stderr[-4000:])

    say("building tmux")
    made = subprocess.run(["make", f"-j{os.cpu_count() or 2}"], cwd=tmux_src,
                          capture_output=True, text=True)
    if made.returncode != 0:
        raise BuildError("tmux make failed:\n" + made.stdout[-4000:] + made.stderr[-4000:])

    built = tmux_src / "tmux"
    if not built.exists():
        raise BuildError("make succeeded but tmux_src/tmux is missing")
    _check_dylibs(built, say=say)

    version = subprocess.run([str(built), "-V"], capture_output=True, text=True,
                             timeout=5.0, check=True).stdout.strip()
    say(f"built {version}")
    return built


def stale() -> bool:
    return not OUT_BIN.exists()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true",
                    help="rebuild even when a binary already exists")
    ap.add_argument("--check", action="store_true",
                    help="report only; exit 1 if a build is needed")
    args = ap.parse_args()

    needed = stale()
    if args.check:
        print(f"{OUT_BIN}: " + ("needs building" if needed else "up to date"))
        return 1 if needed else 0
    if not needed and not args.force:
        print(f"{OUT_BIN}: up to date")
        return 0

    NATIVE_TMUX_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vori-build-tmux-") as tmp:
        try:
            built = build(pathlib.Path(tmp), say=print)
        except BuildError as e:
            print(f"could not build tmux: {e}")
            return 1
        shutil.copy2(built, OUT_BIN)
        os.chmod(OUT_BIN, 0o755)

    # Ad-hoc, same as build_helper.py's dev convenience — a release re-signs
    # this with the real Developer ID inside the bundle; ad-hoc never ships.
    signed = subprocess.run(["codesign", "--force", "--sign", "-", str(OUT_BIN)],
                            capture_output=True, text=True)
    if signed.returncode != 0:
        print("built, but could not ad-hoc sign it:\n" + signed.stderr[-800:])

    print(f"built {OUT_BIN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
