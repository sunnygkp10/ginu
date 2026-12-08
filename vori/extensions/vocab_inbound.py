"""Vocabulary on the way IN (Extensions design §4.2, implementation task
48 `vocabinbound`).

Two jobs, one module, because they are the same entries read two ways:

**The bias.** Vocabulary entries are rendered into the `initial_prompt`
`vori/ears.py` hands Whisper — the base sentence from `CFG.WHISPER_PROMPT`
followed by the words, comma-separated, under a character budget. This is
the only lever that gets a word Whisper has never heard onto the candidate
list at all (`vori/config.py`, `WHISPER_PROMPT`). `prompt()` reads `CFG`
and the vault on every call, so an `ext vocab add` takes effect on the
next utterance with no restart.

**The correction map.** What the recogniser produces anyway. Each entry's
`hear` aliases are rewritten to its `written` form, whole-word and
case-insensitively, longest alias first. Two call sites, mirroring what
`asr_artifacts` already does: on the live partial in `Ears._publish_partial`
immediately after the hallucinated-tail strip, and on the final transcript
after `asr_artifacts.clean` — see `correct()` for why both are needed and
why one would not do.
**Scope.** A global entry (`products: []`) is always in force. A
product-owned entry is in force only while that product owns the active
project, which `vori/extensions/index.py` already tracks as
`active_product()` — one source, the same one `_survives_cap` reads, not a
second derivation of the same fact. Scope applies to the prompt *and* the
correction map: a word that is not in play should not be biased toward and
should not silently rewrite what the user said.

**The budget is visible, never silent** (the failure `ext.vocab_effective`
exists to prevent). `effective()` returns the rendered prompt, the budget,
what it used, what got in and what did not — and the reason for each
exclusion. `dropped` carrying a `reason` is what lets the Vocabulary screen
say *"11 of 14 words are in the transcriber prompt"* and offer to raise a
priority, rather than the word just not working.

**Every firing substitution is logged** (VO-10) into the existing turn log,
`CFG.TURN_LOG_PATH`, as `outcome: "vocab"` rows. A bias that sometimes
misfires is only acceptable if the misfires are on disk.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, NamedTuple

from .. import brand as _brand
from ..config import CFG

__all__ = [
    "HIGHEST_PRIORITY_LAST", "prompt", "effective", "correct", "reset",
]


# ── the measured constant ───────────────────────────────────────────────
#
# MEASURED, not assumed — `scripts/measure_whisper_prompt_position.py`, run
# against the production model (mlx-community/whisper-large-v3-turbo)
# and the production voice. Twenty carrier sentences containing the nonce
# word "Kwyntel" (chosen because Whisper spells that sound "Quintel" when
# nothing biases it, so the exact string appearing is proof the prompt
# reached the decoder), synthesised with Kokoro and transcribed under four
# prompt conditions. Transcripts containing "Kwyntel":
#
#     no prompt                                    0 / 20
#     short prompt, nonce in it (11 tokens)       14 / 20
#     over-long prompt, nonce FIRST (443 tokens)   0 / 20
#     over-long prompt, nonce LAST  (443 tokens)  14 / 20
#
# Head and tail carried identical padding and identical token counts; the
# only difference was which end the nonce sat on. Nonce-first scored exactly
# what NO PROMPT AT ALL scored, and nonce-last scored exactly what a short
# prompt scored. Whisper keeps the TAIL of an over-long prompt and discards
# the head outright — confirmed in the library too, which slices
# `prompt_tokens[-(n_ctx // 2 - 1):]` (`mlx_whisper/decoding.py`), a window
# of 223 tokens.
# So the design's instinct — "keep the important word first" — is backwards
# for truncation, and truncation is the effect that actually deletes a word.
# The highest-priority entry is rendered LAST, closest to the audio.
#
# Two honest caveats. This does not contradict `CFG.WHISPER_PROMPT`'s note
# that earlier prompt tokens are weighted more heavily *within* a prompt
# that fits — that is an attention effect on a prompt nothing truncated,
# and it is much weaker than losing the word entirely. And this is one
# model on one machine: `HIGHEST_PRIORITY_LAST` is a constant rather than a
# buried assumption precisely so that re-running the script on a different
# Whisper build is enough to flip it.
HIGHEST_PRIORITY_LAST = True

# Words that are never rendered into the prompt itself. Whisper echoes a
# prompt's own name back as the transcript of near-silent audio ("Ginu."), so
# the name is not offered as a tail word; its `hear` aliases still correct
# mis-hearings, because the correction map is built from every entry.
PROMPT_EXCLUDED = frozenset({"vori", _brand.NAME.lower()})


# ── the rendered table ──────────────────────────────────────────────────

class Entry(NamedTuple):
    slug: str
    written: str
    hear: tuple[str, ...]
    priority: int
    bias: float
    products: tuple[str, ...]


class Table(NamedTuple):
    #: the full `initial_prompt` string, base sentence included
    prompt: str
    budget_chars: int
    used_chars: int
    #: `written` forms that made it into the prompt, in priority order
    #: (most important first — this is the human ordering, not the
    #: rendered one, which `HIGHEST_PRIORITY_LAST` reverses)
    included: tuple[dict[str, Any], ...]
    dropped: tuple[dict[str, Any], ...]
    #: correction map: alias (lowercased) -> written form
    mapping: dict[str, str]
    pattern: re.Pattern[str] | None


_EMPTY = Table("", 0, 0, (), (), {}, None)

_LOCK = threading.Lock()
_CACHE: tuple[tuple[Any, ...], Table] | None = None
_LOG_LOCK = threading.Lock()


def _vocab_dir_signature() -> tuple[Any, ...] | None:
    """The vault path plus (name, mtime_ns, size) per entry file, or None
    when the directory cannot be read at all — no vault yet, no `VORI_HOME`,
    a permissions problem. Transcription must survive every one of those,
    so None means "no vocabulary" rather than an exception.

    The same shape `vocab_outbound._dir_signature` uses, and for the same
    reason: an `ext vocab edit` has to be audible on the next utterance
    without anything having to invalidate anything."""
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


def _active_product() -> str:
    try:
        from . import index as ext_index

        return ext_index.active_product()
    except Exception:
        return ""


def _in_scope(entry: Entry, product: str) -> bool:
    """Global entries always; a product's entries only while that product
    owns the active project."""
    if not entry.products:
        return True
    return bool(product) and product in entry.products


def _entries() -> list[Entry]:
    """Every enabled entry with a `written` form, in the order they should
    be offered to the budget: most important first.

    `priority` ascends — 1 beats the default 5, the ordinary convention and
    the one the screen's "raise its priority to include it" assumes. `bias`
    descends within a priority, then slug, so the ordering is total and the
    prompt is byte-identical across runs on an unchanged vault."""
    try:
        from . import vocab

        rows = vocab.list_vocab()
    except Exception:
        return []

    out: list[Entry] = []
    for row in rows:
        if not row.get("enabled", True):
            continue
        written = str(row.get("written") or "").strip()
        if not written:
            continue
        hear = tuple(
            h.strip() for h in (row.get("hear") or [])
            if isinstance(h, str) and h.strip())
        try:
            priority = int(row.get("priority", 5))
        except (TypeError, ValueError):
            priority = 5
        try:
            bias = float(row.get("bias", 1.0))
        except (TypeError, ValueError):
            bias = 1.0
        out.append(Entry(
            slug=str(row.get("slug") or ""), written=written, hear=hear,
            priority=priority, bias=bias,
            products=tuple(str(p) for p in (row.get("products") or []))))

    out.sort(key=lambda e: (e.priority, -e.bias, e.slug))
    return out


def _build(base: str, budget: int, product: str) -> Table:
    """Render the prompt and compile the correction map for one (base
    sentence, budget, active product) triple."""
    entries = [e for e in _entries() if _in_scope(e, product)]

    # The correction map covers every in-scope entry, budget or no budget.
    # A word squeezed out of the prompt is still a word the user says, and the
    # recogniser's usual mangling of it is still worth undoing — the two
    # halves of this module answer different questions.
    mapping: dict[str, str] = {}
    for entry in entries:
        for alias in entry.hear:
            key = alias.lower()
            if key == entry.written.lower():
                continue        # would substitute the word for itself
            mapping.setdefault(key, entry.written)   # earlier entry wins

    pattern = None
    if mapping:
        # Longest first, or a short alias wins inside a longer one and
        # leaves its tail behind. `\w` lookarounds rather than `\b`, so an
        # alias that starts or ends with punctuation still anchors on a
        # word edge — the same construction `vocab_outbound` uses.
        alts = "|".join(re.escape(a) for a in
                        sorted(mapping, key=lambda a: (-len(a), a)))
        pattern = re.compile(rf"(?<!\w)(?:{alts})(?!\w)", re.IGNORECASE)

    # The prompt is base sentence + words, and the base sentence is never
    # dropped: it is the framing that makes the word list read as speech
    # rather than as a word salad, and a word salad is itself a
    # hallucination risk. Words are fitted greedily in priority order —
    # first fit, not first failure, so one long word being too big does not
    # also evict the short ones behind it. Every dropped word can still be
    # brought in by raising its priority, which is what the screen offers.
    used = len(base)
    included: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        key = entry.written.lower()
        if key in PROMPT_EXCLUDED:
            dropped.append(_dropped(entry, "echo-prone"))
            continue
        if key in seen:
            dropped.append(_dropped(entry, "duplicate"))
            continue
        cost = len(entry.written) + 2       # ", "
        if used + cost > budget:
            dropped.append(_dropped(entry, "budget"))
            continue
        seen.add(key)
        used += cost
        included.append({"slug": entry.slug, "written": entry.written,
                         "priority": entry.priority, "bias": entry.bias})

    words = [e["written"] for e in included]
    if HIGHEST_PRIORITY_LAST:
        # See the measurement above: Whisper keeps the tail. Most important
        # last, closest to the audio and furthest from the cut.
        words.reverse()
    text = base
    if words:
        text = f"{base} {', '.join(words)}." if base else ", ".join(words) + "."

    return Table(prompt=text, budget_chars=budget, used_chars=len(text),
                 included=tuple(included), dropped=tuple(dropped),
                 mapping=mapping, pattern=pattern)


def _dropped(entry: Entry, reason: str) -> dict[str, Any]:
    return {"slug": entry.slug, "written": entry.written,
            "priority": entry.priority, "bias": entry.bias, "reason": reason}


def _table() -> Table:
    """The memoised table for the vault, budget, base sentence and active
    product as they are *right now*. Every one of those four is part of the
    cache key, so changing any of them — including `CFG.WHISPER_PROMPT` in a
    running session — is picked up on the next utterance."""
    global _CACHE
    sig = _vocab_dir_signature()
    base = (CFG.WHISPER_PROMPT or "").strip()
    budget = max(0, int(CFG.VOCAB_PROMPT_CHARS))
    product = _active_product()
    if sig is None:
        # No vault to read: the base sentence alone, which is exactly what
        # `ears.py` did before this module existed.
        return Table(base, budget, len(base), (), (), {}, None)
    key = (sig, base, budget, product)
    with _LOCK:
        cached = _CACHE
        if cached is not None and cached[0] == key:
            return cached[1]
    table = _build(base, budget, product)
    with _LOCK:
        _CACHE = (key, table)
    return table


def reset() -> None:
    """Drop the memoised table. Nothing in the app needs this — the
    signature notices every edit on its own — but a test that swaps vaults
    inside one process can use it to be certain."""
    global _CACHE
    with _LOCK:
        _CACHE = None


# ── what the rest of the app calls ──────────────────────────────────────

def prompt() -> str:
    """The `initial_prompt` for the next Whisper call. `''` (never `None`)
    when there is nothing to say — the caller decides what an empty prompt
    means, the same way it already does for `CFG.WHISPER_PROMPT`."""
    return _table().prompt


def effective() -> dict[str, Any]:
    """`ext.vocab_effective`'s body, and the Vocabulary screen's budget
    strip. A silent budget is the failure this exists to prevent, so
    `dropped` carries the reason for every exclusion, not just the count."""
    t = _table()
    return {"prompt": t.prompt, "budget_chars": t.budget_chars,
            "used_chars": t.used_chars, "included": [dict(e) for e in t.included],
            "dropped": [dict(e) for e in t.dropped]}


def correct(text: str, *, site: str) -> str:
    """`text` with every in-scope `hear` alias rewritten to its `written`
    form. Returns `text` itself (the same object) when nothing fires, so a
    caller can cheaply tell whether anything happened.
    **Called at two sites, and both are needed.** The live partial
    (`site="partial"`) is what the screen shows while the user is still talking
    and what `_end_of_turn_frames` reads, so a word left mangled there is
    visibly wrong at the moment they are looking at it. The final transcript
    (`site="final"`) is a *different string* — reassembled from the whole
    utterance, not the running tail — so correcting the partial does
    nothing for it. Exactly the reason `asr_artifacts` strips the
    hallucinated tail in both places rather than picking one.

    Order matters at both: this runs *after* the hallucination defence, on
    the string that survived it. Correcting first would let a substitution
    change the shape of a caption-corpus artifact and stop the strip
    recognising it.
    """
    if not text:
        return text
    t = _table()
    if t.pattern is None:
        return text

    fired: list[tuple[str, str]] = []

    def _sub(m: re.Match[str]) -> str:
        heard = m.group(0)
        written = t.mapping[heard.lower()]
        fired.append((heard, written))
        return written

    out = t.pattern.sub(_sub, text)
    if not fired:
        _forget(site)
        return text
    _log(site, text, out, fired)
    return out


# ── VO-10: every firing substitution on disk ────────────────────────────

#: Per-site memo of the last set of substitutions logged, for `PARTIAL_SITE`
#: only. See `_log`.
_LAST_FIRED: dict[str, tuple[tuple[str, str], ...]] = {}

#: The live-transcript call site. Named, because it is the one site whose
#: logging has to be deduplicated.
PARTIAL_SITE = "partial"


def _forget(site: str) -> None:
    """A call that substituted nothing ends the run — the next identical set
    of substitutions is a new event and logs again. This is what makes the
    dedup in `_log` per-utterance rather than per-session: a partial that
    fires nothing is what a fresh utterance looks like."""
    with _LOG_LOCK:
        _LAST_FIRED.pop(site, None)


def _log(site: str, before: str, after: str,
         fired: list[tuple[str, str]]) -> None:
    """One row per *call* that substituted anything, into the existing turn
    log — the same file and the same `{ts, outcome, …}` shape
    `TurnModel.log` writes (`vori/turn_model.py`), so the one instrument the user
    already reads gains a row kind rather than the system gaining a second
    log to remember.

    A row per call rather than per substitution: the whole point is being
    able to see what an entry did to a sentence, and that needs the sentence
    whole. `fired` is a list, so a call that rewrote three words says so.

    **The partial is deduplicated and the final never is.** A live partial is
    republished on every transcribed chunk and every tail agreement, so one
    utterance containing one corrected word would otherwise write ten rows
    saying the same thing — which does not make the bad entry easier to
    find, it buries it. So a `partial` row is written only when the set of
    substitutions changes from the last partial. Nothing is lost: the final
    transcript is the authoritative record and always writes its row, so
    saying the same sentence twice is still two rows.

    `INCOGNITO` suppresses it, and a log that cannot be written is not a
    fault — both inherited from `TurnModel.log`, both deliberate."""
    if not CFG.TURN_LOG or CFG.INCOGNITO:
        return
    if site == PARTIAL_SITE:
        key = tuple(fired)
        with _LOG_LOCK:
            if _LAST_FIRED.get(site) == key:
                return
            _LAST_FIRED[site] = key
    row = {"ts": round(time.time(), 3), "outcome": "vocab", "site": site,
           "fired": [{"heard": h, "written": w} for h, w in fired],
           "before": before, "after": after}
    try:
        path = os.path.expanduser(CFG.TURN_LOG_PATH)
        with _LOG_LOCK:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass


# ── registration: the budget-visibility query ───────────────────────────

def register(reg) -> None:
    """`ext.vocab_effective {}`. Called from `verbs.register()` like every
    other area's query, never at import."""
    from pydantic import BaseModel

    class NoParams(BaseModel):
        pass

    @reg.query("ext.vocab_effective", params=NoParams)
    def ext_vocab_effective(_p: NoParams):
        return effective()
