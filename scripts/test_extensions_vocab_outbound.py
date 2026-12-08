#!/usr/bin/env python3
"""extensions/49 — the pronunciation substitution on the way out
(`vori/extensions/vocab_outbound.py`, `Mouth._synth`, `Mouth._disk_path`;
Extensions design §4.2, implementation task 49 `vocaboutbound`).

The trap this whole task is about: the string `speech_filter.speakable()`
produces is ALSO what the screen shows and what the karaoke cue walk
indexes into. So the guards here are three, and the middle one is the
point:

  - the respelling reaches the synthesiser's input
  - the screen-bound string and the cue indices are provably untouched —
    every cue still indexes the ORIGINAL text (the respelled string is
    longer, so an index past the original's length would be caught), the
    label the conversation renders is the original, and `speakable()`
    itself never respells
  - the disk cache key moves when the vocabulary revision moves, and
    stays put when anything else about an entry is edited

Plus the claim the design told us to confirm rather than assume: an
unmatched (respelled) token needs no new handling in `_synth` — it lands
in `pending` and the next anchor spreads its MEASURED span across the
characters of the original word. Asserted below against real numbers.

Kokoro is never loaded: a fake pipeline stands in, yielding the tokens and
timestamps the real one yields, so this runs offline in milliseconds.

Run:  python scripts/test_extensions_vocab_outbound.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# ── a Kokoro stand-in ────────────────────────────────────────────────────

class FakeToken:
    """What `KPipeline.join_timestamps` fills in: the grapheme it used and
    the duration predictor's real seconds for it."""

    def __init__(self, text: str, start: float, end: float) -> None:
        self.text, self.start_ts, self.end_ts = text, start, end


class FakeResult:
    def __init__(self, audio, tokens) -> None:
        self.audio, self.tokens = audio, tokens


