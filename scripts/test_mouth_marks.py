"""Cue marks through the mouth (htmlpad §4.2 step 4 and §4.3, task 2.3).

The session takes the marks out of a group of text (`cuemarks.take`), asks
the mouth for a `MarkGroup` (`expect_marks`) and hands it to each `say()`.
Each sentence takes the marks inside it, re-based to the sentence; once the
sentence has a word clock `_synth_loop` turns each into seconds, and the
sentence is announced as `on_item_start(text, cues, marks)`.

Driven with the fixture TTS backend (`inference/backends/fixture.py`: half
a second of audio, one word per 0.1 s for the first five words) on a fake
sink, so no audio device is needed.

    python scripts/test_mouth_marks.py      (also collects under pytest)
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import cuemarks  # noqa: E402
from vori import mouth as mouth_mod  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.cuemarks import run, take  # noqa: E402
from vori.inference.backends.fixture import FixureTextToSpeech  # noqa: E402
from vori.mouth import Mouth  # noqa: E402

RATE = CFG.TTS_SAMPLE_RATE


class Sink:
    chunked_duck = False

    def __init__(self) -> None:
        self.items = []

    def play(self, audio) -> None:
        self.items.append(audio)

    def flush(self) -> None:
        pass


class Log:
    def __init__(self) -> None:
        self.starts: list[tuple] = []
        self.ends: list[tuple] = []
        self.lock = threading.Lock()

    def start(self, *args):
        with self.lock:
            self.starts.append(args)

    def end(self, *args):
        with self.lock:
            self.ends.append(args)


def mouth() -> tuple[Mouth, Log, list]:
    m = Mouth(sink=Sink())
    m._tts = FixureTextToSpeech()
    log = Log()
    m.on_item_start = log.start
    m.on_item_end = log.end
    threads = [threading.Thread(target=m._play_loop_aec, daemon=True),
               threading.Thread(target=m._synth_loop, daemon=True)]
    for t in threads:
        t.start()
    return m, log, threads


def shut(m: Mouth, threads: list) -> None:
    m._closed = True
    m._audio_q.put(None)
    m._text_q.put(None)
    for t in threads:
        t.join(timeout=3)


def wait_for(cond, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def speak(reply_with_runs: str, n_sentences: int):
    """As `_emit` does it: take, expect_marks, say; wait for every end."""
    m, log, threads = mouth()
    clean, marks = take(reply_with_runs)
    group = m.expect_marks(clean, marks) if marks else None
    m.say(clean, marks=group)
    ok = wait_for(lambda: len(log.ends) == n_sentences)
    shut(m, threads)
    assert ok, (log.starts, log.ends)
    return m, log


def cue_time_of_word(m: Mouth, sentence: str, word_index: int) -> float:
    """The karaoke's own time for the `word_index`-th word (0-based)."""
    _, cues = m._synth(sentence)
    word_end = sum(len(w) + 1 for w in sentence.split()[:word_index + 1]) - 1
    return next(s for s, chars in cues if chars >= word_end)


# --- the time rule ------------------------------------------------------------

def test_mark_before_word_five_fires_at_word_fives_cue():
    m, log = speak(f"One two three four {run('risks')}five six.", 1)
    (text, cues, marks), = log.starts
    assert text == "One two three four five six."
    assert marks == [(cue_time_of_word(m, text, 4), "risks")]
    assert abs(marks[0][0] - 0.4) < 1e-9
    # ...which is the time the karaoke lights the "f" of "five"
    o = text.index("five")
    assert marks[0][0] == next(s for s, c in cues if c > o)


def test_mark_at_the_end_of_a_reply_fires_at_the_sentences_end():
    _, log = speak(f"First one here. Second one there. {run('done')}", 2)
    assert len(log.starts[0]) == 2          # no marks: announced as before
    text, cues, marks = log.starts[1]
    assert text == "Second one there."
    assert marks == [(0.5, "done")]         # the fixture's sentence is 0.5 s


