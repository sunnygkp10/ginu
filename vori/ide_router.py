"""Where a spoken utterance goes: the main brain or a VS Code tab (design §4.2, T33).

One mic and one voice, owned by the main brain. Every utterance is routed
here before `_send_turn`, outside the main CLI, so a forwarded one never costs
the main context. The rules, in order:

1. **Explicit address wins.** "Tell VS Code…", "in VS Code…", "VS Code, …",
   "code: …" go to the tab in front. "Tell the parser chat…" goes to the tab
   with that title; a title more than one tab answers to refuses aloud rather
   than picking. "vori, …" (the session's own wake match) goes to the main
   brain. Titles match by sound, on the wake word's skeleton.
2. **VS Code not focused at speech onset:** the main brain.
3. **VS Code focused at onset:** the scope call decides. Code-scoped goes to
   the tab in front; anything else — and any doubt, and a call that fails —
   goes to the main brain, which can still forward.

Around those: a bare "stop" or "wait" while VS Code is focused interrupts the
tab in front when the main brain was not speaking; a tab mid-turn gets the
utterance queued as its next message, never interrupting; "no, that was for
vori" (or "for VS Code") moves the last utterance across within
`IDE_MISROUTE_HOLD_S`. Busyness never re-routes: focus picks the tab.

`route()` decides and does nothing. The session acts on the answer; that
split is what lets every §4.2 edge case be a row in a table test.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import brand, tasks, wake
from .config import CFG

MAIN = "main"
TAB = "tab"
REFUSE = "refuse"
INTERRUPT = "interrupt"

CODE = "code"
VORI = "vori"

NOT_OPEN = "VS Code isn't open."
WHICH_CHAT = "Which VS Code chat? Say its name."
AMBIGUOUS = "Two chats are called that. Say which one."


@dataclass(frozen=True)
class Tab:
    """A tab as the router sees it: an id, what it's called, whether it's
    mid-turn, and whether a VS Code window has it open."""
    id: str
    title: str
    status: str
    connected: bool


@dataclass
class Route:
    target: str                 # MAIN, TAB, REFUSE or INTERRUPT
    text: str                   # what is delivered, the address stripped
    why: str                    # the rule that decided, for the log
    tab: str | None = None
    say: str = ""               # spoken by the one voice, if anything
    queued: bool = False        # the tab is mid-turn: this waits behind it
    withdraw: tuple = ()        # misroute: ("tab", id) or ("main",)


# -- explicit address ---------------------------------------------------------

_TOKEN = re.compile(r"[a-z0-9']+")
_LEAD = wake._PRE_NAME | {"and", "now", "please", "right", "also"}
# "VS Code" as a recogniser writes it: "VS Code", "vs. code", "V.S. Code",
# "VSCode", "visual studio code", and /v/ heard as /b/ ("BS code").
_VSCODE = r"(?:v\s?s|b\s?s|vee\s?ess|visual\s+studio)\s?code|vscode"
_ARTICLE = {"the", "my", "our", "that", "this"}

_TELL_VSCODE = re.compile(rf"^(?:tell|ask)\s+(?:{_VSCODE})\b[\s,:]*(?:to\s+|that\s+)?(.*)$")
_IN_VSCODE = re.compile(rf"^(?:in|over\s+in|for)\s+(?:{_VSCODE})\b[\s,:]*(.*)$")
_VOC_VSCODE = re.compile(rf"^(?:{_VSCODE})\b[\s,:]+(.*)$")
_CODE_COLON = re.compile(r"^code\s*[:,]\s*(.+)$")
_TELL_CHAT = re.compile(r"^(?:tell|ask)\s+([a-z0-9' ]{1,60}?)\s+chat\b[\s,:]*(?:to\s+|that\s+)?(.*)$")
_IN_CHAT = re.compile(r"^in\s+([a-z0-9' ]{1,60}?)\s+chat\b[\s,:]*(.*)$")
_VOC_CHAT = re.compile(r"^([a-z0-9' ]{1,60}?)\s+chat\s*[,:]\s*(.+)$")


def _flat(text: str) -> str:
    """Lowercase, dots out of initialisms ("V.S." -> "vs"), the leading
    greeting or filler dropped, one space between words."""
    words = (text or "").lower().replace(".", "").split()
    while len(words) > 1 and words[0].strip(",:;!?") in _LEAD:
        words.pop(0)
    return " ".join(words)


def _sound(words: list[str]) -> list[str]:
    return [wake._code(w) for w in words if wake._code(w)]


def _name_words(name: str) -> list[str]:
    words = _TOKEN.findall(name.lower())
    while words and words[0] in _ARTICLE:
        words.pop(0)
    return words


def match_title(name: str, tabs: list[Tab]) -> tuple[list[Tab], bool]:
    """The tabs a spoken name answers to, and whether the match was exact.

    Exact first: the name's sound equals the whole title's. Then partial: the
    name is a run of the title's words ("the parser chat" for "parser fix").
    Only one tier answers; if it answers with more than one tab the caller
    refuses, never picks."""
    spoken = _sound(_name_words(name))
    if not spoken:
        return [], False
    exact, partial = [], []
    for t in tabs:
        title = _sound(_TOKEN.findall((t.title or "").lower()))
        if not title:
            continue
        if title == spoken:
            exact.append(t)
        elif any(title[i:i + len(spoken)] == spoken
                 for i in range(len(title) - len(spoken) + 1)):
            partial.append(t)
    return (exact, True) if exact else (partial, False)


@dataclass
class Address:
    kind: str                   # "vscode" or "title"
    rest: str
    name: str = ""
    strong: bool = True         # "tell"/"in": refuse when nothing matches


def parse_address(text: str) -> Address | None:
    """The explicit address at the front of an utterance, if it has one."""
    s = _flat(text)
    for pat in (_TELL_VSCODE, _IN_VSCODE, _VOC_VSCODE, _CODE_COLON):
        m = pat.match(s)
        if m:
            return Address("vscode", _restore(text, m.group(1)))
    for pat, strong in ((_TELL_CHAT, True), (_IN_CHAT, True), (_VOC_CHAT, False)):
        m = pat.match(s)
        if m and _name_words(m.group(1)):
            return Address("title", _restore(text, m.group(2)),
                           name=m.group(1), strong=strong)
    return None


def _restore(original: str, rest_lower: str) -> str:
    """The remainder in the speaker's own casing and punctuation: the same
    number of words off the end of the original, since the address is only
    ever at the front. Lowered if the two don't line up."""
    rest_lower = rest_lower.strip()
    n = len(rest_lower.split())
    if not n:
        return ""
    tail = " ".join((original or "").split()[-n:])
    return tail if tail.lower().replace(".", "") == rest_lower else rest_lower


