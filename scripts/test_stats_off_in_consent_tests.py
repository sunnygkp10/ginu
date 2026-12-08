#!/usr/bin/env python3
"""Any script that records reporting consent in a booted session must switch stats off.

`test_fresh_home_boot.py` sent `onboarding_accept(reporting_enabled=True)` on a
fresh scratch home and posted six synthetic devices into the real stats table.
Consent is the only other gate, so a test that grants it has to disable the
sender (`CFG.STATS = False`) or it delivers to production.

Run:  python3 scripts/test_stats_off_in_consent_tests.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ME = Path(__file__).resolve()
CONSENT = re.compile(r"reporting_enabled\s*=\s*True")
STATS_OFF = re.compile(r"CFG\.STATS\s*=\s*False|VORI_STATS[\"']?\]?\s*(=|,)\s*[\"']0[\"']")


def offenders() -> list[str]:
    bad = []
    for path in sorted(SCRIPTS.glob("test_*.py")):
        if path.resolve() == ME:
            continue
        text = path.read_text(encoding="utf-8")
        if "onboarding_accept" in text and CONSENT.search(text) and not STATS_OFF.search(text):
            bad.append(path.name)
    return bad


def main() -> int:
    bad = offenders()
    if bad:
        print("FAIL: records reporting consent without disabling stats:", ", ".join(bad))
        return 1
    print("ok: every consent-recording test disables stats")
    return 0


if __name__ == "__main__":
    sys.exit(main())
