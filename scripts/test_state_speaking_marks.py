"""`speaking.marks` and `speaking.n` on the wire (htmlpad §4.4, task 2.4).

Through the real seam: a `ui.Interface` wired to the session's
conversation callback, writing the conversation slice.

    python scripts/test_state_speaking_marks.py      (also collects under pytest)
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

from vori import ui as uimod  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.bus import MILESTONE, STREAM  # noqa: E402


class Stub:
    def __init__(self, writer):
        self._state_conversation = writer
        self._state_partial_at = 0.0
        self._partial = ""


def wired():
    CFG.STATE_STORE = True
    runtime.reset()
    rt = runtime.get()
    writer = rt.claim("conversation")
    events = []
    iface_sub = rt.bus.subscribe("t", {STREAM, MILESTONE}, events.append)
    s = Stub(writer)
    iface = uimod.Interface(on_line=lambda t: None)
    iface.on_conversation = lambda what, p: VoiceSession._state_conv_event(s, what, p)
    iface.stub = s
    iface.sub = iface_sub
    return rt, iface, events


def done():
    CFG.STATE_STORE = False
    runtime.reset()


def speaking(rt) -> dict:
    data, _ = rt.snapshot("conversation")
    return data["speaking"]


def test_marks_appear_on_speaking_changed():
    rt, iface, events = wired()
    try:
        v0 = rt.store.version("conversation")
        iface.queue_pending("The main risk is the retry loop.")
        iface.mark_spoken("The main risk is the retry loop.",
                          cues=[(0.0, 3), (0.2, 8), (0.4, 13), (0.6, 16)],
                          marks=[(0.6, "risks")])
        sp = speaking(rt)
        assert sp["text"] == "The main risk is the retry loop."
        assert sp["marks"] == [[0.6, "risks"]]
        assert sp["n"] == 1
        assert rt.store.version("conversation") > v0
        iface.sub.drain()
        kinds = [e.kind for e in events]
        assert "speaking_changed" in kinds, kinds
    finally:
        done()


def test_an_ordinary_sentence_carries_n_and_no_marks():
    rt, iface, _ = wired()
    try:
        iface.mark_spoken("One.", cues=[(0.0, 4)])
        sp = speaking(rt)
        assert "marks" not in sp and sp["n"] == 1
        assert set(sp) == {"text", "cues", "spoken_chars", "n"}
    finally:
        done()


def test_n_counts_sentences_not_republishes():
    rt, iface, _ = wired()
    try:
        iface.mark_spoken("First.", cues=[(0.0, 6)], marks=[(0.0, "a")])
        n1 = speaking(rt)["n"]
        iface.queue_pending("Unrelated forecast.")       # re-publishes speaking
        assert speaking(rt)["n"] == n1
        assert speaking(rt)["marks"] == [[0.0, "a"]]
        iface.mark_spoken("Second.", cues=[(0.0, 7)])
        sp = speaking(rt)
        assert sp["n"] == n1 + 1 and "marks" not in sp   # marks do not leak on
        iface.finish_spoken(1.0)
        sp = speaking(rt)
        assert sp["text"] == "" and "marks" not in sp and sp["n"] == n1 + 1
    finally:
        done()


def test_a_recorded_sentence_counts_too():
    rt, iface, _ = wired()
    try:
        iface.mark_spoken("Recorded line.", cues=[(0.0, 8)], commit=False,
                          marks=[(0.0, "intro")])
        sp = speaking(rt)
        assert sp["n"] == 1 and sp["marks"] == [[0.0, "intro"]]
    finally:
        done()


def test_an_old_payload_without_the_new_keys_still_applies():
    # A UI that predates 2.4 (or a test double) sends neither key.
    rt, iface, _ = wired()
    try:
        VoiceSession._state_conv_event(
            iface.stub, "pending",
            {"pending": [], "speaking": "Plain.", "cues": [[0.0, 6]]})
        sp = speaking(rt)
        assert sp["text"] == "Plain." and sp["n"] == 0 and "marks" not in sp
    finally:
        done()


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
