"""A recording's scene cut: the video form of a recorded explainer.

A recorded page used to play as its long HTML document with the audio
attached. A scene cut replaces that picture with a fixed 16:9 stage that
shows exactly one scene at a time; each scene and every element inside it
appears at the moment the narration reaches the words that mention it.

The cut is authored against the narration that is already recorded, so the
audio is never re-rendered. Every cue names WHERE in the narration it
fires, never a number of seconds:

  {"say": "a file of numbers"}  the first word of that phrase, searched
                                forward through the narration (a scene's
                                phrase from the previous scene's, an
                                element's from its own scene's)
  {"mark": "s-file"}            an `<at>` mark the recording already timed
  {"t": 12.5}                   raw seconds, the escape hatch
  (absent)                      the enclosing scene's or element's time

`resolve(cut, timeline)` turns those into absolute seconds with the same
word clock the karaoke and the page marks use (`cuemarks.mark_times`: a
word's time is the start of that word), refuses a cut whose cues do not
resolve or would never be seen, and returns the document the browser
plays: scenes with `t`/`end`, the timeline's chapters, and the captions
(each sentence with its word cues made absolute). The browser derives the
scene, the builds and the caption from the audio element's own time, so
there is no second clock to drift.

Run `python -m vori.pages.scenes <page id> <cut.json>` to install a cut for
the page's current version.
"""
from __future__ import annotations

import re
from typing import Any

from .. import cuemarks

VERSION = 1

#: Element kinds the stage draws (vori-web/src/pages/video/parts.tsx).
KINDS = ("layers", "flow", "bars", "stats", "compare", "points",
         "segments", "code", "note")
MAX_SCENES = 200
MAX_ITEMS = 12
MAX_TEXT = 160
#: A cue that lands this close to the next scene would flash and vanish.
MIN_VISIBLE_S = 0.25


class SceneCutError(ValueError):
    """The cut does not fit the recording; the message names the cue."""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).lower()


class _Narration:
    """The recording's sentences as one searchable sequence."""

    def __init__(self, timeline: dict):
        self.rate = float(timeline["rate"])
        self.sents = list(timeline.get("sentences") or [])
        self.texts = [_norm(str(s.get("text", ""))) for s in self.sents]
        self.marks: dict[str, float] = {}
        for c in timeline.get("cues") or []:
            self.marks.setdefault(str(c.get("id")), float(c.get("t", 0.0)))

    def start(self, i: int) -> float:
        return self.sents[i]["s0"] / self.rate

    def find(self, phrase: str, frm: tuple[int, int]) -> tuple[float, tuple[int, int]] | None:
        """Seconds at the first word of `phrase`, searching from sentence
        `frm[0]`, character `frm[1]`; and the position it was found at."""
        want = _norm(phrase).strip()
        if not want:
            return None
        si, ci = frm
        for i in range(si, len(self.sents)):
            p = self.texts[i].find(want, ci if i == si else 0)
            if p < 0:
                continue
            s = self.sents[i]
            voiced = float(s.get("voiced", s["s1"] - s["s0"])) / self.rate
            cues = [(float(t), int(c)) for t, c in s.get("cues") or []]
            [(t, _)] = cuemarks.mark_times(cues, [(p, "x")], end=voiced)
            return self.start(i) + t, (i, p)
        return None

    def position_at(self, t: float) -> tuple[int, int]:
        """The sentence holding time `t`, as a search start."""
        k = 0
        for i in range(len(self.sents)):
            if self.start(i) <= t + 1e-6:
                k = i
        return (k, 0)


def _text(v: Any, where: str, required: bool = True) -> str:
    if v is None and not required:
        return ""
    if not isinstance(v, str) or not v.strip():
        raise SceneCutError(f"{where}: wants text")
    if len(v) > MAX_TEXT:
        raise SceneCutError(f"{where}: longer than {MAX_TEXT} characters")
    return v.strip()


