"""A VS Code reply, said aloud as one sentence (design §4.2, T34).

The full answer, its code and its paths stay on screen in the tab. What the
one voice says is a single spoken-register sentence about it, written by the
summary role and then scrubbed here, so a model that slips a backtick or a
path in still cannot make the voice read one out.
"""
from __future__ import annotations

import re

from .config import CFG

#: said when the reply has nothing speakable left once code is removed
FALLBACK = "That's done. The details are in VS Code."

_PROMPT = """Someone asked their coding assistant something aloud. Below is its written reply. Say what happened in ONE short spoken sentence, as you would tell a colleague across the desk.

Rules: plain words only. No code, no file names, no paths, no symbols, no lists, no markdown. Say what was done or found, not how. If it needs a decision from them, say so. Output the sentence and nothing else.

Reply:
{reply}"""

_FENCE = re.compile(r"```.*?(?:```|$)", re.S)
_TICKS = re.compile(r"`[^`]*`")
_URL = re.compile(r"\b\w+://\S+")
# a path: has a slash between name characters, or a name with a code extension
_PATH = re.compile(
    r"(?:~|\.{1,2})?(?:/[\w.\-@+]+){1,}/?(?::\d+)*"
    r"|\b[\w\-]+(?:/[\w.\-]+)+(?::\d+)*"
    r"|\b[\w\-]+\.(?:py|ts|tsx|js|jsx|json|md|rs|go|java|c|cc|cpp|h|hpp|css|html|"
    r"yml|yaml|toml|sh|swift|kt|rb|txt|lock)\b(?::\d+)*")
_MARKUP = re.compile(r"[`*_#>|\[\]{}<]")
_SENTENCE = re.compile(r"(.+?[.!?])(?:\s|$)", re.S)


def scrub(text: str) -> str:
    """The speakable part of `text`: no fences, backticks, URLs or paths."""
    t = _FENCE.sub(" ", text or "")
    t = _TICKS.sub(" ", t)
    t = _URL.sub(" ", t)
    t = _PATH.sub(" ", t)
    t = _MARKUP.sub(" ", t)
    return " ".join(t.split())


def one_sentence(text: str) -> str:
    """`text` scrubbed and cut to its first sentence; "" when nothing is left."""
    t = scrub(text)
    if not re.search(r"[A-Za-z]{2}", t):
        return ""
    m = _SENTENCE.match(t)
    s = (m.group(1) if m else t).strip()
    if len(s) > 220:
        s = s[:220].rsplit(" ", 1)[0].rstrip(",;:") + "."
    if s[-1] not in ".!?":
        s += "."
    return s


def summarise(reply: str) -> str:
    """The sentence to speak for `reply`. Never raises; a model that fails or
    answers only in code still gets the plain fallback, so a finished turn is
    never silent."""
    from . import models, oneshot
    try:
        out = oneshot.run(_PROMPT.format(reply=(reply or "")[:6000]),
                          role=models.SUMMARY, timeout=CFG.IDE_SPEAK_TIMEOUT_S)
    except Exception:
        out = ""
    return one_sentence(out) or FALLBACK
