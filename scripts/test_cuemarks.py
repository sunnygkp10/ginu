"""Cue marks: the sentinel runs and `take()` (htmlpad §4.2, task 2.1).

Run:  python scripts/test_cuemarks.py      (also collects under pytest)
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import cuemarks  # noqa: E402
from vori.cuemarks import SENTINEL_CLOSE as C, SENTINEL_OPEN as O, run, take  # noqa: E402


def test_sentinels_are_private_use_code_points():
    assert (O, C) == ("", "")
    assert O.strip() == O and C.strip() == C


def test_no_sentinels_comes_back_identical():
    for text in ("", "Hello there.", "  padded  ", "Two.\n\nParagraphs."):
        clean, marks = take(text)
        assert clean is text
        assert marks == []


def test_zero_marks_after_dropping_everything():
    clean, marks = take(f"Lone {O}open and lone {C}close.")
    assert clean == "Lone open and lone close."
    assert marks == []


def test_one_mark_is_the_offset_of_the_next_word():
    text = f"The main risk {run('risks')} is the retry loop."
    clean, marks = take(text)
    assert clean == "The main risk is the retry loop."
    assert marks == [(clean.index("is the"), "risks")]


def test_mark_glued_to_a_word():
    clean, marks = take(f"The main risk {run('risks')}is the retry loop.")
    assert clean == "The main risk is the retry loop."
    assert marks == [(14, "risks")]
    clean, marks = take(f"The main risk{run('risks')} is the retry loop.")
    assert clean == "The main risk is the retry loop."
    assert marks == [(13, "risks")]


def test_several_marks_in_order():
    text = (f"{run('intro')}First the setup, then {run('risks')} the risk, "
            f"and finally {run('fix')} the fix.")
    clean, marks = take(text)
    assert clean == "First the setup, then the risk, and finally the fix."
    assert marks == [(0, "intro"),
                     (clean.index("the risk"), "risks"),
                     (clean.index("the fix"), "fix")]


def test_adjacent_marks_share_one_offset_and_keep_order():
    clean, marks = take(f"Look {run('a')} {run('b')} here.")
    assert clean == "Look here."
    assert marks == [(5, "a"), (5, "b")]


def test_mark_at_the_end():
    clean, marks = take(f"That is all. {run('done')}")
    assert clean == "That is all."
    assert marks == [(len(clean), "done")]
    clean, marks = take(f"That is all.{run('done')}")
    assert clean == "That is all."
    assert marks == [(len(clean), "done")]


def test_malformed_id_is_dropped():
    for bad in ("Risks", "1risks", "risk_s", "", "a" * 41, "-x"):
        clean, marks = take(f"Look {run(bad)} here.")
        assert clean == "Look here.", bad
        assert marks == [], bad
    # Whitespace inside is not a run at all: the stray sentinels go and the
    # words between them stay, so a broken run can never eat speech.
    assert take(f"Look {run('has space')} here.") == ("Look has space here.", [])
    clean, marks = take(f"Look {run('Bad')} here {run('good-1')} now.")
    assert marks == [(clean.index("now"), "good-1")]


def test_longest_valid_id():
    anchor = "a" + "b" * 39
    assert cuemarks.valid_id(anchor)
    assert take(f"x {run(anchor)}y")[1] == [(2, anchor)]


def test_unclosed_run_before_a_real_one():
    clean, marks = take(f"a {O}broken b {run('ok')}c")
    assert marks == [(clean.index("c"), "ok")]
    assert O not in clean and C not in clean


def test_offsets_index_the_clean_text():
    text = f"{run('a')}One, {run('b')}two {run('c')}three."
    clean, marks = take(text)
    assert [clean[o:o + 3] for o, _ in marks] == ["One", "two", "thr"]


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
