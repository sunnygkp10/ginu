#!/usr/bin/env python3
"""Does Whisper keep the HEAD or the TAIL of an over-long `initial_prompt`?

The measurement that gates implementation task 48 (`vocabinbound`) — decision
19 of the extension decisions. The vocabulary layer renders entries into
`initial_prompt` in priority order under a character budget, and the whole
point of that ordering is that the highest-priority words survive. If Whisper
truncates an over-long prompt from the front, putting the most important word
first throws it away, and the ordering in the design is backwards.

**How it measures.** A made-up word — `Kwyntel` — is chosen so its natural
spelling is *not* the one we want: said aloud it is /ˈkwɪntəl/, which Whisper
spells `Quintel`, `Quintal` or `Quintell` when nothing biases it. So the exact
string `Kwyntel` appearing in a transcript is proof the prompt reached the
decoder, and its absence is proof the prompt did not. Twenty carrier sentences
are synthesised with the same Kokoro voice vori speaks in, then transcribed
with the same `mlx_whisper` model and decode options `vori/ears.py` uses, under
four prompt conditions:

    none    no `initial_prompt` at all — the floor. Any hit here means the
            nonce is not actually nonce and the measurement is void.
    short   a short prompt containing the nonce — the ceiling. If this does
            not lift the hit rate, the bias lever does not work at all and
            nothing below means anything.
    head    nonce FIRST, then ~400 tokens of padding — over-long.
    tail    the same ~400 tokens of padding, then the nonce LAST — over-long.

`head` and `tail` carry an identical token budget and identical padding; the
only difference is which end the nonce sits on. Whichever one scores near
`short` is the end Whisper keeps.

Run: `.venv/bin/python scripts/measure_whisper_prompt_position.py`
(~2 minutes: 20 syntheses plus 80 transcriptions on large-v3-turbo).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import warnings

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402

#: Spelled the way the vocabulary entry would spell it, and deliberately not
#: the way Whisper spells the sound on its own.
NONCE = "Kwyntel"

CARRIERS = [
    "I asked Kwyntel about the release schedule this morning.",
    "Kwyntel is the name we picked for the new service.",
    "Can you check whether Kwyntel finished the migration?",
    "The Kwyntel dashboard is showing stale numbers again.",
    "Send the report to Kwyntel before the end of the day.",
    "Nobody on the team has looked at Kwyntel since Tuesday.",
    "We should probably rename Kwyntel to something shorter.",
    "Kwyntel handles the billing side and nothing else.",
    "There is a bug in Kwyntel that only shows up under load.",
    "Remind me to talk to Kwyntel about the pricing change.",
    "The Kwyntel logs are full of connection timeouts.",
    "I think Kwyntel is the reason the build got so slow.",
    "Let's move the Kwyntel work into next quarter.",
    "Kwyntel needs a proper owner before we ship it.",
    "How much of Kwyntel is actually running in production?",
    "The docs for Kwyntel were written two years ago.",
    "Kwyntel went down twice last week without any warning.",
    "Ask Kwyntel to review the design before Friday.",
    "We are deprecating Kwyntel at the end of the month.",
    "Kwyntel started as a weekend project and never stopped.",
]

SHORT_PROMPT = f"{NONCE} here, talking about the schedule."

#: Filler with no lexical overlap with the carriers, so it can only ever
#: dilute — never help. Repeated to comfortably exceed the 223-token window
#: `mlx_whisper` allows a prompt (`decoding.py`: `n_ctx // 2 - 1`).
_PAD_UNIT = (
    "The gardener repotted the seedlings before the frost arrived, then swept "
    "the greenhouse floor and stacked the empty trays against the far wall. "
    "Rain moved across the valley all afternoon and the river came up over "
    "the lower path. Somebody left a bicycle leaning on the fence and it was "
    "still there in the morning, beaded with water, its chain gone orange. "
)
PADDING = (_PAD_UNIT * 6).strip()


def _conditions() -> dict[str, str | None]:
    return {
        "none": None,
        "short": SHORT_PROMPT,
        "head": f"{NONCE}. {PADDING}",
        "tail": f"{PADDING} {NONCE}.",
    }


def _prompt_tokens(text: str) -> int:
    """How many tokens the prompt encodes to, so "over-long" is a measured
    fact rather than an assumption."""
    try:
        from mlx_whisper.tokenizer import get_tokenizer

        tok = get_tokenizer(multilingual=False, language="en", task="transcribe")
        return len(tok.encode(" " + text.strip()))
    except Exception:
        return -1


def _synthesise() -> list[np.ndarray]:
    """The carriers as 16 kHz mono float32, in vori's own voice."""
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=UserWarning)
        warnings.filterwarnings("ignore", category=FutureWarning)
        from kokoro import KPipeline

        pipe = KPipeline(lang_code=CFG.KOKORO_LANG, repo_id="hexgrad/Kokoro-82M")

    clips: list[np.ndarray] = []
    for i, sentence in enumerate(CARRIERS, 1):
        parts = [
            np.asarray(r.audio, dtype=np.float32)
            for r in pipe(sentence, voice=CFG.KOKORO_VOICE, speed=CFG.SPEECH_SPEED)
            if r.audio is not None
        ]
        audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        clips.append(_resample(audio, CFG.TTS_SAMPLE_RATE, CFG.SAMPLE_RATE))
        print(f"  synthesised {i}/{len(CARRIERS)}", end="\r", flush=True)
    print(" " * 40, end="\r")
    return clips


