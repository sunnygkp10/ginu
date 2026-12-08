"""Is this utterance for us at all — and is it chat or work?
The speaker gate (owner.py) answers
"whose voice is this"; this module answers the question underneath it, which
the attention model never asked: the owner talking
NEAR vori is not the owner talking TO vori. A small local LM — Qwen3-0.6B,
4-bit, MLX — reads the last few turns and the new utterance and returns two
verdicts as constrained JSON: addressed (yes/no) and kind (chat/work). It
classifies; it never answers — a 0.6B model holds pleasantries but will
confidently invent anything with substance, and this model's words never
reach a speaker. Only the addressed verdict acts. The kind verdict is
recorded (log_verdict) as measurement and routes nothing: the light path
it once selected was removed (spec §6b) after it misrouted
most real voice turns away from the main session.

Failure policy, stated once and honoured everywhere: every failure to
measure is an abstention, and an abstention ACCEPTS as work. A model that
won't load, a download that hasn't happened, a reply that isn't JSON, a
timeout — none of them may eat a turn. A wrong "not addressed" is the same
failure class as every deafness bug this project has buried, which is also
why the session only consults this at all behind CFG.ADDRESSING and logs
every rejection with its words to drop-log.jsonl.

CFG.ADDRESSING used to mean "the role is enabled"; since T1.5 (design
§2.5, §2.8) it means "use the verdict when a backend was selected".
Whether one was is `vori.inference.select.choose(roles.ADDRESSING)`'s
answer, not this module's: `VORI_BACKENDS=addressing=none` and no
candidate for this target both land in the same place, a reported `Absent`
rather than a crash. `Classifier` treats every one of them exactly like
the load failures above: the same abstention, taken before a model is ever
imported, never a silent "nothing said otherwise, so it must be
addressed".

Since T1.3 the model itself is a backend —
`vori/inference/backends/addressing_mlx_lm.py` — and it turns two strings
into a third. It does not know what a verdict is. `_INSTRUCTION`,
`_parse`, `RollingWindow`, `log_verdict` and the abstain-accepts policy
sit above that seam and do not know the backend exists either; the
classification policy is one implementation on every platform and only the
generation is swapped.

The rolling window (§8) lives here too, because it exists FOR the
classifier and nothing else: "so then it caches the tokens" is only
judgeable in context. It is memory-only, pruned by count and age, holds
utterances vori deliberately did not respond to, and is never sent to the
CLI and never persisted — ten minutes of a bystander's chat held without
consent would be a different product than the one being built.
Incognito needs no special case: nothing here writes.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

from . import brand, clock
from .config import CFG
from .inference import roles, select


@dataclass
class Verdict:
    addressed: bool
    kind: str            # "chat" | "work"
    raw: str = ""        # what the model actually said, for the eval tool
    # The instruction never asks the model for one, so this is always None
    # today — the field exists so `log_verdict` has somewhere to put a
    # number if a future prompt or a different model ever supplies one,
    # rather than the log's shape changing when that happens.
    confidence: float | None = None


CHAT, WORK = "chat", "work"

#: The generation ceiling for one verdict. The reply is a fixed twelve-token
#: JSON object; 48 is headroom for a model that wraps it in a sentence
#: (`_parse` finds the object either way) and it is the number
#: `roles.BUDGETS["addressing"]`'s 250 ms was measured at. It lives above
#: the seam because §2.5 gives it to the backend per call rather than
#: letting each backend pick its own and quietly change what the budget
#: means.
_MAX_TOKENS = 48

# The instruction is small and rigid on purpose: one job, one output shape,
# temperature zero. The window arrives as plain labelled lines — the model
# needs to see who said what, not a transcript format to reverse-engineer.
# The examples earn their tokens: measured on the probe set in
# scripts/eval_addressing.py, the bare instruction let both room-talk cases
# through (5/7) and mislabelled an imperative as chat; each example below
# pins one of those observed failures, not a hypothetical.
_INSTRUCTION = (
    "You watch the microphone transcript of a voice assistant called "
    "{name}. {name} belongs to one user, who is sometimes talking to it and "
    "sometimes talking to other people in the room or to themselves.\n"
    "Given the recent transcript and the NEW utterance, answer two "
    "questions about the NEW utterance only:\n"
    "1. addressed: is it directed at {name}? Commands and questions aimed "
    "at the assistant are addressed. NOT addressed: the user explaining or "
    "recounting something to another person (watch the transcript — if a "
    "line labelled room: is mid-conversation with the user, the user's "
    "reply belongs to that person, not to {name}), or talking about "
    "{name} in the third person. When the transcript shows NO room: "
    "lines, nobody else is there — answer addressed: true unless the "
    "utterance clearly could not be meant for an assistant.\n"
    "2. kind: \"work\" if it asks {name} to do, run, check, look at, fix, "
    "or explain anything about code, files, tests, tasks, or the system — "
    "any imperative about the machine is work; \"chat\" only for pure "
    "conversation — greetings, small talk, opinions, word meanings, "
    "questions with no task behind them.\n"
    "Examples:\n"
    '- "can you check the auth router" -> {{"addressed": true, '
    '"kind": "work"}}\n'
    '- "what does eagerness mean" (no room: lines) -> '
    '{{"addressed": true, "kind": "chat"}}\n'
    '- after room: "how does that work" — "so then it caches the tokens" '
    '-> {{"addressed": false, "kind": "chat"}}\n'
    '- after room: "did you book the court" — "yeah I put us down for eight" '
    '-> {{"addressed": false, "kind": "chat"}}\n'
    "Reply with ONLY this JSON, nothing else: "
    '{{"addressed": true|false, "kind": "work"|"chat"}}'
)


def _parse(reply: str) -> Verdict | None:
    """The model's reply to a Verdict, or None for anything malformed.

    Qwen with thinking disabled still occasionally wraps the JSON in prose
    or a code fence, so this finds the first {...} rather than demanding a
    bare object. Unknown kinds collapse to work — the safe direction.
    """
    m = re.search(r"\{[^{}]*\}", reply or "", re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group())
    except json.JSONDecodeError:
        return None
    addressed = data.get("addressed")
    if not isinstance(addressed, bool):
        return None
    kind = data.get("kind")
    if kind not in (CHAT, WORK):
        kind = WORK
    return Verdict(addressed=addressed, kind=kind, raw=reply.strip())


class RollingWindow:
    """The last few utterances, held solely as classifier context (§8).

    Everything about this class is the privacy decision made mechanical:
    entries fall off by count and by age, nothing is written anywhere, and
    the one consumer renders lines for a prompt that goes to a local model
    and nowhere else.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: list[tuple[float, str, str]] = []   # (ts, who, text)

    def add(self, who: str, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        with self._lock:
            self._entries.append((clock.now(), who, text[:300]))
            self._prune()

    def lines(self) -> list[str]:
        with self._lock:
            self._prune()
            return [f"{who}: {text}" for _, who, text in self._entries]

    def _prune(self) -> None:
        cutoff = clock.now() - CFG.ROLLING_WINDOW_SECONDS
        self._entries = [e for e in self._entries if e[0] >= cutoff]
        del self._entries[:-CFG.ROLLING_WINDOW_TURNS]


class Classifier:
    """The Qwen call, loaded lazily and kept resident (spec §9's decision).

    `judge` is synchronous and runs on the utterance worker — tens of
    milliseconds warm, which is noise against the transcription that just
    happened on the same thread. The first call pays the model load (and,
    once ever, the weights download); `warm()` exists so a session that has
    ADDRESSING on pays that at startup alongside the other model loads
    instead of on the first real utterance.

    `model` is `scripts/eval_addressing.py`'s `--model` flag and still has
    no effect: which weights to load is the backend's, read from
    `CFG.CLASSIFIER_MODEL`, because `roles.Implementation.build()` takes no
    arguments by contract. Kept so that script's call site does not need to
    know which side of the seam it is talking to.
    """

    def __init__(self, model: str | None = None) -> None:
        self._model_name = model or CFG.CLASSIFIER_MODEL
        self._backend = None
        self._failed = False
        #: has this backend ever produced a reply — see `judge`, which uses
        #: it to tell a bad call from a model that never loaded
        self._replied = False
        self._selection: select.Selection | None = None
        self._lock = threading.Lock()

    def _load(self):
        if self._backend is not None or self._failed:
            return self._backend
        with self._lock:
            if self._backend is not None or self._failed:
                return self._backend
            # T1.5: ask the seam first. `Absent` here covers
            # VORI_BACKENDS=addressing=none, no candidate row for this
            # target and a runtime that is not installed — and all of them
            # abstain the same way, before mlx_lm is ever imported. A
            # refused override (`SelectionRefused`, a real mistake in a
            # name someone typed) is deliberately not caught here: it is
            # loud in `warm()`'s thread and, on the turn path, falls into
            # the same exception-is-an-abstention handling
            # `_judge_addressed` already gives every other surprise from
            # this class.
            self._selection = select.choose(roles.ADDRESSING)
            if self._selection.absent:
                self._failed = True
                return None
            self._backend = self._selection.backend
        return self._backend

    def warm(self) -> None:
        if not CFG.ADDRESSING:
            return
        self.judge([], "warm-up", name=brand.WAKE_WORD)

    def judge(self, window_lines: list[str], text: str,
              name: str | None = None) -> Verdict | None:
        """One classification. None means abstain — the caller accepts."""
        backend = self._load()
        if backend is None:
            return None
        name = name or CFG.WAKE_WORD
        context = "\n".join(window_lines) if window_lines else "(none)"
        try:
            reply = backend.reply(
                _INSTRUCTION.format(name=name),
                f"Recent transcript:\n{context}\n\nNEW utterance: {text}",
                _MAX_TOKENS,
            )
        except Exception:
            # One place decides what a failed verdict means, and it has to
            # decide two different things. A backend that has answered
            # before and now failed is a bad call — abstain, and ask again
            # next utterance. A backend that has never answered at all
            # never loaded its model: no weights, no network, a broken
            # install. That one abstains for the session, because retrying
            # a failing model load on every single turn is a cost the
            # session cannot carry and is exactly what `_load` used to
            # prevent while the load lived in this file.
            if not self._replied:
                self._failed = True
            return None
        self._replied = True
        return _parse(reply)


# -- the measurement traded for ADDRESSING defaulting on ---------------------
#
# One JSONL row per verdict, on the same append-only, never-fatal shape as
# drops.py and turn_model.py's TURN_LOG. Not gated behind CFG.ADDRESSING —
# gated behind CFG.ADDRESSING_LOG instead — because the two questions are
# different: "should this verdict change what the session does" and "should
# this verdict be written down" have no reason to share a switch.

_log_lock = threading.Lock()


# A test script that drives a session produces real verdicts, and they are
# real events — but they are not the user's session, and mixing them into the file
# the next investigation reads is how a log stops being trusted. Same
# convention as drops.py's `_default_path`: anything launched out of
# `scripts/` writes beside the real log instead of into it, unless it names
# its own path.
def _default_path() -> str:
    path = os.path.expanduser(CFG.ADDRESSING_LOG_PATH)
    if os.environ.get("VORI_ADDRESSING_LOG_PATH"):
        return path             # named on purpose; nobody gets to second-guess
    try:
        argv0 = os.path.abspath(sys.argv[0] or "")
    except Exception:
        return path
    if os.path.basename(os.path.dirname(argv0)) != "scripts":
        return path
    root, ext = os.path.splitext(path)
    return f"{root}.scripts{ext}"


def log_verdict(
    *,
    text: str,
    addressed: bool | None,
    kind: str | None,
    confidence: float | None,
    raw: str | None,
    latency_ms: float,
    action: str,
    capture_id: str | None = None,
) -> None:
    """One classification, or one abstention, with what it cost and what
    happened as a result. `addressed`/`kind`/`confidence`/`raw` are None for
    an abstention (the model never replied) — the row still writes, because
    "the classifier didn't answer" is itself part of the measurement.

    `text` is never truncated: a verdict with no words behind it is useless
    for the one thing this file exists to do, which is reading the misses
    back (§11.6 asked for accuracy numbers; nobody could reconstruct what
    was actually said without them).

    `capture_id` is additive, present only when corpus_retain.py captured
    this utterance's audio (CORPUS_RETAIN) — the same id lands in that
    module's own jsonl row, so the two are joinable (decision 0035).
    """
    if not CFG.ADDRESSING_LOG or CFG.INCOGNITO:
        return
    row = {
        "ts": round(time.time(), 3),
        "text": text,
        "addressed": addressed,
        "kind": kind,
        "confidence": confidence,
        "raw": raw,
        "latency_ms": round(latency_ms, 2),
        "action": action,
    }
    if capture_id:
        row["capture_id"] = capture_id
    try:
        path = _default_path()
        with _log_lock:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass                    # a log that can't be written is not a fault
