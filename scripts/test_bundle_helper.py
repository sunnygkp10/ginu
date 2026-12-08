#!/usr/bin/env python3
"""scripts/bundle_helper.py refuses loudly rather than ship a bundle without aec_io.

    python scripts/test_bundle_helper.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bundle_helper as bh  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    FAILED += not ok


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        app = tmp / "Ginu.app"
        (app / "Contents/MacOS").mkdir(parents=True)

        bh.SRC = tmp / "no.swift"           # nothing to compile
        bh.INSTALLED = tmp / "no-install"   # nothing installed
        os.environ.pop(bh.ENV, None)
        try:
            bh.install(app)
            check("no source, no install, no override refuses", False)
        except bh.HelperUnavailable as e:
            check("no source, no install, no override refuses", True)
            check("...saying what to do", bh.ENV in str(e) and "aec_io" in str(e))
        check("...and leaves no helper behind",
              not (app / "Contents/MacOS/aec_io").exists())

        os.environ[bh.ENV] = str(tmp / "missing")
        try:
            bh.install(app)
            check("a bad $VORI_AEC_IO refuses rather than falling through", False)
        except bh.HelperUnavailable:
            check("a bad $VORI_AEC_IO refuses rather than falling through", True)

        fake = tmp / "fake_aec_io"
        fake.write_bytes(b"\xcf\xfa\xed\xfe stand-in")
        os.environ[bh.ENV] = str(fake)
        real, sys.platform = sys.platform, "linux"  # a fake app cannot be codesigned
        try:
            origin = bh.install(app)
        finally:
            sys.platform = real
        check("$VORI_AEC_IO is copied into Contents/MacOS",
              (app / "Contents/MacOS/aec_io").read_bytes() == fake.read_bytes()
              and bh.ENV in origin)
    print("\n  all passed" if not FAILED else f"\n  {FAILED} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
