#!/usr/bin/env python3
"""The greeting: fact-free pools, a landing note that never claims idleness, and the NOTHING sentinel.

(The composed-greeting cache this once covered was removed — decision 0019 is
superseded by session-continuity step 10b.)
Covers the three things that actually broke in the field
(docs/decisions/0019, not guessed):

  - `refresh_continuity`'s no-content sentinel compared the model's reply
    against the literal string "NOTHING", but the model reliably answers
    "NOTHING." with a trailing full stop — the comparison never matched,
    and the literal string ended up written into continuity.md as if it
    were a real reminder. Verified against the actual poisoned file before
    the fix, deleted after.
  - The greeting file's priority over the fallback pool — "the janitor's
    composed greeting wins if present and fresh, otherwise the pool" — had
    never been driven end to end, only reasoned about.
  - The pool itself has to actually vary, which a hardcoded single line, by
    definition, could not — that's the whole reason it became a pool.

No model call, no audio, no CLI subprocess: `_is_nothing` and the
read/pick path are pure functions of a string or a file on disk.

Run:  .venv/bin/python scripts/test_greeting.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import janitor
from vori.config import CFG

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  the NOTHING sentinel survives punctuation (0019)\n")

check("bare word matches", janitor._is_nothing("NOTHING"), True)
check("trailing full stop — the actual bug", janitor._is_nothing("NOTHING."), True)
check("lowercase with a trailing bang", janitor._is_nothing("nothing!"), True)
check("trailing ellipsis and surrounding whitespace",
      janitor._is_nothing("  Nothing...  "), True)
check("real content that merely uses the word survives",
      janitor._is_nothing("nothing changed on the auth refactor since last "
                          "time, still blocked on the API key"), False)
check("empty string is not the sentinel", janitor._is_nothing(""), False)

print("\n  nothing reads or composes a greeting file any more (10b)\n")

for gone in ("refresh_greeting", "read_greeting", "read_greeting_written",
             "read_greeting_headings", "_compose_greeting_variants",
             "_parse_greeting_items", "_GREETING_PROMPT", "GREETING"):
    check(f"janitor.{gone} is gone", hasattr(janitor, gone), False)
check("CFG.GREETING is gone", hasattr(CFG, "GREETING"), False)
check("CFG.GREETING_MAX_AGE_S is gone", hasattr(CFG, "GREETING_MAX_AGE_S"), False)

print("\n  the landing note never claims idleness while workers run\n")

check("idle: the note comes from the idle pool",
      all(janitor.pick_greeting_written(0) in janitor.GREETING_WRITTEN_POOL
          for _ in range(40)), True)
check("running: the note comes from the busy pool",
      all(janitor.pick_greeting_written(2) in janitor.GREETING_WRITTEN_BUSY_POOL
          for _ in range(40)), True)
check("the busy pool shares no line with the idle pool",
      set(janitor.GREETING_WRITTEN_BUSY_POOL)
      & set(janitor.GREETING_WRITTEN_POOL), set())
check("no busy line says nothing is in flight",
      any(w in l.lower() for l in janitor.GREETING_WRITTEN_BUSY_POOL
          for w in ("nothing", "no work", "all clear", "quiet")), False)
heading, note = janitor.pick_landing(running=1)
check("pick_landing(running=1): note is from the busy pool",
      note in janitor.GREETING_WRITTEN_BUSY_POOL, True)
check("pick_landing: heading is from a bucket pool",
      any(heading in v for v in janitor.LANDING_HEADING_POOL.values()), True)

print("\n  the fallback pool actually varies across calls\n")

check("the pool has more than one line to draw from",
      len(janitor.GREETING_POOL) > 1, True)

draws = {janitor.pick_greeting() for _ in range(80)}
check("80 draws from the pool surface more than one distinct line",
      len(draws) > 1, True)
check("every draw is a real pool member",
      draws <= set(janitor.GREETING_POOL), True)

n = len(_results)
passed = sum(_results)
print(f"\n  {passed}/{n} checks passed\n")
sys.exit(0 if passed == n else 1)
