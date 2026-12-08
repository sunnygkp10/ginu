"""The `<at>` tag through the stripper and the splitters (htmlpad §4.2, task 2.2).

Pins three things:

- the stripper writes the sentinel run at the tag's position however the
  tag is split across chunks, drops a bad or unclosed tag, and gives back
  the text of an `<at>` that never closes;
- the sentence splitters are blind to runs: splitting and then removing
  the runs gives the same pieces as removing the runs and then splitting,
  for the splitting fixtures below with runs inserted at random positions;
- a reply with no marker goes through every function byte for byte as
  before.

Run:  python scripts/test_speech_filter_marks.py      (also collects under pytest)
"""
from __future__ import annotations

import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import speech_filter as sf  # noqa: E402
from vori.cuemarks import SENTINEL_CLOSE, SENTINEL_OPEN, run, take  # noqa: E402

_RUNS = re.compile(f"{SENTINEL_OPEN}[^{SENTINEL_CLOSE}]*{SENTINEL_CLOSE}")


def unrun(s: str) -> str:
    return _RUNS.sub("", s)


def strip_all(chunks: list[str]) -> tuple[str, list, list, list]:
    st = sf.VisualStripper()
    spoken, vis, hold, later = [], [], [], []
    for ch in chunks:
        s, v, h, l_ = st.feed(ch)
        spoken.append(s)
        vis += v
        hold += h
        later += l_
    s, v, h, l_ = st.flush()
    spoken.append(s)
    return "".join(spoken), vis + v, hold + h, later + l_


def every_split(text: str):
    yield [text]
    for i in range(1, len(text)):
        yield [text[:i], text[i:]]


def every_double_split(text: str):
    for i in range(1, len(text)):
        for j in range(i + 1, len(text)):
            yield [text[:i], text[i:j], text[j:]]


# --- the stripper -----------------------------------------------------------

def test_tag_becomes_a_run_at_its_position_across_every_chunk_split():
    text = "The main risk <at>risks</at> is the retry loop."
    want = f"The main risk {run('risks')} is the retry loop."
    for chunks in every_split(text):
        assert strip_all(chunks)[0] == want, chunks
    for chunks in every_double_split(text):
        assert strip_all(chunks)[0] == want, chunks


def test_tag_beside_other_tags_across_every_chunk_split():
    text = "See <at>a</at><visual>x = 1</visual> and <at>b-2</at>then<later>L</later>."
    want = (f"See {run('a')} and {run('b-2')}then.", ["x = 1"], [], ["L"])
    for chunks in every_split(text):
        assert strip_all(chunks) == want, chunks


def test_whitespace_inside_the_tag_is_trimmed():
    assert strip_all(["a <at> risks </at>b"])[0] == f"a {run('risks')}b"


def test_bad_id_is_dropped_not_spoken():
    for bad in ("Risks", "risk_s", "", "1x", "a" * 41):
        assert strip_all([f"a <at>{bad}</at>b"])[0] == "a b", bad


def test_unclosed_tag_at_end_of_turn_is_dropped():
    for chunks in every_split("Look here <at>risks"):
        assert strip_all(chunks)[0] == "Look here ", chunks


def test_an_at_that_never_closes_gives_its_text_back():
    tail = " this point the cache is cold, so every request misses it."
    text = "We are <at>" + tail + " <visual>v</visual> End."
    want = ("We are " + tail + "  End.", ["v"], [], [])
    for chunks in every_split(text):
        assert strip_all(chunks) == want, chunks


def test_content_at_the_length_limit_is_judged_the_same_in_any_chunking():
    for n in (sf._AT_MAX - 1, sf._AT_MAX, sf._AT_MAX + 1):
        text = "a <at>" + " " * (n - 5) + "risks</at> b"
        once = strip_all([text])
        for chunks in every_split(text):
            assert strip_all(chunks) == once, (n, chunks)


