#!/usr/bin/env python3
""""vori" has to survive transcription before wake.py ever gets a word to
match against.
The failure: in named-only mode Whisper can write "hey ginu" back as any short
everyday phrase — never the word "vori", in any
spelling. wake.py's phonetic matcher (test_wake.py) was built for exactly
this kind of mangling and is not at fault: it is being handed the wrong
WORD, not a mangled sound, because Whisper has no vocabulary entry for "vori"
at all and substitutes the nearest thing its training data actually contains.

The fix is `initial_prompt`: Whisper accepts a short text prompt that biases
decoding toward whatever vocabulary it contains, and `mlx_whisper.transcribe`
applies it to the very first window regardless of `condition_on_previous_text`
(see mlx_whisper/transcribe.py — the prompt tokens are seeded into
`all_tokens` unconditionally, before that flag is ever consulted). So the
config value and the call site are the whole fix; there is no third gate
for it to hide behind.

This cannot be proven by calling `wake.match()` on a hardcoded string — every
test in test_wake.py already does that, and every one of them would pass
whether or not the prompt is wired, because they never touch a transcribe
call. The failure mode this test exists to catch is quieter: a config value
that is defined, defaults sensibly, and is never actually passed to Whisper —
which is invisible right up until someone says the name and nothing happens.
So this drives the REAL `Ears._transcribe_locked`, stubbing only the model
object itself (the one seam that would otherwise cost a multi-GB download and
a non-deterministic decode), and inspects the prompt Whisper was actually
handed.

Since T1.3 that stub is a `roles.SpeechToText` rather than the mlx_whisper
module: the decode kwargs moved into
`vori/inference/backends/stt_mlx_whisper.py` and are asserted there, by AST,
against the same backend's `DecodeContract`. What is still this file's is the
half that did not move — that `CFG.WHISPER_PROMPT` is rendered and reaches the
transcriber at all, and that an emptied one arrives as `None` rather than as
the literal `""`.

A real round-trip (Kokoro TTS -> mlx_whisper, both already cached locally)
was tried by hand while building this fix and is deliberately NOT kept here:
a clean synthesised "hey ginu" is close enough to canonical pronunciation
that both `whisper-small.en-mlx` and the configured `whisper-large-v3-turbo`
already transcribe it correctly with no prompt at all. It cannot reproduce
the failure, which only shows up on a real mic, a real room and a real
accent — so it would be a test that always passes, telling you nothing.

Run:  .venv/bin/python scripts/test_wake_prompt.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori.config import CFG
from vori.ears import Ears
from vori.inference import roles, select

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  the wake word has to reach the transcript before it can be matched\n")

# -- the config itself --------------------------------------------------------
check("a prompt is configured by default", bool(CFG.WHISPER_PROMPT), True)
check("the wake word is IN the prompt — the whole point of seeding one",
      CFG.WAKE_WORD.lower() in CFG.WHISPER_PROMPT.lower(), True)
# The idiom is a short sentence, not a keyword dump: an overlong prompt drags
# down general transcription and can itself induce hallucination (the exact
# failure class asr_artifacts.py exists for). This is a smoke bound, not a
# tuned threshold — it only exists to catch someone turning the sentence into
# a paragraph.
check("the prompt stays short — a sentence, not a vocabulary dump",
      len(CFG.WHISPER_PROMPT.split()) <= 40, True)


class _StubWhisper:
    """Records exactly what `_transcribe_locked` handed to the backend,
    without paying for a real decode. `transcribe(audio, prompt)` is the
    only method Ears ever calls on `self._whisper` (see ears.py's
    `_transcribe_locked`), and it is `roles.SpeechToText`'s whole surface."""

    id = "stub"
    device = "cpu"
    tier = "turbo"
    contract = roles.DecodeContract()

    def __init__(self, text: str = "hey ginu"):
        self.calls: list[str | None] = []
        self._text = text

    def transcribe(self, audio, prompt):
        self.calls.append(prompt)
        return self._text


def _ears() -> Ears:
    return Ears(on_utterance=lambda *a, **k: None)


audio = np.zeros(CFG.SAMPLE_RATE, dtype=np.float32)  # 1s — clears the
# transcribe() short-clip guard (< SAMPLE_RATE // 5 is refused outright).

# -- the call site: is the configured prompt actually passed through? --------
ears = _ears()
stub = _StubWhisper()
ears._whisper = stub
ears.transcribe(audio)

check("exactly one call reached the model", len(stub.calls), 1)
check("the stub is a real SpeechToText, so this tests the shape Ears "
      "actually calls", isinstance(stub, roles.SpeechToText), True)
check("the configured prompt is the one Whisper actually received",
      stub.calls[0] if stub.calls else "missing", CFG.WHISPER_PROMPT)
# The decode kwargs are below the seam now. What this file can still say
# about them is what the chosen backend PROMISES about them — the record
# the start-up report prints and `scripts/test_inference_backends.py`
# checks the real call against.
_stt = select.use(roles.STT)
check("language and the repeat guard are untouched by adding the prompt",
      (_stt.contract.language, _stt.contract.condition_on_previous_text),
      ("en", False))

# -- an empty prompt must not become the literal string "" ------------------
# mlx_whisper treats `initial_prompt=None` as "no prompt" and `initial_prompt=
# ""` as an explicit empty one it still tokenises (`" " + "".strip()` is a
# lone space token) — harmless, but not what "prompt turned off" should mean.
# `CFG.WHISPER_PROMPT or None` in ears.py exists for exactly this.
before = CFG.WHISPER_PROMPT
try:
    CFG.WHISPER_PROMPT = ""
    ears2 = _ears()
    stub2 = _StubWhisper()
    ears2._whisper = stub2
    ears2.transcribe(audio)
    check("an emptied prompt is passed as None, not an empty string",
          stub2.calls[0] if stub2.calls else "missing", None)
finally:
    CFG.WHISPER_PROMPT = before

# -- a custom prompt threads through too, same as any other CFG override -----
before = CFG.WHISPER_PROMPT
try:
    CFG.WHISPER_PROMPT = "ginu, taskctl, worktree"
    ears3 = _ears()
    stub3 = _StubWhisper()
    ears3._whisper = stub3
    ears3.transcribe(audio)
    check("VORI_WHISPER_PROMPT-style overrides reach the model too",
          stub3.calls[0] if stub3.calls else "missing",
          "ginu, taskctl, worktree")
finally:
    CFG.WHISPER_PROMPT = before

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