# -- stop and misroute --------------------------------------------------------

_STOP = wake._STOP_REQUESTS | {"wait", "wait wait", "hang on", "stop stop"}
_MISROUTE = re.compile(
    r"^(?:no|nope|oops|sorry)?\s*(?:that\s+was|that's|thats|that\s+is|it\s+was|it's)?"
    r"\s*(?:meant\s+)?for\s+(.+?)\s*$")


def is_stop(text: str) -> bool:
    return " ".join(_TOKEN.findall((text or "").lower())) in _STOP


def misroute_side(text: str) -> str | None:
    """"No, that was for vori" -> VORI; "that was for VS Code" -> CODE.
    Whole-utterance only: "that was for vori to decide" is a sentence."""
    s = " ".join(_TOKEN.findall((text or "").lower().replace(".", "")))
    m = _MISROUTE.match(s)
    if not m or not (s.startswith(("no", "nope", "oops", "sorry", "that", "it"))):
        return None
    who = m.group(1).strip()
    if re.fullmatch(_VSCODE, who) or who in {"code", "the code chat"}:
        return CODE
    words = who.split()
    if len(words) == 1 and wake._is_name(words[0], (CFG.WAKE_WORD or brand.WAKE_WORD).lower()):
        return VORI
    return None


# -- the scope call -----------------------------------------------------------

