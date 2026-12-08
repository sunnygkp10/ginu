#!/usr/bin/env python
"""Every model an engine names declares its context window.

The context swap sizes its bands as fractions of the running model's window
(vori/context.py). A registered model with no declared window would be
measured against the smallest window instead — safe, but a silent default
this test exists to catch at registration time.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import models  # noqa: E402

bad = []
for name, a in models.REGISTRY.items():
    named = set(a.tiers.values()) | set(a.roles.values())
    for m in sorted(named):
        w = a.context_windows.get(m)
        ok = isinstance(w, int) and w >= 8_000
        print(f"  {'ok' if ok else 'FAIL'}  {name}/{m}: {w}")
        if not ok:
            bad.append(f"{name}/{m}")
    for m in a.context_windows:
        if m not in named:
            bad.append(f"{name}/{m} declared but not a tier/role model")
# the checker goes red on a registry row missing one
fake = models.Adapter(name="x", tiers={"light": "m1"}, roles={"main": "m1"})
if set(fake.tiers.values()) - set(fake.context_windows):
    print("  ok  checker flags an undeclared model")
else:
    bad.append("checker blind to an undeclared model")
sys.exit(1 if bad else 0)
