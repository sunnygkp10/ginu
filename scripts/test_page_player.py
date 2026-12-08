"""RecordingPlayer (design 14.3, task 3C.1) against a fake mouth.

    python scripts/test_page_player.py      (also collects under pytest)
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np

from vori.pages.player import RecordingPlayer

def approx(a, b, tol=1e-6):
    return abs(a - b) <= tol


RATE = 1000   # tiny rate keeps arrays small
LEN = 3.0     # seconds per sentence
N = 6


class FakeMouth:
    cut_overrun_s = 0.0

    def __init__(self):
        self.calls = []     # (text, audio, cues, marks)
        self.stops = 0
        self.on_item_start = lambda *a: None
        self.on_item_end = lambda *a: None
        self.fire_on_stop = None   # (text, played) fired synchronously by stop()

    def say_rendered(self, text, audio, cues, marks=None):
        self.calls.append((text, audio, cues, marks))

    def stop(self):
        self.stops += 1
        if self.fire_on_stop:
            t, p = self.fire_on_stop
            self.fire_on_stop = None
            self.on_item_end(t, p)


def make():
    sents = []
    for i in range(N):
        sents.append({"i": i, "s0": int(i * LEN * RATE), "s1": int((i + 1) * LEN * RATE),
                      "text": f"Sentence number {i}.",
                      "cues": [[0.0, 3], [1.0, 12], [2.0, 17]],
                      "marks": [[1.5, f"a{i}"]]})
    tl = {"rate": RATE, "duration": N * LEN, "sentences": sents}
    pcm = np.ones(int(N * LEN * RATE), dtype=np.float32)
    return tl, pcm


def setup():
    m = FakeMouth()
    pubs = []
    p = RecordingPlayer(m, {"publish": pubs.append})
    tl, pcm = make()
    m.on_item_start, m.on_item_end = p.on_item_start, p.on_item_end
    p.load(pcm, tl)
    return m, p, tl, pubs


def play_through(m, p, tl, upto):
    """Mouth plays sentences 0..upto-1 to completion, in order."""
    for k in range(upto):
        text = tl["sentences"][k]["text"]
        p.on_item_start(text)
        p.on_item_end(text, LEN)


def test_play_to_end():
    m, p, tl, _ = setup()
    p.play()
    assert p.state == "playing"
    play_through(m, p, tl, N)
    assert p.state == "ended"
    assert [c[0] for c in m.calls] == [s["text"] for s in tl["sentences"]]
    assert p.snapshot()["t"] == N * LEN


def test_feeds_two_ahead_only():
    m, p, tl, _ = setup()
    p.play()
    assert len(m.calls) == 2
    p.on_item_start(tl["sentences"][0]["text"])
    assert len(m.calls) == 3


def test_outside_cut_interrupts_at_played_point():
    m, p, tl, _ = setup()
    p.play()
    play_through(m, p, tl, 3)
    p.on_item_start(tl["sentences"][3]["text"])
    p.on_item_end(tl["sentences"][3]["text"], 1.2)
    assert p.state == "interrupted"
    assert approx(p.snapshot()["t"], 3 * LEN + 1.2)


def test_overrun_backs_up_and_floors_at_start():
    m, p, tl, _ = setup()
    m.cut_overrun_s = 0.25
    p.play()
    p.on_item_start(tl["sentences"][0]["text"])
    p.on_item_end(tl["sentences"][0]["text"], 1.0)
    assert approx(p.snapshot()["t"], 0.75)
    p.play(0.0)
    p.on_item_start(tl["sentences"][0]["text"])
    p.on_item_end(tl["sentences"][0]["text"], 0.1)
    assert p.snapshot()["t"] == 0.0


def test_resume_feeds_remainder_of_sentence():
    m, p, tl, _ = setup()
    p.play()
    play_through(m, p, tl, 3)
    s3 = tl["sentences"][3]["text"]
    p.on_item_start(s3)
    p.on_item_end(s3, 1.2)
    n = len(m.calls)
    p.resume()
    assert p.state == "playing"
    text, audio, cues, marks = m.calls[n]
    assert text == s3
    assert approx(audio.size / RATE, LEN - 1.2)
    # cues shifted, mark at 1.5 -> 0.3 into the slice
    assert len(marks) == 1 and marks[0][1] == "a3" and approx(marks[0][0], 0.3)
    assert cues[0] == [0.0, 12]
    assert audio[0] == 0.0 and audio[-1] == 1.0   # fade-in only on a mid slice


def test_pause_then_outside_callback_is_not_interrupted():
    m, p, tl, _ = setup()
    p.play()
    s0 = tl["sentences"][0]["text"]
    p.on_item_start(s0)
    m.fire_on_stop = (s0, 0.5)   # the mouth reports the cut during our stop
    p.pause("muted")
    assert p.state == "paused" and p.reason == "muted"
    assert approx(p.snapshot()["t"], 0.5)
    # and a late report after stop() returned is not an interruption either
    p.on_item_end(s0, 0.6)
    assert p.state == "paused"


def test_late_callback_after_pause_refines_t():
    m, p, tl, _ = setup()
    p.play()
    s0 = tl["sentences"][0]["text"]
    p.on_item_start(s0)
    p.pause()
    p.on_item_end(s0, 0.7)
    assert p.state == "paused"
    assert approx(p.snapshot()["t"], 0.7)


def test_seek_while_playing_refeeds_and_stays_playing():
    m, p, tl, _ = setup()
    p.play()
    p.on_item_start(tl["sentences"][0]["text"])
    n, stops = len(m.calls), m.stops
    p.seek(10.0)   # inside sentence 3, 1.0 s in
    assert m.stops == stops + 1
    assert p.state == "playing"
    assert m.calls[n][0] == tl["sentences"][3]["text"]
    assert approx(m.calls[n][1].size / RATE, 2.0)
    assert m.calls[n + 1][0] == tl["sentences"][4]["text"]
    assert approx(p.snapshot()["t0"], 10.0)


def test_seek_while_paused_only_moves_t():
    m, p, tl, _ = setup()
    p.play()
    p.on_item_start(tl["sentences"][0]["text"])
    p.pause()
    n, stops = len(m.calls), m.stops
    p.seek(7.0)
    assert p.state == "paused" and len(m.calls) == n and m.stops == stops
    assert p.snapshot()["t"] == 7.0


def test_foreign_sentence_with_same_words_is_not_ours():
    m, p, tl, _ = setup()
    p.play()
    p.on_item_start(tl["sentences"][0]["text"])
    # another speaker's sentence with sentence 1's words ends short while
    # ours (sentence 0) is the one playing: not ours, no interruption
    p.on_item_end(tl["sentences"][1]["text"], 0.4)
    assert p.state == "playing"


def test_foreign_start_does_not_claim_our_slot():
    m, p, tl, _ = setup()
    p.play()
    p.on_item_start("Somebody else entirely.")
    assert len(m.calls) == 2          # nothing of ours started: nothing fed
    p.on_item_end("Somebody else entirely.", 0.2)
    assert p.state == "playing"


def test_publishes_on_change():
    m, p, tl, pubs = setup()
    n = len(pubs)
    p.play()
    p.on_item_start(tl["sentences"][0]["text"])
    assert len(pubs) >= n + 2 and pubs[-1]["state"] == "playing"


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except AssertionError:
                import traceback; traceback.print_exc()
                print(f"  ✗ {name}")
                fails += 1
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