_SCOPE_PROMPT = """Someone has VS Code focused and said this aloud. Decide who it is for.

CODE: the code on screen and the work in this folder: this file, this function, the test, the selection, an error on screen, an edit, a refactor, running or fixing something here.
GINU: anything else: tasks, lanes, the board, memory, plans, the day, messages, people, the assistant itself.

Answer with one word: CODE, GINU or UNSURE.

Said: {text}"""


def classify(text: str) -> str | None:
    """CODE, VORI, or None for unsure. One summary-role call with no context;
    a failed or slow call is unsure, and unsure goes to the main brain."""
    from . import models, oneshot
    out = oneshot.run(_SCOPE_PROMPT.format(text=text), role=models.SUMMARY,
                      timeout=CFG.IDE_ROUTE_CLASSIFY_S)
    return parse_scope(out)


def parse_scope(reply: str) -> str | None:
    words = _TOKEN.findall((reply or "").lower())
    if not words:
        return None
    return {"code": CODE, "ginu": VORI, "vori": VORI}.get(words[0])


# -- the router ---------------------------------------------------------------

@dataclass
class _Last:
    text: str
    target: str
    tab: str | None
    focus_tab: str | None
    hint_tab: str | None
    at: float


def front_tab(tabs: list[Tab], *hints: str | None) -> Tab | None:
    """The tab in front: the first hint that names an open tab with a window,
    else the only tab with a window. None when that can't be told."""
    by_id = {t.id: t for t in tabs}
    for h in hints:
        t = by_id.get(h) if h else None
        if t is not None and t.connected:
            return t
    live = [t for t in tabs if t.connected]
    return live[0] if len(live) == 1 else None


def _to_tab(t: Tab, text: str, why: str) -> Route:
    return Route(TAB, text, why, tab=t.id, queued=t.status == tasks.RUNNING)


