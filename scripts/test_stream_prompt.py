#!/usr/bin/env python3
"""The model is told the register exists, and told what NOT to do with it.

Before this, `grep "work stream"` over `vori/prompts.py` and `vori/primer.py`
returned nothing: the verbs existed, the CLI door (once fixed) worked, and
the model had never been told either. A door nobody knows about is a door
that stays shut.
The second half matters more than the first. The failure mode for
this feature is reciting the whole list instead of answering. So the prompt must carry the instruction NOT to
recite the register, and these checks are on that sentence existing, not on
the verb list.

Run:  python scripts/test_stream_prompt.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-stream-prompt-")

from vori import prompts, roles  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


TEXT = prompts.workers_prompt("python3", roles.default_vocabulary())

print("\n\033[1mthe verbs are named\033[0m")
check("the block is in the rendered prompt",
      "The register of owned work" in TEXT)
for verb in ("work stream own", "park [<name>]", "done [<name>]",
             "touch [<name>]", "list [--all]", "show <name>"):
    check(f"  {verb}", verb in TEXT)
check("--done-when is named", "--done-when" in TEXT)
check("--judgement is named", "--judgement" in TEXT)
check("--every is NOT named — there is no per-entry cadence to set",
      "--every" in TEXT, False)

print("\n\033[1mwhat it says to DO\033[0m")
check("it says to own the moment the user commits",
      "The moment I commit to something" in TEXT)
check("it says never to refuse for a missing done-when",
      "own it anyway" in TEXT)
check("it says to close entries on its own judgement",
      "CLOSE IT YOURSELF" in TEXT)
check("...and that the closure is never silent", "never silent" in TEXT)
check("it says the warning is not a refusal", "never refuses" in TEXT)

print("\n\033[1mwhat it says NOT to do — the failure mode being designed "
      "against\033[0m")
check("the register is named as context, not a script",
      "CONTEXT, NOT A SCRIPT" in TEXT)
check("never read it out", "Never read it out" in TEXT)
check("never recite the count", "never recite the count" in TEXT)
check("the backlog-recital opening is named and forbidden",
      "here are the four things we're tracking" in TEXT)
check("the right response to a nudge is stated as WORK, not report",
      "the right response is to WORK" in TEXT)
check("at most one item ever surfaces", "At most ONE item" in TEXT)
check("...and never instead of answering the user",
      "never in place of answering what I just asked" in TEXT)

print("\n\033[1mthe marker field the prompt promises actually exists\033[0m")
check("the prompt names the `owned:` marker field", "`owned:` field" in TEXT)
# The composer for it, so the prompt cannot describe something absent.
from vori import work as work_mod  # noqa: E402
check("Work has a marker composer", callable(getattr(work_mod.Work,
                                                     "marker", None)))

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
