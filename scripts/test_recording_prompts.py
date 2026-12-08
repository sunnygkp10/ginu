"""Prompt text for the recorded explainer (design 14.6, tasks 3D.3, 3D.4).

    python scripts/test_recording_prompts.py      (also collects under pytest)
"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from vori import prompts  # noqa: E402


# == 3D.3 ===================================================================

def test_recording_cut_note_says_what_happened():
    note = prompts.recording_cut_note("Review: token refresh")
    assert note.startswith("[") and note.endswith("]"), note
    low = note.lower()
    assert "recorded explainer" in low and "review: token refresh" in low, note
    assert "spoke over" in low, note
    assert "page:" in note, "the place comes from the page: field"
    assert "carr" in low and "by itself" in low, "says it carries on by itself"
    assert "page player pause" in note, "says how to keep it stopped"
    assert "all i heard" not in low and "cut you off" not in low, \
        "not the live reply's note"


def test_recording_cut_note_without_a_title():
    note = prompts.recording_cut_note("")
    assert "recorded explainer" in note.lower() and '""' not in note, note


# == 3D.4 ===================================================================

import numpy as np  # noqa: E402
from vori.pages.player import RecordingPlayer, describe  # noqa: E402

RATE = 1000
TEXT = "The retry loop never backs off."


def timeline():
    """Six chapters of one 20 s sentence each (6:00 would be long; 2:00 here),
    chapter 3 ("risks") holding the sentence the tests cut."""
    ids = ["summary", "setup", "risks", "fixes", "tests", "close"]
    sents, chapters, cues = [], [], []
    for k, cid in enumerate(ids):
        s0, s1 = k * 20 * RATE, (k + 1) * 20 * RATE
        text = TEXT if cid == "risks" else f"Chapter {cid} sentence."
        # "The"=3 at 0.0, "retry"=9 at 0.4, "loop"=14 at 0.8, "never"=20 at 1.2,
        # "backs"=26 at 1.6, "off."=31 at 2.0 — (seconds, chars said by then).
        sc = [[0.0, 3], [0.4, 9], [0.8, 14], [1.2, 20], [1.6, 26], [2.0, 31]]
        sents.append({"i": k, "s0": s0, "s1": s1, "voiced": s1 - s0 - 350,
                      "chapter": cid, "text": text, "cues": sc,
                      "marks": [[0.5, "risk-retry"]] if cid == "risks" else []})
        chapters.append({"id": cid, "title": cid.title(), "start": k * 20.0,
                         "end": (k + 1) * 20.0, "first": k})
        cues.append({"t": k * 20.0, "id": cid})
        if cid == "risks":
            cues.append({"t": k * 20.0 + 0.5, "id": "risk-retry"})
    return {"rate": RATE, "duration": 120.0, "sentences": sents,
            "chapters": chapters, "cues": cues}


class Mouth:
    cut_overrun_s = 0.0

    def __init__(self):
        self.on_item_start = self.on_item_end = lambda *a: None

    def say_rendered(self, *a):
        pass

    def stop(self):
        pass


def player():
    p = RecordingPlayer(Mouth())
    p.load(np.zeros(120 * RATE, dtype=np.float32), timeline(), id="pg",
           version=1, title="Review: token refresh")
    return p


def cut_at(p, played):
    """Play from the start of "risks" and cut its sentence at ``played``."""
    p.play(40.0)
    p.on_item_start(TEXT)
    p.on_item_end(TEXT, played)
    assert p.state == "interrupted", p.state


def test_not_started():
    assert describe(player()) == '"Review: token refresh" · recording, not started · 2:00 long'


def test_interrupted_form_and_marker_placement():
    p = player()
    cut_at(p, 1.3)                        # inside "never" (1.2 to 1.6)
    d = describe(p)
    assert d.startswith('"Review: token refresh" · recording, paused at 0:41 of 2:00'), d
    assert "chapter 3 of 6 (risks)" in d, d
    assert "scene risk-retry" in d, d
    assert 'was saying: "The retry loop » never backs off."' in d, d
    assert "carries on by itself after the answer" in d, d


def test_marker_before_the_first_word_and_after_the_last():
    p = player()
    cut_at(p, 0.1)
    assert 'was saying: "» The retry loop never backs off."' in describe(p), describe(p)
    p = player()
    cut_at(p, 2.5)                        # in the pause after "off."
    assert 'was saying: "The retry loop never backs » off."' in describe(p), describe(p)


def test_paused_by_request_says_it_stays_paused():
    p = player()
    p.play(40.0)
    p.on_item_start(TEXT)
    p.pause("paused by request")
    d = describe(p)
    assert "recording, paused at 0:40 of 2:00" in d, d
    assert "stays paused until asked" in d and "by itself" not in d, d


def test_playing_and_finished():
    p = player()
    p.play(40.0)
    p.on_item_start(TEXT)
    d = describe(p)
    assert "recording, playing at 0:40 of 2:00" in d and "chapter 3 of 6 (risks)" in d, d
    assert "was saying" not in d, d
    p.t, p.state = 120.0, "ended"
    assert describe(p) == '"Review: token refresh" · recording, finished · 2:00 long', describe(p)


def test_nothing_loaded_is_empty():
    assert describe(RecordingPlayer(Mouth())) == ""


def test_mode_marker_carries_the_page_field():
    m = prompts.mode_marker("voice", page='"T" · recording, finished · 2:00 long')
    assert ' · page: "T" · recording, finished · 2:00 long' in m, m
    assert "page:" not in prompts.mode_marker("voice"), "empty page leaves no slot"


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception:
                import traceback; traceback.print_exc()
                print(f"  ✗ {name}")
                fails += 1
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