class FakePipeline:
    """One token per whitespace-separated word, half a second each, and
    audio exactly as long as the tokens claim. Records every string it was
    handed — which is the whole question this test asks."""

    SLOT = 0.5
    SPOKEN = 0.4

    def __init__(self) -> None:
        self.seen: list[str] = []

    def __call__(self, text: str, voice=None, speed=None):
        import numpy as np

        from vori.config import CFG

        self.seen.append(text)
        tokens, t = [], 0.0
        for word in text.split():
            tokens.append(FakeToken(word, t, t + self.SPOKEN))
            t += self.SLOT
        n = max(1, int(CFG.TTS_SAMPLE_RATE * t))
        yield FakeResult(np.zeros(n, dtype="float32"), tokens)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import vocab, vocab_outbound
        from vori.inference.backends.tts_kokoro_torch import KokoroTorchTTS
        from vori.mouth import Mouth
        from vori.speech_filter import speakable
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        vocab_outbound.reset()

        # ── the substitution itself ───────────────────────────────────────
        print("respell(): whole words, case-insensitive, longest first")
        seeded = vocab.get_vocab("vori")
        check("the seeded vori entry is the fixture",
              seeded is not None and seeded["written"] == "vori"
              and seeded["spoken"] == "vor-ee", seeded)

        check("the written form is respelled",
              vocab_outbound.respell("vori is here") == "vor-ee is here",
              vocab_outbound.respell("vori is here"))
        check("capitalised too, and the respelling wins verbatim",
              vocab_outbound.respell("Vori and VORI") == "vor-ee and vor-ee",
              vocab_outbound.respell("Vori and VORI"))
        check("a possessive still anchors on the word edge",
              vocab_outbound.respell("vori's turn") == "vor-ee's turn",
              vocab_outbound.respell("vori's turn"))
        check("not inside a longer word",
              vocab_outbound.respell("favorite avorio") == "favorite avorio",
              vocab_outbound.respell("favorite avorio"))
        untouched = "nothing to do here"
        check("text with no match comes back as the same object",
              vocab_outbound.respell(untouched) is untouched)
        check("the empty string is safe", vocab_outbound.respell("") == "")

        vocab.create_vocab({"written": "vori pro", "spoken": "vor-ee proh",
                            "hear": ["vory pro"]}, writer=w, actor="test")
        check("a multi-word entry wins over its own prefix",
              vocab_outbound.respell("vori pro and vori")
              == "vor-ee proh and vor-ee",
              vocab_outbound.respell("vori pro and vori"))

        vocab.create_vocab({"written": "kokoro", "spoken": "kokoro",
                            "hear": ["cocoro"]}, writer=w, actor="test")
        check("spoken == written substitutes nothing",
              vocab_outbound.respell("kokoro speaks") == "kokoro speaks",
              vocab_outbound.respell("kokoro speaks"))

        off = vocab.create_vocab({"written": "gizmo", "spoken": "giz-moh",
                                  "hear": ["gizmoh"]}, writer=w, actor="test")
        check("an enabled entry substitutes",
              vocab_outbound.respell("the gizmo") == "the giz-moh")
        vocab.update_vocab(off["slug"], {"enabled": False}, writer=w, actor="test")
        check("a disabled one does not",
              vocab_outbound.respell("the gizmo") == "the gizmo",
              vocab_outbound.respell("the gizmo"))
        vocab.delete_vocab(off["slug"], writer=w, actor="test")

        # ── speakable() is not where this happens ─────────────────────────
        print("\nthe screen-bound string is never respelled")
        line = speakable("vori is listening.")
        check("speakable() keeps the written form", "vori" in line, line)
        check("speakable() never emits the respelling", "vor-ee" not in line, line)

        # ── _synth: respelled input, original-indexed cues ────────────────
        print("\nMouth._synth respells only the copy Kokoro is handed")
        m = Mouth()
        fake = FakePipeline()
        # T1.3: the double goes at the backend's own pipeline, not at
        # `Mouth._tts` — the token-to-WordTiming conversion is the
        # backend's now and this test wants the real one, exactly as
        # `scripts/test_karaoke.py` does.
        backend = KokoroTorchTTS()
        backend._pipeline = fake
        m._tts = backend

        text = "hello vori there"
        audio, cues = m._synth(text)
        check("the pipeline got the respelling",
              fake.seen == ["hello vor-ee there"], fake.seen)
        check("the caller's string is untouched", text == "hello vori there", text)
        check("audio came back", audio is not None and len(audio) > 0)

        idx = [c[1] for c in cues]
        times = [c[0] for c in cues]
        check("every cue indexes the ORIGINAL string, not the respelled one",
              all(1 <= i <= len(text) for i in idx),
              f"{idx} against len={len(text)} (respelled is "
              f"{len('hello vor-ee there')})")
        check("cues never move the cursor backwards",
              all(b >= a for a, b in zip(idx, idx[1:])), idx)
        check("cue times never move backwards",
              all(b >= a for a, b in zip(times, times[1:])), times)
        check("the line finishes on its own last character",
              idx[-1] == len(text), idx)
        check("a cue slices the original text sensibly",
              text[:idx[0]] == "hello", repr(text[:idx[0]]))

        # The confirmation the design asked for: an unmatched token is not a
        # gap. "vor-ee" is nowhere in "hello vori there", so it goes to
        # `pending`, and "there" — the next anchor — spreads the six
        # characters between them (" vori ") across the span the model
        # actually measured for that token.
        crawl = [c for c in cues if 6 <= c[1] <= 11]
        check("the skipped word is crawled character by character",
              [c[1] for c in crawl] == [6, 7, 8, 9, 10, 11], crawl)
        span_lo, span_hi = FakePipeline.SLOT, 2 * FakePipeline.SLOT
        check("across the respelled token's own MEASURED span, not invented",
              crawl and all(span_lo <= c[0] <= span_hi for c in crawl), crawl)
        check("and the crawl actually advances in time",
              all(b[0] > a[0] for a, b in zip(crawl, crawl[1:])), crawl)

        # Control: the same sentence with no entry in play takes the
        # ordinary matched path — same original string, no crawl.
        vocab.update_vocab("vori", {"enabled": False}, writer=w, actor="test")
        fake.seen.clear()
        _audio2, cues2 = m._synth(text)
        check("with the entry off, Kokoro gets the written form",
              fake.seen == ["hello vori there"], fake.seen)
        check("and the word is matched whole, not crawled",
              [c[1] for c in cues2] == [5, 10, 16], cues2)
        vocab.update_vocab("vori", {"enabled": True}, writer=w, actor="test")

        # ── the label the conversation renders ────────────────────────────
        print("\nthe label handed to the UI is the original, through the queue")
        m2 = Mouth()
        _backend2 = KokoroTorchTTS()
        _backend2._pipeline = FakePipeline()
        m2._tts = _backend2
        t = threading.Thread(target=m2._synth_loop, daemon=True)
        t.start()
        m2._text_q.put("hello vori there")
        m2._text_q.put(None)
        t.join(timeout=10)
        check("the synth loop finished", not t.is_alive())
        queued = m2._audio_q.get(timeout=5)
        check("the label is the written form the screen shows",
              m2._labels.get(id(queued)) == "hello vori there",
              m2._labels)
        check("its cues index that same string",
              all(1 <= i <= len("hello vori there")
                  for _s, i in m2._cues.get(id(queued), [])),
              m2._cues.get(id(queued)))

        # ── the disk cache key ────────────────────────────────────────────
        print("\nthe TTS disk cache key follows the vocabulary revision")
        phrase = "hello vori there"
        rev0, key0 = vocab_outbound.revision(), m._disk_path(phrase)
        check("the revision is stable when nothing changes",
              vocab_outbound.revision() == rev0 and m._disk_path(phrase) == key0)
        check("a different phrase still keys differently",
              m._disk_path("something else") != key0)

        vocab.update_vocab("vori", {"note": "a longer explanation",
                                    "priority": 9, "bias": 2.5,
                                    "hear": ["vory", "vorey", "wori"]},
                           writer=w, actor="test")
        check("editing note/priority/bias/hear does NOT move the revision",
              vocab_outbound.revision() == rev0, vocab_outbound.revision())
        check("...so the cached clip is kept", m._disk_path(phrase) == key0)

        vocab.update_vocab("vori", {"spoken": "vore-eye"}, writer=w, actor="test")
        rev1 = vocab_outbound.revision()
        check("editing spoken moves the revision", rev1 != rev0, (rev0, rev1))
        key1 = m._disk_path(phrase)
        check("...and retires the cached clip", key1 != key0)
        check("the respelling really did change",
              vocab_outbound.respell("vori") == "vore-eye",
              vocab_outbound.respell("vori"))

        added = vocab.create_vocab({"written": "widget", "spoken": "wid-jet",
                                    "hear": ["widgit"]}, writer=w, actor="test")
        rev2 = vocab_outbound.revision()
        check("adding an entry moves it", rev2 != rev1, (rev1, rev2))
        vocab.update_vocab(added["slug"], {"enabled": False}, writer=w, actor="test")
        rev3 = vocab_outbound.revision()
        check("disabling one moves it", rev3 != rev2, (rev2, rev3))
        check("disabling is the same state as never having it",
              rev3 == rev1, (rev1, rev3))
        vocab.delete_vocab(added["slug"], writer=w, actor="test")
        check("deleting it comes back to where we were",
              vocab_outbound.revision() == rev1, vocab_outbound.revision())

        vocab.update_vocab("vori", {"spoken": "vor-ee"}, writer=w, actor="test")
        check("and restoring the respelling restores the key",
              m._disk_path(phrase) == key0, (m._disk_path(phrase), key0))

        # ── an unreadable vault is a shrug, never a silent mouth ──────────
        # Deliberately no reset() first: switching vaults has to be noticed
        # by the signature itself, not by a test being polite.
        print("\nno vocabulary is not an error")
        with tempfile.TemporaryDirectory() as empty:
            os.environ["VORI_HOME"] = empty
            check("respell() passes text straight through",
                  vocab_outbound.respell("vori is here") == "vori is here")
            check("revision() still answers",
                  isinstance(vocab_outbound.revision(), str)
                  and len(vocab_outbound.revision()) == 8,
                  vocab_outbound.revision())
        os.environ["VORI_HOME"] = tmp
        vocab_outbound.reset()

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