def _resample(audio: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or audio.size == 0:
        return audio
    n = int(round(audio.size * dst / src))
    xp = np.arange(audio.size, dtype=np.float64)
    x = np.linspace(0, audio.size - 1, n, dtype=np.float64)
    return np.interp(x, xp, audio).astype(np.float32)


def _transcribe(model, audio: np.ndarray, prompt: str | None) -> str:
    """The same call `Ears._transcribe_locked` makes, prompt swapped."""
    result = model.transcribe(
        audio.astype(np.float32),
        path_or_hf_repo=CFG.WHISPER_MODEL,
        language="en",
        condition_on_previous_text=False,
        temperature=0.0,
        initial_prompt=prompt,
    )
    return (result.get("text") or "").strip()


def _hit(text: str) -> bool:
    """The exact nonce spelling, on a word boundary, case-insensitively."""
    return bool(re.search(rf"(?<!\w){re.escape(NONCE)}(?!\w)", text, re.IGNORECASE))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="", help="write the raw rows as JSON here")
    args = ap.parse_args()

    conditions = _conditions()
    print(f"model      {CFG.WHISPER_MODEL}")
    print(f"voice      {CFG.KOKORO_VOICE} @ {CFG.SPEECH_SPEED}x")
    print(f"nonce      {NONCE}")
    for name, prompt in conditions.items():
        n = _prompt_tokens(prompt) if prompt else 0
        print(f"prompt     {name:<6} {n:>4} tokens"
              + ("  (over the 223-token window)" if n > 223 else ""))
    print()

    print("synthesising…")
    clips = _synthesise()

    import mlx_whisper as model

    print("transcribing…")
    rows: list[dict] = []
    t0 = time.time()
    for name, prompt in conditions.items():
        hits = 0
        for i, (sentence, audio) in enumerate(zip(CARRIERS, clips), 1):
            text = _transcribe(model, audio, prompt)
            ok = _hit(text)
            hits += ok
            rows.append({"condition": name, "i": i, "said": sentence,
                         "heard": text, "hit": ok})
            print(f"  {name:<6} {i}/{len(CARRIERS)}  hits={hits}",
                  end="\r", flush=True)
        print(f"  {name:<6} {hits}/{len(CARRIERS)} transcripts contain "
              f"{NONCE!r}" + " " * 20)
    print(f"\n{time.time() - t0:.0f}s")

    by = {c: sum(r["hit"] for r in rows if r["condition"] == c)
          for c in conditions}
    print("\n── result " + "─" * 50)
    for c in conditions:
        print(f"  {c:<6} {by[c]:>2}/{len(CARRIERS)}")
    if by["none"] > 2:
        print("\nVOID: the nonce is not nonce — Whisper spells it that way "
              "unprompted. Pick another word.")
    elif by["short"] <= by["none"]:
        print("\nVOID: the short prompt did not lift the hit rate, so the "
              "bias lever itself is not working. Nothing below is readable.")
    elif by["tail"] > by["head"]:
        print("\nWhisper keeps the TAIL of an over-long prompt.")
        print("=> the HIGHEST-priority vocabulary word must be rendered LAST.")
    elif by["head"] > by["tail"]:
        print("\nWhisper keeps the HEAD of an over-long prompt.")
        print("=> the HIGHEST-priority vocabulary word must be rendered FIRST.")
    else:
        print("\nInconclusive: head and tail scored the same.")

    if args.out:
        with open(args.out, "w") as fh:
            json.dump({"nonce": NONCE, "model": CFG.WHISPER_MODEL,
                       "totals": by, "rows": rows}, fh, indent=2)
        print(f"\nrows written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
