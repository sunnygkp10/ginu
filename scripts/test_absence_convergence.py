#!/usr/bin/env python3
"""The absence vocabulary converged: `vori/capability.py`'s `Absent` is the
only `Absent` there is. `vori/inference/roles.py` (T1.1) and
`vori/platform/select.py` (T2.1) landed the same week from lanes that could
not see each other, and each minted its own `Absent`, `RoleAbsent` /
`CapabilityAbsent`, `is_absent`, `reason_of` and `require`. Before this fix,
an `isinstance` check written against one seam did not see an absence
produced by the other — `report.py` would have needed two code paths for
one fact.

This proves the fix stands, both directions: an absence built through the
inference seam's names is recognised by the platform seam's, and an absence
built through the platform seam's selector is recognised by the inference
seam's — because there is exactly one class underneath both.

Run:  python scripts/test_absence_convergence.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import capability as cap  # noqa: E402
from vori.inference import roles  # noqa: E402
from vori.platform import select, services  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def raises(exc, fn, *a, **kw):
    """(did it raise `exc`, the message)."""
    try:
        fn(*a, **kw)
    except exc as e:
        return True, str(e)
    except Exception as e:  # a different exception is a different bug
        return False, f"raised {type(e).__name__}: {e}"
    return False, "did not raise"


# ---------------------------------------------------------------------------
print("\n\033[1mone class, not two that happen to agree\033[0m")

check("roles.Absent is capability.Absent",
      roles.Absent is cap.Absent)
check("roles.RoleAbsent is capability.CapabilityAbsent — same exception, "
      "the inference seam's old name for it",
      roles.RoleAbsent is cap.CapabilityAbsent)


# ---------------------------------------------------------------------------
print("\n\033[1man absence minted through the inference seam, seen by the "
      "platform seam\033[0m")

role_absence = roles.Absent(roles.ADDRESSING,
                             roles.no_implementation("windows-x64"))
check("capability.is_absent() sees it",
      cap.is_absent(role_absence))
ok, detail = raises(cap.CapabilityAbsent, cap.require, role_absence,
                     door="platform-side door")
check("capability.require() refuses on it, with the reason", ok, detail)
check(".capability reads the value it was minted with",
      role_absence.capability == roles.ADDRESSING)


# ---------------------------------------------------------------------------
print("\n\033[1man absence minted through the platform seam, seen by the "
      "inference seam\033[0m")

sel = select.choose(services.SECRETS, table={services.SECRETS: {}},
                     target="plan9-x64")
service_absence = sel.slot
check("select.choose() on a target with no candidates produces a declared "
      "Absent", cap.is_absent(service_absence))
check("roles.is_absent() sees it",
      roles.is_absent(service_absence))
check(".role reads .capability — the alias for callers already written "
      "against the inference seam",
      service_absence.role == services.SECRETS)
ok, detail = raises(roles.RoleAbsent, roles.require, service_absence,
                     door="inference-side door")
check("roles.require() refuses on it (RoleAbsent is CapabilityAbsent)",
      ok, detail)


# ---------------------------------------------------------------------------
passed, total = sum(_results), len(_results)
print(f"\n  \033[1m{passed}/{total} passed\033[0m")
sys.exit(0 if passed == total else 1)
