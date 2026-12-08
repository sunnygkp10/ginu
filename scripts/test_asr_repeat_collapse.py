#!/usr/bin/env python3
"""`asr_artifacts.collapse_repeats` — the backstop for a looped Whisper decode.
Two long loops must collapse; ordinary text, including real short
repeats, must not change.

Run:  python scripts/test_asr_repeat_collapse.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori import asr_artifacts as A  # noqa: E402

fails = []


def check(name, got, want):
    ok = got == want
    print(("  ok  " if ok else "  FAIL"), name, "" if ok else f"\n    got  {got!r}\n    want {want!r}")
    if not ok:
        fails.append(name)


c = A.collapse_repeats
check("loop 1: 'The kettle is on.' x28",
      c(" ".join(["The kettle is on."] * 28)), "The kettle is on.")
check("loop 2: 'Then the lid comes off.' x14 after real speech",
      c("The recipe says to keep stirring slowly... "
        + " ".join(["Then the lid comes off."] * 14)),
      "The recipe says to keep stirring slowly... Then the lid comes off.")
check("single-word loop ('no,' x110) collapses",
      c(" ".join(["no,"] * 110)), "no,")
check("loop keeps real text before and after",
      c("hello there " + "and it rolls on " * 6 + "and then we left"),
      "hello there and it rolls on and then we left")
check("case and edge punctuation do not hide a loop",
      c("Right back. right back, Right back"), "Right back.")
check("'no, no, no, no' is untouched", c("no, no, no, no"), "no, no, no, no")
check("'no, no, no, no, no' (5) is untouched",
      c("no, no, no, no, no"), "no, no, no, no, no")
check("'yeah yeah' is untouched", c("yeah yeah"), "yeah yeah")
check("a phrase twice is untouched",
      c("I think so, I think so, anyway"), "I think so, I think so, anyway")
text = "Okay, let's merge the branch and then run the offline suite again."
check("ordinary text is returned as-is", c(text), text)
check("empty stays empty", c(""), "")
check("clean() collapses and still rejects artifacts",
      (A.clean("so so " + "The kettle is on. " * 5), A.clean("Thank you.")),
      ("so so The kettle is on.", None))

sys.exit(1 if fails else 0)
