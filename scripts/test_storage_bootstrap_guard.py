#!/usr/bin/env python3
"""storage/guard — `bootstrap.start()` refuses to boot a test against the
real vault (B9).

Guards:
  - VORI_HOME unset, entry point looks like a test → BootstrapRefused,
    before any git check or filesystem write happens
  - VORI_ALLOW_REAL_HOME=1 is the explicit escape hatch

This file must never let a real boot happen, guard present or not:
`paths.home` is monkeypatched to a throwaway sandbox directory for the
whole run, so even a deleted guard would land bootstrap on the decoy, not
on ~/.vori.

Run:  python scripts/test_storage_bootstrap_guard.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.storage import bootstrap, paths

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    print("guard: bootstrap.start() vs. an unset VORI_HOME")

    sandbox = tempfile.TemporaryDirectory()
    real_home_fn = paths.home
    # Stands in for ~/.vori everywhere bootstrap resolves a path. If the
    # guard under test were missing, a boot would land here, never on the
    # real vault.
    paths.home = lambda: Path(sandbox.name) / "decoy-home"

    prior_vori_home = os.environ.pop("VORI_HOME", None)
    prior_allow = os.environ.pop("VORI_ALLOW_REAL_HOME", None)
    try:
        try:
            bootstrap.start(skip_lock=True)
            check("refuses when VORI_HOME is unset", False)
        except bootstrap.BootstrapRefused as e:
            check("refuses when VORI_HOME is unset", "VORI_HOME" in str(e), str(e))

        os.environ["VORI_ALLOW_REAL_HOME"] = "1"
        try:
            report = bootstrap.start(skip_lock=True)
            check("VORI_ALLOW_REAL_HOME=1 lets it through", report is not None)
        except bootstrap.BootstrapRefused as e:
            check("VORI_ALLOW_REAL_HOME=1 lets it through", False, str(e))
        finally:
            os.environ.pop("VORI_ALLOW_REAL_HOME", None)

        os.environ["VORI_HOME"] = str(Path(sandbox.name) / "explicit-home")
        try:
            report = bootstrap.start(skip_lock=True)
            check("an explicit VORI_HOME also lets it through", report is not None)
        finally:
            os.environ.pop("VORI_HOME", None)
    finally:
        paths.home = real_home_fn
        sandbox.cleanup()
        if prior_vori_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = prior_vori_home
        if prior_allow is None:
            os.environ.pop("VORI_ALLOW_REAL_HOME", None)
        else:
            os.environ["VORI_ALLOW_REAL_HOME"] = prior_allow

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