def test_text_without_the_tag_is_unchanged():
    texts = ["Plain words. And more.", "a < b and c > d", "<a>not ours</a>",
             "an <atom> here", "x <visual>v</visual> y"]
    for text in texts:
        for chunks in every_split(text):
            out = strip_all(chunks)[0]
            assert SENTINEL_OPEN not in out
    assert strip_all(["a < b and <atom> c"])[0] == "a < b and <atom> c"


# --- the splitters ----------------------------------------------------------

FIXTURES = [
    "I found it... the cache... is not clearing. Then it restarts. Done.",
    "Dr. Smith said so. Mr. Jones disagreed, e.g. about the plan. Fine.",
    "First paragraph ends here\n\nSecond paragraph. \"Quoted start.\" (Aside.) 42 is next.",
    "Is it working? Yes! It is. …And then nothing.",
    "No terminal punctuation at all, just a clause that runs on",
    ("A very long run-on sentence " * 6 + "that keeps going, and going, "
     "and going past every limit, with commas, and more commas, and still "
     "more words until the splitter has to cut it somewhere sensible."),
    "x" * 300 + " tail. Next one.",
    "Short. ",
    "  leading and trailing whitespace.  Second.  ",
    "Version v. 2 is out. It is fine.",
    "Price is 1,000 dollars. Then 2. Then three.",
]


def insert_runs(text: str, rng: random.Random, n: int) -> str:
    pos = sorted(rng.randrange(len(text) + 1) for _ in range(n))
    out, last = [], 0
    for k, p in enumerate(pos):
        out.append(text[last:p])
        out.append(run(f"m{k}"))
        last = p
    out.append(text[last:])
    return "".join(out)


def test_sentences_property_runs_are_zero_width():
    rng = random.Random(4242)
    for text in FIXTURES:
        plain = sf.sentences(text)
        for _ in range(200):
            marked = insert_runs(text, rng, rng.randint(1, 4))
            pieces = sf.sentences(marked)
            assert [unrun(p) for p in pieces] == sf.sentences(unrun(marked)) == plain, marked
            # no run is lost or duplicated, and their order is kept
            assert _RUNS.findall("".join(pieces)) == _RUNS.findall(marked)


def test_split_complete_property_runs_are_zero_width():
    rng = random.Random(77)
    for text in FIXTURES:
        for cut in range(0, len(text) + 1, 3):
            buf = text[:cut]
            plain = sf.split_complete(buf)
            for _ in range(10):
                marked = insert_runs(buf, rng, rng.randint(1, 3))
                head, tail = sf.split_complete(marked)
                assert (unrun(head), unrun(tail)) == plain, marked
                assert _RUNS.findall(head + tail) == _RUNS.findall(marked)


def test_a_run_at_a_sentence_boundary_starts_the_next_sentence():
    for marked in (f"One. {run('a')}Two.", f"One.{run('a')} Two.",
                   f"One. {run('a')} Two."):
        assert sf.sentences(marked) == ["One.", f"{run('a')}Two."], marked
    head, tail = sf.split_complete(f"One.{run('a')} Two")
    assert head == "One. " and tail == f"{run('a')}Two"


def test_a_trailing_run_waits_in_the_buffer_for_its_word():
    head, tail = sf.split_complete(f"One. Two.\n\n{run('a')}")
    assert unrun(head) == "One. Two.\n\n"
    assert tail == run("a")


def test_marked_reply_end_to_end_is_the_clean_reply_with_offsets():
    reply = "The main risk <at>risks</at> is the retry loop. The fix <at>fix</at>is a cap."
    spoken = strip_all([reply])[0]
    pieces = sf.sentences(sf.speakable(spoken))
    got = [take(p) for p in pieces]
    assert got == [("The main risk is the retry loop.", [(14, "risks")]),
                   ("The fix is a cap.", [(8, "fix")])]


def test_no_marker_paths_are_byte_for_byte():
    # The plain implementations are what run when there is no sentinel, and
    # these are the same objects the module exported before the tag existed.
    for text in FIXTURES:
        assert sf.sentences(text) == sf._sentences(text)
        assert sf.split_complete(text) == sf._split_complete(text)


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
