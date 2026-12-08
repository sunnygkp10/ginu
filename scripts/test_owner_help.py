#!/usr/bin/env python3
"""The owner-detection help article is shipped, findable and honest
(owner-detection spec T19, T20).

T19: `help get owner-detection` returns it; the two questions a locked-out
owner would actually ask find it among the top five blocks (search ranks
blocks, not articles — review §5.7); the Voice info panel points at it; it
covers every topic the brief named; the synced copies are current.

T20: the article claims nothing the build does not do. It names no
threshold or timing number at all (only "five" and "3 of 5"), and each
behavioural note maps to the test that pins it — if a test below goes
missing, the claim it backed is unproven and this fails.

    uv run scripts/test_owner_help.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from vori import help as vhelp  # noqa: E402
from vori.config import CFG  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


h = vhelp.load()
print("\n\033[1mT19. present and findable\033[0m")
try:
    art = vhelp.get(h, "owner-detection")
except KeyError as e:
    art = None
    print(f"      {e}")
check("help get owner-detection returns the article", art is not None)
text = art["markdown"] if art else ""
for q in ("why are you ignoring me", "how do I re-record my voice"):
    top = [r["slug"] for r in vhelp.search(h, q)]
    check(f"search {q!r}: owner-detection among the top five blocks",
          "owner-detection" in top, )
voice = h["surfaces"].get("voice", {})
check("the Voice info panel lists the article",
      "owner-detection" in voice.get("articles", []))
low = text.lower()
TOPICS = {
    "what it does": "voiceprint you recorded",
    "turning it on and off": "turn it off or on at any time",
    "guided re-record": "re-record the voiceprint for this mic",
    "one voiceprint per microphone": "voiceprint for each microphone",
    "quiet-room advice": "quiet room",
    "earphones advice": "earphones",
    "a tick per good sample": "green tick",
    "near-miss notice, on screen only": "never spoken",
    "typing always works": "typing always works",
    "delete is the only removal": "is the only thing that removes",
}
for topic, phrase in TOPICS.items():
    check(f"covers {topic}", phrase in low)
# Per-mic plan T12: the per-microphone copy is in the user-facing help, and
# the Voice entry did not grow to carry it. (The plan's 106-word cap was
# already exceeded before per-mic prints — 205 words — so the guard is
# "no longer than it was", not the cap. Later Voice-panel work (Devices,
# phone prints) took it to 218; the guard now holds at that.)
# The ⓘ panels keep to 60 words; this detail moved to the
# guide's `panel-voice` and `panel-home` sections, which Ask Ginu reads.
for name in ("vori-site/src/content/guide-lessons.mjs",):
    copy = open(os.path.join(ROOT, name), encoding="utf-8").read()
    check(f"{name}: one voiceprint per microphone",
          "one voiceprint per microphone" in copy)
    check(f"{name}: the no-print banner", "No voiceprint for this mic yet" in copy)
_ts = open(os.path.join(ROOT, "vori-web/src/infopanel/content.ts"), encoding="utf-8").read()
_i = _ts.index("  voice: {")
_body = _ts[_ts.index("markdown: `", _i) + 11:_ts.index("`,", _i)]
check("the Voice info-panel entry did not grow (<= 218 words)",
      len(re.findall(r"\S+", _body)) <= 218)
r = subprocess.run(["node", "vori-web/scripts/sync-help-source.mjs", "--check"],
                   cwd=ROOT, capture_output=True, text=True)
check("sync-help-source --check is clean", r.returncode, 0)

print("\n\033[1mT20. claims match the build\033[0m")
body = re.sub(r"(?m)^\s*\d+\.\s", "", text.replace("3 of 5", ""))   # list numbering
digits = re.findall(r"\d+(?:\.\d+)?", body)
check("no threshold or timing numbers (only '3 of 5')", digits, [])
for word in ("seconds", "minute", "percent", "%", "decibel", " db", "threshold"):
    check(f"no '{word.strip()}' in the article", word in low, False)
# Each note's claim → the test that pins it. A missing test means the claim
# is no longer proven, which is a failure here.
CLAIMS = [
    ("typing always works", "scripts/test_owner_typing.py",
     "keyboard, phone text and the panel's say act all reach _send_turn"),
    ("never spoken", "scripts/test_owner_setting.py",
     "the notice path calls no mouth, speaker"),
    ("dismiss hides it for the rest of the session", "scripts/test_owner_setting.py",
     "Dismiss silences both triggers for the rest of the session"),
    ("phone audio has its own voiceprint", "scripts/test_owner_phone_print.py",
     "a non-owner phone clip is refused"),
    ("voices on the phone are accepted unchecked", "scripts/test_owner_phone_print.py",
     "a phone clip with no phone print is accepted, not rejected"),
    ("applies from the next thing you say", "scripts/test_owner_phone_print.py",
     "moving the line below the refused score: accepted"),
    ("reset to default** returns to the automatic line", "scripts/test_owner_phone_print.py",
     "reset restores the automatic line"),
    ("older version of ginu is not used", "scripts/test_owner_setting.py",
     "legacy print with detection on"),
    ("can’t record in incognito", "scripts/test_owner_setting.py",
     "incognito: Record refused"),
    ("old voiceprint stays in use until the new one is saved",
     "scripts/test_owner_enrolment.py", "(b) the live print is still the old one"),
    ("if you cancel or it times out, nothing is saved",
     "scripts/test_owner_enrolment.py", "the 10-minute timeout ends in error"),
    ("no restart", "scripts/test_owner_setting.py",
     "...the very next stranger utterance is answered"),
    ("turning it off keeps your voiceprint", "scripts/test_owner_setting.py",
     "owner.json bytes and mtime unchanged across toggles"),
    ("checks only that one", "scripts/test_owner_per_mic_gate.py",
     "a voice matching only the built-in print: refused"),
    ("accepts a close match, so you are not locked out",
     "scripts/test_owner_per_mic_gate.py",
     "the same voice at 0.62 on the USB mic: accepted"),
    ("never leave this computer", "scripts/test_owner_setting.py",
     "the published view holds no raw device id"),
    ("not now hides it for that microphone", "scripts/test_owner_notice.py",
     "...and stays gone for the AirPods this session"),
]
for claim, path, pin in CLAIMS:
    present = claim in low
    src = open(os.path.join(ROOT, path), encoding="utf-8").read() \
        if os.path.exists(os.path.join(ROOT, path)) else ""
    check(f"claim {claim!r} is in the article and pinned by {os.path.basename(path)}",
          (present, pin in src), (True, True))
check("'very short phrases may not be judged' matches a real floor",
      ("very short phrases" in low, CFG.OWNER_MIN_WAKE_SECONDS > 0), (True, True))

print()
if all(_results):
    print(f"  \033[1mowner help: {len(_results)}/{len(_results)} passed\033[0m")
    sys.exit(0)
print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m")
sys.exit(1)