def test_marks_split_across_sentences_go_to_their_own_sentence():
    _, log = speak(f"{run('intro')}Start here now. Then {run('mid')}the middle. "
                   f"Plain one. Last {run('end')}word.", 4)
    got = [(a[0], a[2] if len(a) == 3 else None) for a in log.starts]
    assert got == [("Start here now.", [(0.0, "intro")]),
                   ("Then the middle.", [(0.1, "mid")]),
                   ("Plain one.", None),
                   ("Last word.", [(0.1, "end")])], got


def test_marks_are_reported_with_the_items_end():
    _, log = speak(f"Look {run('a')}here.", 1)
    (text, played, marks), = log.ends
    assert text == "Look here." and marks == [(0.1, "a")]
    assert abs(played - 0.5) < 1e-6


def test_no_clock_gives_zero():
    assert cuemarks.mark_times([], [(5, "a"), (0, "b")], 1.0) == [(0.0, "a"), (0.0, "b")]
    assert cuemarks.mark_times(None, [(5, "a")]) == [(0.0, "a")]


def test_trailing_mark_without_end_takes_the_last_cue():
    assert cuemarks.mark_times([(0.0, 3), (0.2, 7)], [(7, "z")]) == [(0.2, "z")]


# --- re-basing ----------------------------------------------------------------

def test_failed_rebase_attaches_at_zero_and_logs():
    m = Mouth(sink=Sink())
    rows = []
    real = mouth_mod.audio_events.record
    mouth_mod.audio_events.record = lambda event, **f: rows.append((event, f)) or True
    try:
        clean, marks = take(f"Alpha beta. Gamma {run('g')}delta.")
        group = m.expect_marks(clean, marks)
        m.say("Something else entirely.", marks=group)     # not in the group
    finally:
        mouth_mod.audio_events.record = real
    item = m._text_q.get_nowait()
    assert item == "Something else entirely." and item.marks == [(0, "g")]
    assert rows == [("page_cue_rebase_failed",
                     {"chars": len("Something else entirely."), "marks": ["g"]})]


def test_opening_clause_parts_share_one_group():
    # `_emit` says a reply's first sentence as [opening clause, the rest],
    # the rest rejoined on blank lines. One group covers both calls.
    m = Mouth(sink=Sink())
    clean, marks = take(f"When the cache is cold on a fresh start, the {run('r')}retry "
                        f"loop spins. Then {run('f')}it settles.")
    group = m.expect_marks(clean, marks)
    m.say("When the cache is cold on a fresh start,", marks=group)
    m.say("the retry loop spins.\n\nThen it settles.", marks=group)
    items = [m._text_q.get_nowait() for _ in range(3)]
    assert [str(i) for i in items] == ["When the cache is cold on a fresh start,",
                                       "the retry loop spins.", "Then it settles."]
    assert [getattr(i, "marks", None) for i in items] == [None, [(4, "r")], [(5, "f")]]


def test_rebase_helper_matches_the_group():
    clean, marks = take(f"A b{run('x')} c. D {run('y')}e.")
    assert cuemarks.rebase(clean, marks, ["A b c.", "D e."]) == [[(4, "x")], [(2, "y")]]


# --- an ordinary reply is untouched -----------------------------------------------

def test_reply_without_markers_is_announced_exactly_as_before():
    reply = ("The build passed on the second try. Two tests were flaky, "
             "both in the audio suite. I re-ran them alone and they were fine.")
    m, log = speak(reply, 3)
    assert all(len(a) == 2 for a in log.starts), log.starts
    assert all(len(a) == 2 for a in log.ends), log.ends
    expected = [(s, m._synth(s)[1] or None) for s in mouth_mod.sentences(reply)]
    assert log.starts == expected
    assert not m._marks and m._playing_marks is None


def test_queued_items_without_marks_are_plain_strings():
    m = Mouth(sink=Sink())
    m.say("One. Two.")
    m.say("Three.", marks=m.expect_marks("Three.", []))
    items = [m._text_q.get_nowait() for _ in range(3)]
    assert [type(i) for i in items] == [str, str, str]


def main() -> int:
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception:
                import traceback
                traceback.print_exc()
                print(f"  ✗ {name}")
                fails += 1
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
