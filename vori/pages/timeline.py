"""Assemble a recording's audio and timeline (htmlpad design §14.2 step 4,
task 3B.4).

`assemble` takes the planned sentences of each chapter and an injected
`synth(text) -> (audio, cues)` (the mouth's `render_sentence` in
production), appends the pauses, and returns the PCM and the timeline the
player and the store use. Offsets are **sample counts**, so error cannot
accumulate. The pause belongs to the sentence before it, so a sentence's
audio is one contiguous slice `pcm[s0:s1]`.

The player-side helpers, `cue_at`, `sentence_at` and `slice_from`, work on
the same dict and are pure.
"""
from __future__ import annotations

from typing import Callable, Iterable

import numpy as np

from .. import cuemarks

SENTENCE_PAUSE_S = 0.350
CHAPTER_PAUSE_S = 0.700
FADE_S = 0.005
VERSION = 2


def assemble(sections: Iterable[tuple[str, Iterable]], synth: Callable,
             rate: int, titles: dict | None = None,
             meta: dict | None = None) -> tuple[np.ndarray, dict]:
    """`sections` is `[(chapter id, [Planned, ...]), ...]` (anything with
    `.text` and `.marks`). `synth(text)` returns `(audio, cues)`, audio a
    float mono array at `rate`, cues `[(seconds, chars)]`. `titles` maps a
    chapter id to its display title (the id by default); `meta` carries
    voice, speed, backend and vocab into the timeline. An empty chapter
    gets a zero-length chapter entry and no audio."""
    titles = titles or {}
    parts: list[np.ndarray] = []
    sentences: list[dict] = []
    chapters: list[dict] = []
    global_cues: list[dict] = []
    pos = 0
    for cid, planned in sections:
        planned = list(planned)
        ch = {"id": cid, "title": titles.get(cid, cid), "start": pos / rate,
              "end": pos / rate, "first": len(sentences)}
        global_cues.append({"t": pos / rate, "id": cid})
        for k, p in enumerate(planned):
            audio, cues = synth(p.text)
            audio = np.asarray(audio, dtype=np.float32).reshape(-1)
            last = k == len(planned) - 1
            pause = int(round((CHAPTER_PAUSE_S if last else SENTENCE_PAUSE_S) * rate))
            s0 = pos
            s1 = s0 + audio.size + pause
            marks = cuemarks.mark_times(cues, p.marks)
            sentences.append({
                "i": len(sentences), "s0": s0, "s1": s1, "voiced": int(audio.size),
                "chapter": cid, "text": p.text,
                "cues": [[float(t), int(c)] for t, c in (cues or [])],
                "marks": [[float(t), i] for t, i in marks],
            })
            for t, ident in marks:
                global_cues.append({"t": s0 / rate + t, "id": ident})
            parts.append(audio)
            parts.append(np.zeros(pause, dtype=np.float32))
            pos = s1
        ch["end"] = pos / rate
        chapters.append(ch)
    pcm = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
    global_cues.sort(key=lambda c: c["t"])     # stable: a chapter's cue leads its marks
    tl = {"v": VERSION, "duration": pcm.size / rate, "rate": rate,
          **(meta or {}), "chapters": chapters, "sentences": sentences,
          "cues": global_cues}
    return pcm, tl


def cue_at(timeline: dict, t: float) -> dict | None:
    """The last cue with `t' <= t`, or None before the first."""
    best = None
    for c in timeline.get("cues", []):
        if c["t"] <= t:
            best = c
        else:
            break
    return best


def sentence_at(timeline: dict, t: float) -> int | None:
    """Index of the sentence whose audio (pause included) holds time `t`;
    None at or past the end."""
    sample = int(round(t * timeline["rate"]))
    for k, s in enumerate(timeline["sentences"]):
        if sample < s["s1"]:
            return k
    return None


def slice_from(timeline: dict, pcm, t: float):
    """The sentence holding `t`, from `t` on: `(audio, cues, marks, i)`.
    Cues and marks are shifted to the slice start and none is negative; a
    cue already passed is kept at 0.0 so the word position is not lost. A
    slice that starts mid-sentence fades in over 5 ms. None past the end."""
    i = sentence_at(timeline, t)
    if i is None:
        return None
    rate = timeline["rate"]
    s = timeline["sentences"][i]
    begin = min(max(int(round(t * rate)), s["s0"]), s["s1"])
    audio = np.asarray(pcm, dtype=np.float32)[begin:s["s1"]].copy()
    off = (begin - s["s0"]) / rate
    cues = [list(c) for c in s["cues"]]
    marks = [list(m) for m in s["marks"]]
    if begin > s["s0"]:
        n = min(int(FADE_S * rate), audio.size)
        if n:
            audio[:n] *= np.linspace(0.0, 1.0, n, dtype=np.float32)
        prior = [c for c in cues if c[0] <= off]
        cues = [[c[0] - off, c[1]] for c in cues if c[0] > off]
        if prior:
            cues.insert(0, [0.0, prior[-1][1]])
        marks = [[m[0] - off, m[1]] for m in marks if m[0] >= off]
    return audio, cues, marks, i
