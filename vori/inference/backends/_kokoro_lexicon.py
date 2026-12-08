"""Product words Kokoro's G2P does not know, pronounced by hand.

The espeak-ng fallback is deliberately absent (licence — see
`tts_kokoro_torch._stub_espeak_if_absent`), so misaki drops any word that is
not in its dictionary ("EspeakFallback not Enabled: OOD words will be
skipped") and the sentence is spoken with the word missing. A word listed
here is added to the pipeline's gold lexicon right after construction.

Both Kokoro backends build a `KPipeline`; both call `apply()` on it, so the
table lives in exactly one place. Phonemes are misaki's American set, in the
format its own lexicon uses (`ʤ` for the J sound, `ˈ` before the stressed
vowel).

`vori` is not listed: it is out of dictionary too and is still skipped.
Left as it was on purpose; add a row here when it should be spoken.
"""
from __future__ import annotations

#: lowercase word -> phonemes. Capitalised, possessive and plural forms are
#: derived in `apply()`.
PRONUNCIATIONS: dict[str, str] = {
    "ginu": "ʤˈinu",  # soft G, "jee-noo": the letter G, then "new"
}


def _forms() -> dict[str, str]:
    out: dict[str, str] = {}
    for word, ph in PRONUNCIATIONS.items():
        out[word] = ph
        out[word.capitalize()] = ph
        for suffix, tail in (("'s", "z"), ("s", "z")):
            out[word + suffix] = ph + tail
            out[word.capitalize() + suffix] = ph + tail
    return out


def apply(pipeline) -> None:
    """Register every entry on the pipeline's G2P lexicon. A pipeline whose
    G2P has no English lexicon (a non-English `lang_code`) is left alone."""
    golds = getattr(getattr(getattr(pipeline, "g2p", None), "lexicon", None),
                    "golds", None)
    if golds is None:
        return
    golds.update(_forms())