def _cue(spec: Any, nar: _Narration, frm: tuple[int, int], default: float,
         where: str) -> tuple[float, tuple[int, int]]:
    if spec is None:
        return default, frm
    if not isinstance(spec, dict) or len(spec) != 1:
        raise SceneCutError(f"{where}: a cue is one of say, mark or t")
    (key, val), = spec.items()
    if key == "say":
        got = nar.find(_text(val, where), frm)
        if got is None:
            raise SceneCutError(f"{where}: the narration never says {val!r} after this point")
        return got
    if key == "mark":
        if val not in nar.marks:
            raise SceneCutError(f"{where}: the recording has no mark {val!r}")
        t = nar.marks[val]
        return t, nar.position_at(t)
    if key == "t":
        if not isinstance(val, (int, float)) or isinstance(val, bool) or val < 0:
            raise SceneCutError(f"{where}: t wants seconds")
        return float(val), nar.position_at(float(val))
    raise SceneCutError(f"{where}: unknown cue {key!r}")


def _item(raw: Any, kind: str, nar, frm, base: float, where: str) -> dict:
    if not isinstance(raw, dict):
        raise SceneCutError(f"{where}: wants an object")
    t, _ = _cue(raw.get("at"), nar, frm, base, where)
    out: dict = {"t": max(t, base), "label": _text(raw.get("label"), f"{where}.label")}
    note = _text(raw.get("note"), f"{where}.note", required=False)
    if note:
        out["note"] = note
    if kind == "bars":
        v = raw.get("value")
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
            raise SceneCutError(f"{where}.value: wants a number")
        out["value"] = float(v)
        shown = _text(raw.get("text"), f"{where}.text", required=False)
        if shown:
            out["text"] = shown
    if kind == "stats":
        out["value"] = _text(raw.get("value"), f"{where}.value")
    if kind == "segments":
        w = raw.get("weight", 1)
        if not isinstance(w, (int, float)) or isinstance(w, bool) or w <= 0:
            raise SceneCutError(f"{where}.weight: wants a positive number")
        out["weight"] = float(w)
    if kind == "compare":
        lines = raw.get("lines") or []
        if not isinstance(lines, list) or not lines or len(lines) > MAX_ITEMS:
            raise SceneCutError(f"{where}.lines: wants 1 to {MAX_ITEMS} lines")
        out["lines"] = [_item(x, "points", nar, frm, out["t"], f"{where}.lines[{k}]")
                        for k, x in enumerate(lines)]
    return out


def _part(raw: Any, nar, frm, base: float, where: str) -> dict:
    if not isinstance(raw, dict):
        raise SceneCutError(f"{where}: wants an object")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise SceneCutError(f"{where}: kind is one of {', '.join(KINDS)}")
    t, _ = _cue(raw.get("at"), nar, frm, base, where)
    t = max(t, base)
    out: dict = {"kind": kind, "t": t}
    cap = _text(raw.get("caption"), f"{where}.caption", required=False)
    if cap:
        out["caption"] = cap
    if kind == "note":
        out["text"] = _text(raw.get("text"), f"{where}.text")
        return out
    items = raw.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
        raise SceneCutError(f"{where}.items: wants 1 to {MAX_ITEMS} items")
    if kind == "compare" and len(items) != 2:
        raise SceneCutError(f"{where}: compare wants exactly two columns")
    out["items"] = [_item(x, kind, nar, frm, t, f"{where}.items[{k}]")
                    for k, x in enumerate(items)]
    if kind == "bars":
        unit = _text(raw.get("unit"), f"{where}.unit", required=False)
        if unit:
            out["unit"] = unit
    focus = raw.get("focus")
    if focus is not None:
        if not isinstance(focus, int) or isinstance(focus, bool) or not 0 <= focus < len(items):
            raise SceneCutError(f"{where}.focus: wants an item index")
        out["focus"] = focus
    return out


