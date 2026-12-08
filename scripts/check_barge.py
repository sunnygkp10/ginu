"""Smoke test for the barge-in classifier and a compile check on what it touches.

Run: .venv/bin/python scripts/check_barge.py
"""
import py_compile
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

for mod in ["barge", "config", "ears", "mouth", "session"]:
    py_compile.compile(str(ROOT / "vori" / f"{mod}.py"), doraise=True)
print("compile ok")

from vori import barge  # noqa: E402

# (utterance said while it is speaking, what it should be treated as)
CASES = [
    ("can I interrupt you", "speech"),
    ("hold on", "speech"),
    ("no", "speech"),
    ("stop", "speech"),
    ("wait", "speech"),
    ("yeah but", "speech"),
    ("right?", "speech"),
    ("sorry, can you go back", "speech"),
    ("yeah", "backchannel"),
    ("yep", "backchannel"),
    ("mm-hmm", "backchannel"),
    ("right", "backchannel"),
    ("okay", "backchannel"),
    ("i see", "backchannel"),
    ("got it", "backchannel"),
    ("makes sense", "backchannel"),
    ("", "noise"),
    ("...", "noise"),
]

fails = 0
for text, want in CASES:
    got = barge.classify(text)
    ok = "ok " if got == want else "FAIL"
    if got != want:
        fails += 1
    print(f"  {ok} {text!r:28} -> {got:12} (want {want})")

print(f"\n{len(CASES) - fails}/{len(CASES)} passed")
sys.exit(1 if fails else 0)
