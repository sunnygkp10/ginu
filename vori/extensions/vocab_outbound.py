"""Pronunciation substitution on the way OUT (Extensions design §4.2,
implementation task 49 `vocaboutbound`).

A vocabulary entry's `spoken` field is a respelling for the synthesiser:
`vori` written, `vor-ee` said. This module owns turning the entries on disk
into that substitution, and nothing else — `vocab.py` (task 47) owns the
entry, `vocabinbound` (task 48) owns the transcriber side.

**The trap, and the whole reason this is its own module.** The string
`speech_filter.speakable()` produces is not only what Kokoro is handed. It
is also what the conversation slice shows on screen and what the karaoke
cue walk in `Mouth._synth` indexes into — cues are `(seconds, characters
of that string said by then)`. Substituting `vor-ee` into it would light
the wrong characters of a line that now reads "vor-ee" to the user.

So `respell()` is applied in exactly one place: on the copy of the text
`Mouth._synth` hands to the TTS pipeline. The `text` the walk searches and
the cues index into is the original, untouched. A respelled token then
fails to find itself during the forward walk — which is a case the walk
already handles, and handles well: unmatched tokens accumulate in
`pending` and the next anchor spreads their measured span across the
characters they covered (`mouth.py:_flush_pending`). The highlight crawls
a respelled word character by character across its real duration instead
of lighting it whole. Confirmed by reading that code and pinned by
`scripts/test_extensions_vocab_outbound.py`, not assumed.

The cost, stated plainly: on a respelled word the highlight is
interpolated rather than measured per token. That is the price of the
screen showing the word the way it is written.

**Matching** is whole-word and case-insensitive, longest written form
first, one pass — a respelling that happens to contain another entry's
written form is not re-substituted. The replacement is `spoken` verbatim,
including its case; a respelling is a phonetic instruction, not prose.

**The revision** (`revision()`) is a short hash of everything here that can
change what comes out of the speaker. `Mouth._disk_path` folds it into the
TTS disk cache key, because that cache survives the session: without it,
editing `spoken` from `vor-ee` to `vore-eye` would keep playing the old
clip forever. It covers every enabled entry that actually substitutes, so
an edit anywhere in the vocabulary retires the cached audio. That is
broader than strictly necessary — a phrase containing none of the changed
words is re-synthesised for nothing — and deliberately so: the disk cache
holds a few dozen fixed phrases, vocabulary edits are rare, and one
wasted re-synth is cheaper than a stale pronunciation nobody can explain.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
from typing import NamedTuple

#: Where the vocabulary directory was and how it looked when the table was
#: built: the vault path, then (name, mtime_ns, size) per file. Recomputed
#: on every call — a scandir of a directory holding tens of small files,
#: next to a neural vocoder — so an `ext vocab edit` is audible on the next
#: sentence without anything having to invalidate anything.
_Signature = tuple[object, ...]


class _Table(NamedTuple):
    pattern: re.Pattern[str] | None
    #: lowercased written form -> the `spoken` respelling, verbatim
    mapping: dict[str, str]
    revision: str


_EMPTY = _Table(None, {}, hashlib.sha1(b"").hexdigest()[:8])

_LOCK = threading.Lock()
_CACHE: tuple[_Signature, _Table] | None = None


# ── reading the entries ─────────────────────────────────────────────────

def _dir_signature() -> _Signature | None:
    """The vault path plus (name, mtime_ns, size) per file, or None when
    the vocabulary directory cannot be read at all — no vault yet, no
    `VORI_HOME`, a permissions problem. A mouth must keep speaking through
    every one of those, so None means "no substitutions" rather than an
    exception.

    The path is in there so that pointing `VORI_HOME` at a second vault can
    never be mistaken for the first one holding still."""
    try:
        from ..storage import paths as storage_paths

        d = storage_paths.vault() / "extensions" / "vocabulary"
        out: list[tuple[str, int, int]] = []
        with os.scandir(d) as it:
            for e in it:
                if not e.name.endswith(".yaml") or not e.is_file():
                    continue
                st = e.stat()
                out.append((e.name, st.st_mtime_ns, st.st_size))
        return (str(d), tuple(sorted(out)))
    except Exception:
        return None


def _build() -> _Table:
    """Every enabled entry whose `spoken` would actually change the text,
    as one compiled alternation plus the revision hash of exactly that set.

    An entry whose `spoken` differs from `written` only in case is left
    out: it substitutes nothing a synthesiser can hear, so it must not
    move the revision either.
    """
    try:
        from . import vocab

        rows = vocab.list_vocab()
    except Exception:
        return _EMPTY

    mapping: dict[str, str] = {}
    payload: list[str] = []
    for row in rows:
        if not row.get("enabled", True):
            continue
        written = str(row.get("written") or "").strip()
        spoken = str(row.get("spoken") or "").strip()
        if not written or not spoken or written.lower() == spoken.lower():
            continue
        key = written.lower()
        if key in mapping:
            continue        # first in slug order wins, deterministically
        mapping[key] = spoken
        payload.append(f"{row.get('slug')}\x1f{written}\x1f{spoken}")

    revision = hashlib.sha1(
        "\x1e".join(sorted(payload)).encode()).hexdigest()[:8]
    if not mapping:
        return _Table(None, {}, revision)

    # Longest first, or "vori" would win inside "vori pro" and leave "pro"
    # spoken as written. `\w` lookarounds rather than `\b`, so an entry
    # that starts or ends with punctuation still anchors on a word edge.
    alts = "|".join(re.escape(w) for w in
                    sorted(mapping, key=lambda w: (-len(w), w)))
    pattern = re.compile(rf"(?<!\w)(?:{alts})(?!\w)", re.IGNORECASE)
    return _Table(pattern, mapping, revision)


def _table() -> _Table:
    global _CACHE
    sig = _dir_signature()
    if sig is None:
        return _EMPTY
    with _LOCK:
        cached = _CACHE
        if cached is not None and cached[0] == sig:
            return cached[1]
    table = _build()
    with _LOCK:
        _CACHE = (sig, table)
    return table


def reset() -> None:
    """Drop the memoised table. Nothing in the app needs this — the
    signature notices every edit on its own — but a test that swaps vaults
    inside one process can use it to be certain."""
    global _CACHE
    with _LOCK:
        _CACHE = None


# ── what the rest of the app calls ──────────────────────────────────────

def respell(text: str) -> str:
    """`text` with every enabled entry's `written` form replaced by its
    `spoken` respelling. **Only ever call this on a string headed straight
    for the synthesiser** — see this module's docstring for why.

    Returns `text` itself (the same object) when nothing matches, so a
    caller can cheaply tell whether anything happened.
    """
    if not text:
        return text
    table = _table()
    if table.pattern is None:
        return text
    return table.pattern.sub(
        lambda m: table.mapping[m.group(0).lower()], text)


def revision() -> str:
    """A short hash of the substitutions currently in force. Changes when
    an entry that substitutes is added, removed, enabled, disabled or has
    its `written`/`spoken` edited; stable across everything else, including
    edits to `hear`, `bias`, `priority` and `note`, which are the inbound
    side's business and change nothing about the audio."""
    return _table().revision


def substitutions() -> dict[str, str]:
    """The current map, lowercased written -> spoken. Read-only view for
    tests and for the Vocabulary screen; the caller gets a copy."""
    return dict(_table().mapping)