def _times(part: dict):
    yield part["t"]
    for it in part.get("items") or []:
        yield it["t"]
        for ln in it.get("lines") or []:
            yield ln["t"]


def resolve(cut: Any, timeline: dict) -> dict:
    """The playable document for `cut` against `timeline`, or SceneCutError."""
    if not isinstance(cut, dict) or not isinstance(cut.get("scenes"), list):
        raise SceneCutError("a scene cut is {\"scenes\": [...]}")
    raw_scenes = cut["scenes"]
    if not raw_scenes or len(raw_scenes) > MAX_SCENES:
        raise SceneCutError(f"a cut has 1 to {MAX_SCENES} scenes")
    nar = _Narration(timeline)
    duration = float(timeline.get("duration") or 0.0)
    scenes: list[dict] = []
    seen: set[str] = set()
    frm = (0, 0)
    prev_t = -1.0
    for k, raw in enumerate(raw_scenes):
        where = f"scenes[{k}]"
        if not isinstance(raw, dict):
            raise SceneCutError(f"{where}: wants an object")
        sid = raw.get("id")
        if not isinstance(sid, str) or not cuemarks.valid_id(sid) or sid in seen:
            raise SceneCutError(f"{where}.id: wants a unique lower-case id")
        seen.add(sid)
        where = f"scene {sid}"
        default = 0.0 if k == 0 else None
        if raw.get("at") is None and default is None:
            raise SceneCutError(f"{where}: every scene after the first needs a cue")
        t, pos = _cue(raw.get("at"), nar, frm, default or 0.0, where)
        if t <= prev_t:
            raise SceneCutError(f"{where}: starts at {t:.2f}s, not after the scene before it")
        prev_t, frm = t, pos
        parts_raw = raw.get("parts") or []
        if not isinstance(parts_raw, list) or len(parts_raw) > 6:
            raise SceneCutError(f"{where}.parts: wants up to 6 parts")
        scene = {"id": sid, "t": t,
                 "headline": _text(raw.get("headline"), f"{where}.headline"),
                 "parts": [_part(p, nar, pos, t, f"{where}.parts[{j}]")
                           for j, p in enumerate(parts_raw)]}
        kicker = _text(raw.get("kicker"), f"{where}.kicker", required=False)
        if kicker:
            scene["kicker"] = kicker
        scenes.append(scene)
    for k, s in enumerate(scenes):
        s["end"] = scenes[k + 1]["t"] if k + 1 < len(scenes) else max(duration, s["t"])
        for j, part in enumerate(s["parts"]):
            for t in _times(part):
                if t > s["end"] - MIN_VISIBLE_S:
                    raise SceneCutError(
                        f"scene {s['id']}.parts[{j}]: a build at {t:.2f}s comes after "
                        f"the scene ends at {s['end']:.2f}s")
    rate = nar.rate
    captions = []
    for s in nar.sents:
        t0 = s["s0"] / rate
        captions.append({"t0": t0, "t1": t0 + float(s.get("voiced", s["s1"] - s["s0"])) / rate,
                         "text": str(s.get("text", "")),
                         "cues": [[round(t0 + float(t), 4), int(c)] for t, c in s.get("cues") or []]})
    chapters = [{"id": str(c.get("id")), "title": str(c.get("title") or c.get("id")),
                 "start": float(c.get("start", 0.0))} for c in timeline.get("chapters") or []]
    return {"v": VERSION, "duration": duration, "chapters": chapters,
            "scenes": scenes, "captions": captions}


def main(argv: list[str] | None = None) -> int:
    import json
    import sys

    from . import store

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m vori.pages.scenes <page id> <cut.json>", file=sys.stderr)
        return 2
    page_id, path = args
    with open(path, encoding="utf-8") as f:
        cut = json.load(f)
    try:
        doc = store.save_scenes(page_id, None, cut)
    except (SceneCutError, store.PageMissing, store.RecordingCorrupt) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    print(f"{page_id}: {len(doc['scenes'])} scenes over {doc['duration']:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
