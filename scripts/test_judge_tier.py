#!/usr/bin/env python3
"""T11 (permission-modes design §4.2): `models.JUDGE` resolves to the
STANDARD tier on every registered engine — chosen, never inherited — and
runs at low effort on Codex. Completeness check in the style of
test_engine_memory_sources.py: an engine registered without a standard tier
has no judge, and this fails the build rather than letting the judge
silently fall back to some other model.

    python scripts/test_judge_tier.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import models  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe judge tier, on every engine\033[0m\n")
    check(models.JUDGE not in models.ROLES,
          "the judge is not a user-facing role (no Settings picker grows)")
    for name in models.REGISTRY:
        adapter = models._effective_adapter(name)
        standard = adapter.model_for_tier(models.STANDARD)
        try:
            got = models.resolve(models.JUDGE, platform=name)
        except ValueError as e:
            got = f"<refused: {e}>"
        check(bool(standard) and got == standard,
              f"{name}: the judge runs on the standard tier ({got})")
        effort = models.resolve_effort(models.JUDGE, platform=name)
        want = "low" if name == "codex" else adapter.effort_for_tier(models.STANDARD)
        check(effort == want, f"{name}: judge effort {effort or '(none)'!r}")
    for name in ("claude", "codex", "gemini"):
        check(name in models.REGISTRY, f"{name} is registered and covered")

    # The refusal side: an engine with no standard tier has no judge.
    bare = models.Adapter(name="bare", live_bridge=False, tiers={},
                          roles={models.MAIN: "x"})
    saved = models._effective_adapter
    models._effective_adapter = lambda platform=None: bare
    try:
        try:
            models.resolve(models.JUDGE)
            refused = False
        except ValueError:
            refused = True
    finally:
        models._effective_adapter = saved
    check(refused, "an engine without a standard tier is refused, not "
                   "silently given its MAIN model")

    n = 1 + 2 * len(models.REGISTRY) + 3 + 1
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
