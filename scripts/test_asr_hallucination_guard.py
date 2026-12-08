#!/usr/bin/env python3
"""The post-transcription guard: a
pass that reads the Whisper prompt back, or returns almost nothing for a long
clip, is dropped; the prompt no longer carries "vori" at its head or tail.

Run:  python scripts/test_asr_hallucination_guard.py
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori import asr_artifacts as A  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.extensions import vocab_inbound  # noqa: E402

fails = []


def check(name, got, want):
    ok = got == want
    print(("  ok  " if ok else "  FAIL"), name, "" if ok else f"\n    got  {got!r}\n    want {want!r}")
    if not ok:
        fails.append(name)


P = "A conversation with vori, talking with taskctl about a worktree."
check("prompt prefix over long audio is an echo", A.is_prompt_echo("A conversation with vori,", P, 6.0), True)
check("prompt suffix is an echo", A.is_prompt_echo("about a worktree.", P, 6.0), True)
check("one prompt word on a short clip is speech", A.is_prompt_echo("worktree", P, 1.0), False)
check("one prompt word on a long clip is an echo", A.is_prompt_echo("worktree", P, 8.0), True)
check("real speech is not an echo", A.is_prompt_echo("merge the branch please", P, 6.0), False)
check("empty prompt never echoes", A.is_prompt_echo("vori.", "", 9.0), False)
check("one word over 10 s is too sparse", A.is_too_sparse("vori.", 10.3), True)
check("one word over 3 s is not judged", A.is_too_sparse("yes", 3.0), False)
check("normal speech rate passes", A.is_too_sparse("one two three four five six", 6.0), False)

check("prompt does not begin with the name", CFG.WHISPER_PROMPT.lower().startswith(CFG.WAKE_WORD.lower()), False)
check("prompt does not end with the name", CFG.WHISPER_PROMPT.lower().rstrip(". ").endswith(CFG.WAKE_WORD.lower()), False)
check("prompt still carries the name for wake", CFG.WAKE_WORD.lower() in CFG.WHISPER_PROMPT.lower(), True)
t = vocab_inbound._build(CFG.WHISPER_PROMPT, 640, "")
check("no vault: base only", "vori here" in t.prompt, False)

import vori.extensions.vocab_inbound as V  # noqa: E402
V._entries = lambda: [V.Entry("vori", "vori", ("vari",), 1, 1.0, ()),
                      V.Entry("tc", "taskctl2", (), 5, 1.0, ())]
t = V._build("A conversation with vori.", 640, "")
check("the name is not appended to the tail", t.prompt.endswith("taskctl2."), True)
check("...but its alias still corrects", t.mapping.get("vari"), "vori")
check("...and it is reported as dropped", [d["reason"] for d in t.dropped], ["echo-prone"])


class Stub:
    id, device, tier = "stub", "cpu", "turbo"

    def __init__(self, text):
        self.text = text

    def transcribe(self, audio, prompt):
        return self.text


def run(text, secs):
    e = Ears(on_utterance=lambda *a, **k: None)
    e._whisper = Stub(text)
    return e.transcribe(np.zeros(int(CFG.SAMPLE_RATE * secs), dtype=np.float32))[0]


check("12 s -> 'vori.' is dropped", run("vori.", 12), "")
check("12 s -> prompt echo is dropped", run(CFG.WHISPER_PROMPT[:40], 12), "")
check("2 s -> 'vori' survives", run("vori", 2), "vori")
check("8 s of real speech survives", run("please merge the branch and run the tests now", 8),
      "please merge the branch and run the tests now")
sys.exit(1 if fails else 0)
