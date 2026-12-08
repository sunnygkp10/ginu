#!/usr/bin/env python3
"""Build `native/aec_io` — the one place a source checkout compiles it.

Speaker mode's canceller lives in a Swift helper (`native/aec_io.swift`,
driven by `vori/platform/darwin/audio.py`). Until T2.6 that helper was
compiled on first use, inside `ensure_helper`, which is fatal in a shipped
app three separate ways — no `swiftc` on an end-user Mac, a broken
code-signature seal, and an ad-hoc signature that notarisation rejects
(FR-34, NFR-7, updates-and-distribution §5.4). So the packaged branch
became the only branch, and the compile moved out here: a developer runs
this once, a release runs `scripts/release.py`'s `step_helper`, and
nothing builds anything at runtime.

    python scripts/build_helper.py            # build if missing or stale
    python scripts/build_helper.py --force    # build regardless
    python scripts/build_helper.py --check    # say what it would do, build
                                              # nothing, exit non-zero if stale

The invocation is the one `aec.py` used, unchanged. The
`-sectcreate __TEXT __info_plist` line is not decoration: TCC only draws a
microphone prompt for a binary that can quote a usage string out of an
Info.plist bound into its `__TEXT` segment, and without it the capture
stream comes back as silent zeros with no dialog ever shown.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.platform.darwin import audio  # noqa: E402


def stale() -> bool:
    """Is the built helper missing, or older than either input?"""
    if not os.path.exists(audio.HELPER_BIN):
        return True
    newest = max((os.path.getmtime(p)
                  for p in (audio.HELPER_SRC, audio.HELPER_PLIST)
                  if os.path.exists(p)), default=0.0)
    return os.path.getmtime(audio.HELPER_BIN) < newest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true",
                    help="rebuild even when the binary is up to date")
    ap.add_argument("--check", action="store_true",
                    help="report only; exit 1 if a build is needed")
    args = ap.parse_args()

    if sys.platform != "darwin":
        print(f"the AEC helper is macOS-only (this is {sys.platform})")
        return 1
    for path in (audio.HELPER_SRC, audio.HELPER_PLIST):
        if not os.path.exists(path):
            print(f"missing source: {path}")
            return 1

    needed = stale()
    if args.check:
        print(f"{audio.HELPER_BIN}: "
              + ("needs building" if needed else "up to date"))
        return 1 if needed else 0
    if not needed and not args.force:
        print(f"{audio.HELPER_BIN}: up to date")
        return 0

    try:
        proc = subprocess.run(
            [
                "swiftc", "-O", audio.HELPER_SRC, "-o", audio.HELPER_BIN,
                "-Xlinker", "-sectcreate",
                "-Xlinker", "__TEXT", "-Xlinker", "__info_plist",
                "-Xlinker", audio.HELPER_PLIST,
            ],
            capture_output=True, text=True,
        )
    except FileNotFoundError as e:
        print(f"no Swift toolchain found: {e}\n"
              f"  install the Xcode command line tools: xcode-select --install")
        return 1
    if proc.returncode != 0:
        print("could not build the AEC helper "
              "(needs Xcode command line tools):\n" + proc.stderr[-2000:])
        return 1

    # swiftc leaves a linker-signed ad-hoc signature whose identifier is the
    # filename. Re-sign with a fixed identifier so the microphone grant is at
    # least tied to a stable name rather than whatever the linker chose. A
    # release re-signs this with the Developer ID inside the bundle; ad-hoc is
    # a developer's build only, and never ships.
    signed = subprocess.run(
        ["codesign", "--force", "--sign", "-",
         "--identifier", audio.HELPER_ID, audio.HELPER_BIN],
        capture_output=True, text=True,
    )
    if signed.returncode != 0:
        print("built, but could not re-sign with a stable identifier — the "
              "microphone grant will key to whatever the linker chose:\n"
              + signed.stderr[-800:])

    print(f"built {audio.HELPER_BIN} ({audio.HELPER_ID})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