class Router:
    def __init__(self, classify_fn: Callable[[str], str | None] | None = None,
                 now: Callable[[], float] = time.monotonic) -> None:
        self._classify = classify_fn if classify_fn is not None else classify
        self._now = now
        self._last: _Last | None = None
        self._lock = threading.Lock()

    def route(self, text: str, *, tabs: list[Tab], focus_tab: str | None,
              hint_tab: str | None = None, woke: bool = False,
              main_speaking: bool = False) -> Route:
        """Where `text` goes. `focus_tab` is the tab in front if VS Code had
        focus at speech onset, else None; `hint_tab` is the tab in front at
        onset whether or not the window had focus (the last one reported).
        `woke` says the session already stripped "vori," off the front.
        `main_speaking` is whether the one voice was talking at onset."""
        r = self._decide(text, tabs, focus_tab, hint_tab, woke, main_speaking)
        log("route", text=text, target=r.target, tab=r.tab, why=r.why,
            queued=r.queued, focus_tab=focus_tab)
        return r

    def _decide(self, text, tabs, focus_tab, hint_tab, woke, main_speaking):
        tabs = [t for t in tabs if t.status not in tasks.CLOSED_STATES]
        if woke or wake.match(text) is not None:
            rest = wake.match(text) if not woke else None
            return Route(MAIN, rest or text, "explicit-vori")

        side = misroute_side(text)
        if side is not None:
            moved = self._misroute(side, tabs)
            if moved is not None:
                return moved

        addr = parse_address(text)
        if addr is not None and addr.kind == "vscode":
            if not addr.rest:
                return Route(REFUSE, text, "explicit-vscode-empty",
                             say="What should I tell VS Code?")
            t = front_tab(tabs, focus_tab, hint_tab)
            if t is not None:
                return _to_tab(t, addr.rest, "explicit-vscode")
            if not any(x.connected for x in tabs):
                return Route(MAIN, addr.rest, "explicit-vscode-not-open",
                             say=NOT_OPEN)
            return Route(REFUSE, text, "explicit-vscode-which", say=WHICH_CHAT)
        if addr is not None and addr.kind == "title":
            found, _exact = match_title(addr.name, tabs)
            if len(found) > 1:
                return Route(REFUSE, text, "explicit-title-ambiguous",
                             say=AMBIGUOUS)
            if len(found) == 1:
                t = found[0]
                if not addr.rest:
                    return Route(REFUSE, text, "explicit-title-empty",
                                 say=f"What should I tell the {t.title} chat?")
                if not t.connected:
                    return Route(MAIN, addr.rest, "explicit-title-not-open",
                                 say=NOT_OPEN)
                return _to_tab(t, addr.rest, "explicit-title")
            if addr.strong:
                return Route(REFUSE, text, "explicit-title-none",
                             say="No chat is called that.")
            # "the weather chat, …" with no such tab is just a sentence

        if focus_tab is None:
            return Route(MAIN, text, "not-focused")
        # Only the focused tab: busyness never re-routes to another one.
        t = front_tab([x for x in tabs if x.id == focus_tab], focus_tab)

        if is_stop(text):
            if t is not None and not main_speaking and t.status == tasks.RUNNING:
                return Route(INTERRUPT, text, "stop", tab=t.id)
            return Route(MAIN, text, "stop-main")

        try:
            scope = self._classify(text)
        except Exception:
            scope = None
        if scope == CODE:
            if t is None:
                # its window went, or vori has no open record of that tab
                return Route(MAIN, text, "code-scoped-not-open", say=NOT_OPEN)
            return _to_tab(t, text, "code-scoped")
        return Route(MAIN, text, "vori-scoped" if scope == VORI else "unsure")

    def _misroute(self, side: str, tabs: list[Tab]) -> Route | None:
        with self._lock:
            last = self._last
        if last is None or self._now() - last.at > CFG.IDE_MISROUTE_HOLD_S:
            return None
        if side == VORI:
            if last.target != TAB:
                return Route(REFUSE, last.text, "misroute-same",
                             say=f"That already went to {brand.NAME}.")
            r = Route(MAIN, last.text, "misroute-to-vori",
                      withdraw=("tab", last.tab))
        else:
            if last.target == TAB:
                return Route(REFUSE, last.text, "misroute-same",
                             say="That already went to VS Code.")
            t = front_tab(tabs, last.focus_tab, last.hint_tab)
            if t is None:
                say = WHICH_CHAT if any(x.connected for x in tabs) else NOT_OPEN
                return Route(REFUSE, last.text, "misroute-no-tab", say=say)
            r = _to_tab(t, last.text, "misroute-to-vscode")
            r.withdraw = ("main",)
        log("misroute", text=last.text, was=last.target, was_tab=last.tab,
            now=r.target, now_tab=r.tab)
        return r

    def delivered(self, r: Route, *, focus_tab: str | None = None,
                  hint_tab: str | None = None) -> None:
        """Remember what was just delivered, for "no, that was for vori".
        Refusals and interrupts deliver nothing and are not remembered."""
        if r.target not in (MAIN, TAB):
            return
        with self._lock:
            if r.withdraw and self._last is not None:
                # a misroute re-sends the same words: where VS Code's focus
                # was is still the original utterance's, not the correction's
                focus_tab, hint_tab = self._last.focus_tab, self._last.hint_tab
            self._last = _Last(r.text, r.target, r.tab, focus_tab, hint_tab,
                               self._now())

    def forget(self) -> None:
        with self._lock:
            self._last = None


# -- the tuning log -----------------------------------------------------------

_log_lock = threading.Lock()


def _log_path() -> str:
    """Beside the addressing log, and the same rule: anything launched from
    `scripts/` writes to a `.scripts` sibling unless it names its own path."""
    path = os.path.expanduser(CFG.IDE_ROUTE_LOG_PATH)
    if os.environ.get("VORI_IDE_ROUTE_LOG_PATH"):
        return path
    try:
        argv0 = os.path.abspath(sys.argv[0] or "")
    except Exception:
        return path
    if os.path.basename(os.path.dirname(argv0)) != "scripts" and \
            "pytest" not in os.path.basename(argv0):
        return path
    root, ext = os.path.splitext(path)
    return f"{root}.scripts{ext}"


def log(event: str, **fields) -> None:
    """One row per routing decision and per misroute. Never fatal; off in
    incognito, like every log with the user's words in it."""
    if CFG.INCOGNITO:
        return
    row = {"ts": round(time.time(), 3), "event": event, **fields}
    try:
        path = _log_path()
        with _log_lock:
            d = os.path.dirname(path)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass
