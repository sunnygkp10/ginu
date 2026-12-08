#!/usr/bin/env python3
"""extensions/48 — the transcriber bias and the correction map
(`vori/extensions/vocab_inbound.py`, `Ears._publish_partial`,
`Session._process_utterance`; Extensions design §4.2, implementation task
48 `vocabinbound`).

Four things are guarded here, and the first is the one the task exists for:

  - **the priority ordering matches the measured truncation direction.**
    `scripts/measure_whisper_prompt_position.py` measured Whisper keeping
    the TAIL of an over-long prompt (nonce first: 0/20, nonce last: 14/20,
    identical padding). So the highest-priority word is rendered LAST. If
    someone flips `HIGHEST_PRIORITY_LAST` without re-running the
    measurement, this fails.
  - **the correction map fires at both call sites, in the right order
    relative to the hallucination strip.** Correcting before the strip
    would let a substitution reshape a caption-corpus artifact and stop the
    strip recognising it, so the order is asserted, not just the presence.
  - **a budget-exceeded entry is excluded and shows up in `dropped`,** with
    a reason. A silent budget is the failure `ext.vocab_effective` exists
    to prevent.
  - **a firing substitution is logged** into the turn log as an
    `outcome: "vocab"` row (VO-10).

Neither Whisper nor Kokoro is loaded: the ASR is a stub returning fixed
text, so this runs offline in milliseconds.

Run:  python scripts/test_extensions_vocab_inbound.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.config import CFG
        from vori.extensions import index as ext_index
        from vori.extensions import vocab, vocab_inbound
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        log_path = os.path.join(tmp, "turn-log.jsonl")
        CFG.TURN_LOG_PATH = log_path
        ext_index.set_active_product("")
        vocab_inbound.reset()

        base = (CFG.WHISPER_PROMPT or "").strip()

        # ── the prompt: base sentence plus words ──────────────────────────
        print("prompt(): the base sentence plus the vocabulary words")
        p = vocab_inbound.prompt()
        check("the base sentence is never dropped", p.startswith(base), p)
        # The seeded 'vori' entry is echo-prone: Whisper repeats prompt words
        # on silence, so it is kept out of the prompt and still corrects.
        check("the echo-prone seeded vori entry is kept out of the prompt",
              "vori" not in p.lower(), p)
        check("CFG is read at call time, so an edit needs no restart",
              _with_base(CFG, vocab_inbound, "different framing.")
              .startswith("different framing."))

        # ── the ordering, against the measurement ─────────────────────────
        print("\nordering: highest priority LAST (measured, not assumed)")
        check("HIGHEST_PRIORITY_LAST is what the measurement found",
              vocab_inbound.HIGHEST_PRIORITY_LAST is True,
              "measure_whisper_prompt_position.py: head 0/20, tail 14/20 — "
              "re-run it before changing this")

        vocab.create_vocab({"written": "Zelbrix", "spoken": "zel-briks",
                            "priority": 1,
                            "hear": ["zelbricks", "sell bricks"]},
                           writer=w, actor="test")
        vocab.create_vocab({"written": "Kwyntel", "spoken": "kwin-tel", "priority": 9},
                           writer=w, actor="test")
        p = vocab_inbound.prompt()
        check("priority 1 beats priority 9",
              p.index("Zelbrix") > p.index("Kwyntel"),
              f"...{p[-60:]!r}")
        check("the most important word is the LAST thing before the audio",
              p.rstrip().rstrip(".").endswith("Zelbrix"), f"...{p[-40:]!r}")

        eff = vocab_inbound.effective()
        check("`included` is in human order — most important first",
              [e["written"] for e in eff["included"]][0] == "Zelbrix",
              eff["included"])

        # ── scope: global always, product-owned only on its product ───────
        print("\nscope: a product's words only while it owns the project")
        vocab.create_vocab({"written": "Halloway", "spoken": "hal-oh-way",
                            "products": ["acme"], "hear": ["hallowway"]}, writer=w, actor="test")
        vocab_inbound.reset()
        check("a product-owned word is out with no active product",
              "Halloway" not in vocab_inbound.prompt())
        check("and its aliases do not rewrite anything either",
              vocab_inbound.correct("hallowway called", site="t")
              == "hallowway called")
        ext_index.set_active_product("acme")
        check("in when that product owns the active project",
              "Halloway" in vocab_inbound.prompt())
        check("and now its aliases fire",
              vocab_inbound.correct("hallowway called", site="t")
              == "Halloway called")
        ext_index.set_active_product("other")
        check("out again under a different product",
              "Halloway" not in vocab_inbound.prompt())
        ext_index.set_active_product("")

        # ── the budget, out loud ──────────────────────────────────────────
        print("\nbudget: excluded is visible, never silent")
        CFG.VOCAB_PROMPT_CHARS = len(base) + 12   # room for exactly one word
        vocab_inbound.reset()
        eff = vocab_inbound.effective()
        got = [e["written"] for e in eff["included"]]
        dropped = {e["written"]: e["reason"] for e in eff["dropped"]}
        check("the highest-priority word is the one that fits",
              got == ["Zelbrix"], got)
        check("the rest are dropped, not silently missing",
              set(dropped) == {"Kwyntel", "vori"}, dropped)
        check("and each says why",
              dropped == {"Kwyntel": "budget", "vori": "echo-prone"}, dropped)
        check("used_chars is the real length of what will be sent",
              eff["used_chars"] == len(eff["prompt"]),
              (eff["used_chars"], len(eff["prompt"])))
        check("used_chars stays inside the budget",
              eff["used_chars"] <= eff["budget_chars"],
              (eff["used_chars"], eff["budget_chars"]))
        check("a dropped word still corrects — it is a word the user says",
              vocab_inbound.correct("vory is up", site="t") == "vori is up",
              vocab_inbound.correct("vory is up", site="t"))
        check("ext.vocab_effective's five keys are all there",
              set(eff) == {"prompt", "budget_chars", "used_chars",
                           "included", "dropped"}, sorted(eff))

        CFG.VOCAB_PROMPT_CHARS = 640
        vocab_inbound.reset()

        # ── the correction map itself ─────────────────────────────────────
        print("\ncorrect(): word-boundary, case-insensitive, longest first")
        check("an alias is rewritten to the written form",
              vocab_inbound.correct("zelbricks shipped", site="t")
              == "Zelbrix shipped")
        check("case-insensitively, and the written form wins verbatim",
              vocab_inbound.correct("ZELBRICKS and Zelbricks", site="t")
              == "Zelbrix and Zelbrix")
        check("longest alias first",
              vocab_inbound.correct("sell bricks today", site="t")
              == "Zelbrix today",
              vocab_inbound.correct("sell bricks today", site="t"))
        check("not inside a longer word",
              vocab_inbound.correct("unzelbricksed", site="t")
              == "unzelbricksed")
        untouched = "nothing to do here"
        check("no match comes back as the same object",
              vocab_inbound.correct(untouched, site="t") is untouched)
        check("the empty string is safe", vocab_inbound.correct("", site="t") == "")

        # ── VO-10: it is on disk ──────────────────────────────────────────
        print("\nVO-10: every firing substitution is in the turn log")
        _truncate(log_path)
        vocab_inbound.correct("zelbricks and vory", site="final")
        rows = _rows(log_path)
        vocab_rows = [r for r in rows if r.get("outcome") == "vocab"]
        check("one row per call that substituted", len(vocab_rows) == 1, rows)
        row = vocab_rows[0] if vocab_rows else {}
        check("it names the site", row.get("site") == "final", row)
        check("it carries both substitutions",
              [(f["heard"], f["written"]) for f in row.get("fired", [])]
              == [("zelbricks", "Zelbrix"), ("vory", "vori")], row)
        check("it carries the sentence whole, before and after",
              row.get("before") == "zelbricks and vory"
              and row.get("after") == "Zelbrix and vori", row)
        _truncate(log_path)
        vocab_inbound.correct("nothing here", site="final")
        check("a call that substituted nothing writes nothing",
              not [r for r in _rows(log_path) if r.get("outcome") == "vocab"])

        _truncate(log_path)
        vocab_inbound.correct("zelbricks", site="final")
        vocab_inbound.correct("zelbricks", site="final")
        check("the final is never deduplicated — two sentences, two rows",
              len(_rows(log_path)) == 2, _rows(log_path))

        # The partial republishes on every chunk. One utterance with one
        # corrected word must not become ten rows saying the same thing.
        _truncate(log_path)
        for growing in ("zelbricks", "zelbricks is", "zelbricks is up"):
            vocab_inbound.correct(growing, site=vocab_inbound.PARTIAL_SITE)
        check("a growing partial logs the substitution once",
              len(_rows(log_path)) == 1, _rows(log_path))
        vocab_inbound.correct("sell bricks is up and vory too",
                              site=vocab_inbound.PARTIAL_SITE)
        check("but a partial whose substitutions CHANGE logs again",
              len(_rows(log_path)) == 2, _rows(log_path))
        vocab_inbound.correct("nothing yet", site=vocab_inbound.PARTIAL_SITE)
        vocab_inbound.correct("sell bricks is up and vory too",
                              site=vocab_inbound.PARTIAL_SITE)
        check("a partial that fires nothing ends the run, so the next "
              "utterance saying the same thing logs again",
              len(_rows(log_path)) == 3, _rows(log_path))

        # ── call site 1: the live partial, AFTER the strip ────────────────
        print("\ncall site 1: Ears._publish_partial, after the tail strip")
        from vori import ears as ears_mod

        ears = _bare_ears(ears_mod)
        seen: list[str] = []
        ears.on_chunk = seen.append
        ears._heard = "zelbricks is up. Thank you."
        ears._publish_partial()
        check("the partial is corrected",
              seen == ["Zelbrix is up."], seen)
        check("and the snapshot the end-of-turn gate reads is too",
              ears._partial_snapshot == "Zelbrix is up.",
              ears._partial_snapshot)

        # Order, not just presence: an alias whose REPLACEMENT would create a
        # hallucinated tail must still be stripped-then-corrected, so the
        # tail survives. Correcting first would have eaten it.
        vocab.create_vocab({"written": "Thank you", "spoken": "thank you",
                            "hear": ["thankyou"]},
                           writer=w, actor="test")
        vocab_inbound.reset()
        ears._heard = "the build is green thankyou"
        seen.clear()
        ears._publish_partial()
        check("the strip runs FIRST — the correction cannot manufacture "
              "an artifact the strip would have eaten",
              seen == ["the build is green Thank you"], seen)
        vocab.delete_vocab("thank-you", writer=w, actor="test")
        vocab_inbound.reset()

        # ── call site 2: the final transcript ─────────────────────────────
        print("\ncall site 2: the final transcript, after asr_artifacts.clean")
        import vori.session as session_mod
        import inspect

        src = inspect.getsource(session_mod.VoiceSession._process_utterance)
        clean_at = src.index("cleaned = asr_artifacts.clean(text)")
        corr_at = src.index('_correct_vocab(text, "final")')
        wake_at = src.index("wake.match_ex(text)")
        check("it runs after asr_artifacts.clean", corr_at > clean_at)
        check("and before wake.match_ex, so an alias for the wake word works",
              corr_at < wake_at)
        check("both sites go through the one guarded helper",
              session_mod._correct_vocab("zelbricks", "final") == "Zelbrix",
              session_mod._correct_vocab("zelbricks", "final"))
        check("the partial and the final are the same substitution",
              session_mod._correct_vocab is not vocab_inbound.correct
              and session_mod._correct_vocab("sell bricks", "final")
              == ears_mod._correct_vocab("sell bricks", "partial"))

        # ── an unreadable vault is a shrug, never a silent recogniser ─────
        print("\nfailure: transcription survives a vault it cannot read")
        with tempfile.TemporaryDirectory() as empty:
            os.environ["VORI_HOME"] = empty
            check("the prompt falls back to the base sentence alone",
                  vocab_inbound.prompt() == base, vocab_inbound.prompt())
            check("and nothing is corrected rather than raising",
                  vocab_inbound.correct("zelbricks", site="t") == "zelbricks")
        os.environ["VORI_HOME"] = tmp
        vocab_inbound.reset()

    print()
    if FAILED:
        print(f"{FAILED} check(s) failed")
        return 1
    print("all checks passed")
    return 0


# ── helpers ──────────────────────────────────────────────────────────────

def _with_base(CFG, vocab_inbound, base: str) -> str:
    """The prompt rendered against a different `CFG.WHISPER_PROMPT`, with
    the field put back afterwards — the "no restart" claim, exercised."""
    was = CFG.WHISPER_PROMPT
    try:
        CFG.WHISPER_PROMPT = base
        return vocab_inbound.prompt()
    finally:
        CFG.WHISPER_PROMPT = was


def _bare_ears(ears_mod):
    """An `Ears` with only the fields `_publish_partial` touches, built
    without `__init__` so no audio device, model or thread is created."""
    import threading

    ears = object.__new__(ears_mod.Ears)
    ears._tail_lock = threading.Lock()
    ears._heard = ""
    ears._tail_bridge = []
    ears._tail_committed = []
    ears._partial_snapshot = ""
    ears._live_word_count = 0
    ears._live_words_at = 0.0
    ears._utt_voiced_frames = 0
    ears._voiced_at_words = 0
    ears.on_chunk = None
    return ears


def _truncate(path: str) -> None:
    open(path, "w").close()


def _rows(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


if __name__ == "__main__":
    raise SystemExit(main())
