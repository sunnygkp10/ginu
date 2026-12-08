"""Guided tours, the server half (ADR 0038).

The engine that moves the page, rings the target and draws the card lives
in the browser (`vori-web/src/tours/`), because that is the only place the
info-panel words exist and the only place a Next press can feel instant on
a phone. What lives HERE is everything the browser cannot do for itself:
  - start and end a tour, through the one `/tour` session command both
    doors reach (`taskctl command tour …` for the brain, `session_command`
    for the card's buttons) — so voice and the screen cannot disagree;
  - speak each step's lead line VERBATIM once the browser reports it, as a
    conversation turn flagged as tour narration (decision 2);
  - tell the brain where it is ("step 3 of 7, Memory; next is Voice") so it
    drives the conversation around the step itself (decision 3, amended): it
    asks a real question, answers the user's, offers to move on, nudges once
    into a silence and then waits — never advancing on its own;
  - cut tour speech dead when the user ends or skips (the owner's addition :
    ending works at ANY moment, mid-sentence included);
  - remember `tours.seen` in the vault's settings, so the phone does not
    replay what the desktop saw (decision 6).
**Never enforced.** A tour starts only when the user asks or says yes, the
first-run offer is made at most once a session, and nothing here ever
resumes or restarts a tour after it has ended — the brain's own door
refuses a start that no turn of their asked for.

The class is pure: every effect (publishing state, speaking, cutting the
mouth, sending the brain a turn, reading and writing settings) is a
callable handed in, so `scripts/test_tours.py` drives the whole lifecycle
with fakes and the session only wires it.
"""
from __future__ import annotations

import re
import threading
import uuid
from typing import Any, Callable

# -- doors ---------------------------------------------------------------------

#: The card's buttons, the command bar and the user's own words reach `/tour` as
#: the PERSON. The brain reaches it through `taskctl command` as the
#: ASSISTANT, which is held to ADR 0038's grounding rule on start.
PERSON = "person"
ASSISTANT = "assistant"

FIRST_RUN = "first-run"
WHATS_NEW = "whats-new"

#: What the browser may send as a lead / title / context, at most. A report
#: is the browser's, and the browser is trusted, but a bound keeps one bad
#: client from putting a novel into the brain's context.
_LEAD_MAX = 600
_INFO_MAX = 1600
_TITLE_MAX = 80


# -- the brain's side of decision 3 --------------------------------------------
#
# Turn-scoped instructions, not the cached system prompt: they only apply
# while a tour is running, and their content (step, next surface) changes
# every step. They tell the model WHAT to do, never the words to say — the
# only verbatim words in a tour are the lead, and the harness says those.

_VERB = "python -m vori.taskctl command tour"

_STEP_TURN = (
    "[guided tour — the user asked for it. Step {n} of {m}: {title}. The harness "
    "has just said this aloud, verbatim, and the screen is showing it: "
    "\"{lead}\" — do not repeat or reword it.{info} You are driving: you may "
    "add one or two short sentences of your own about this screen, only what "
    "that help text supports. Then {ask}. Do not move on by yourself: advance "
    "only when the user says yes or next, by running `{verb} next`. \"Skip this "
    "part\" means `{verb} skip`; \"finish\", \"end the tour\", \"that's "
    "enough\" mean `{verb} end`. If the user asks a question, answer it "
    "conversationally — you are not reading a script — then offer to "
    "continue.]"
)

_ASK = {
    "questions": "ask the user a real question: whether the user has any questions, then "
                 "whether to move on to {next}",
    "continue": "ask whether to move on to {next}",
}

_ASK_LAST = ("this is the last stop: ask whether the user has any questions, then "
             "offer to finish the tour, and mention the user can say \"show me "
             "around\" to replay it any time")

_NUDGE_TURN = (
    "[guided tour: the user hasn't answered your question about {title}. Nudge "
    "ONCE, in a few words — something like \"want to keep going?\" — then "
    "wait for the user. Do not advance, and do not nudge again.]"
)

# The three below are NOTES, not turns: the session prefixes the next turn
# it sends (the user's, or the next step's) with one, so the brain's context is
# right without vori saying anything nobody asked for.

_ENDED_TURN = (
    "[context: the user ended the guided tour ({how}); the harness stopped it and "
    "cut its speech. Don't bring it up unless the user does, and never offer to "
    "resume or restart it — the user can say \"show me around\" any time.]"
)

_COMPLETED_TURN = (
    "[context: the user finished the guided tour, past its last stop. Don't "
    "restart it.]"
)

_SKIPPED_TURN = (
    "[context: during the tour the user skipped {title}; the screen has moved on. "
    "Don't talk about the skipped step.]"
)

_EMPTY_TURN = (
    "[guided tour {id}: there was nothing to show — no tagged change since "
    "the user last looked, or nothing that exists on this screen. Say so plainly "
    "in one short sentence; the full release notes are in Settings → "
    "Updates. Don't start another tour.]"
)

_OFFER_TURN = (
    "[first run: the user has never taken the tour of Ginu. Offer it ONCE, in one "
    "short sentence — would they like you to show them around? If the user says yes, "
    "run `{verb} first-run`. If the user says no or ignores it, run `{verb} "
    "decline` on a no and drop it either way: never offer again this "
    "session, and never start it without the user's yes.]"
)


# -- the user's words, matched locally ------------------------------------------------
#
# Only the unmistakable ones: "<end|stop|finish…> the tour" and "skip this
# step/part". Everything fuzzier ("let's finish this", "that's enough")
# goes to the brain, which has the verb. Matching locally is what makes
# ending deterministic — the speech is cut before any model has read a word.

_END_RE = re.compile(
    r"\b(?:end|stop|finish|quit|exit|close|cancel)\b(?:\s+\w+){0,2}?\s+tour\b",
    re.I)
_SKIP_RE = re.compile(
    r"\bskip\s+(?:this|that|the)\s+(?:part|step|one|bit|screen)\b", re.I)


def words_intent(text: str) -> str | None:
    """'end', 'skip' or None for one turn of the user's, while a tour runs."""
    t = (text or "").strip()
    if not t:
        return None
    if _END_RE.search(t):
        return "end"
    if _SKIP_RE.search(t):
        return "skip"
    return None


# -- tours.seen, in the vault's settings ---------------------------------------

def _settings_path():
    from .storage import paths as storage_paths
    return storage_paths.vault() / "settings" / "settings.yaml"


def read_settings() -> dict:
    """`tours` from `settings/settings.yaml`: `{seen: {id: version},
    first_run_declined: bool}`. Missing or unreadable reads as nothing seen."""
    import yaml
    try:
        data = yaml.safe_load(_settings_path().read_text(encoding="utf-8")) or {}
    except Exception:       # noqa: BLE001 — a tour must never fail a boot
        data = {}
    block = data.get("tours") if isinstance(data, dict) else None
    block = block if isinstance(block, dict) else {}
    seen = block.get("seen") if isinstance(block.get("seen"), dict) else {}
    return {"seen": {str(k): str(v) for k, v in seen.items()},
            "first_run_declined": bool(block.get("first_run_declined"))}


def write_settings(update: Callable[[dict], None]) -> dict:
    """Read fresh, apply, write — merged onto whatever else the file holds,
    the same read-modify-write `dreamer/triggers._mark_seeded` uses."""
    import yaml
    path = _settings_path()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:       # noqa: BLE001
        data = {}
    if not isinstance(data, dict):
        data = {}
    block = dict(data.get("tours") or {})
    block.setdefault("seen", {})
    block["seen"] = dict(block["seen"] or {})
    update(block)
    data["tours"] = block
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                    encoding="utf-8")
    return read_settings()


# -- the engine ----------------------------------------------------------------

class Tours:
    """One session's tours. Thread-safe: the card's acts, the verb socket,
    the listen thread and the silence loop all reach it."""

    def __init__(self, *,
                 publish: Callable[[dict], None],
                 speak: Callable[[str], None],
                 cut: Callable[[str, str], None],
                 tell: Callable[[str], None],
                 note: Callable[[str], None] = lambda _t: None,
                 grounded: Callable[[], bool] = lambda: True,
                 version: str = "",
                 settings_read: Callable[[], dict] = read_settings,
                 settings_write: Callable[[Callable[[dict], None]], dict] = write_settings,
                 log: Callable[[str], None] = lambda _m: None) -> None:
        self._publish = publish
        self._speak = speak
        self._cut = cut
        self._tell = tell
        self._note = note
        self._grounded = grounded
        self._version = version
        self._read = settings_read
        self._write = settings_write
        self._log = log
        self._lock = threading.RLock()
        self.active: dict | None = None
        self._last_narrated: tuple[str, int] | None = None
        self._awaiting = False          # vori asked; the user hasn't answered
        self._nudged = False            # the one nudge for this step is spent
        self._offered = False           # the first-run offer, once a session
        # Read on first use, not here: the session builds this before its
        # vault is open, and a read now would see "nothing seen" forever.
        self._settings_cache: dict | None = None

    # -- reads -----------------------------------------------------------------

    def _safe_read(self) -> dict:
        try:
            return self._read()
        except Exception:   # noqa: BLE001
            return {"seen": {}, "first_run_declined": False}

    @property
    def _settings(self) -> dict:
        if self._settings_cache is None:
            self._settings_cache = self._safe_read()
        return self._settings_cache

    @_settings.setter
    def _settings(self, value: dict) -> None:
        self._settings_cache = value

    def refresh(self) -> None:
        """Re-read `tours.seen` (the vault came up, or another device
        wrote it) and republish."""
        self._settings_cache = None
        self._push()

    def slot(self) -> dict:
        """What the browser adopts (`session.tour`). `seq` moves on every
        server-side change, so a client applies each one exactly once."""
        with self._lock:
            a = self.active
            out: dict[str, Any] = {
                "seen": dict(self._settings.get("seen") or {}),
                "first_run_declined": bool(self._settings.get("first_run_declined")),
                "offer": self._offer_visible(),
            }
            if a:
                out.update(active=True, id=a["id"], nonce=a["nonce"],
                           step=a["step"], seq=a["seq"])
            else:
                out.update(active=False)
            return out

    def _offer_visible(self) -> bool:
        s = self._settings
        return (FIRST_RUN not in (s.get("seen") or {})
                and not s.get("first_run_declined"))

    def status(self) -> str:
        with self._lock:
            a = self.active
            if not a:
                return "no tour running"
            total = a.get("total") or "?"
            title = a.get("title") or ""
            nxt = a.get("next_title")
            line = f"tour {a['id']}: step {a['step'] + 1} of {total}"
            if title:
                line += f", {title}"
            if nxt is None and not (a.get("titles") or title):
                return line         # not reported yet: say nothing we don't know
            return line + (f"; next is {nxt}" if nxt else "; last step")

    def holds_silence(self) -> bool:
        """While a tour runs, vori waits rather than filling silence with
        ordinary nudges — its one tour nudge is the only thing it says."""
        return self.active is not None

    # -- the command -------------------------------------------------------------

    def command(self, arg: str, door: str = PERSON) -> str:
        """`/tour <arg>`. Returns the one line the command prints."""
        words = (arg or "").strip().lower().split()
        verb = words[0] if words else "status"
        rest = words[1:]
        if verb in ("first-run", "firstrun", "around", "start") and not rest:
            return self.start(FIRST_RUN, door)
        if verb in ("start", "replay") and rest:
            return self.start(rest[0], door)
        if verb in ("whats-new", "whatsnew", "new"):
            return self.start(WHATS_NEW, door)
        if verb == "next":
            return self.move(+1, door, why="next")
        if verb == "back":
            return self.move(-1, door, why="back")
        if verb == "skip" and rest and rest[0].isdigit():
            # The card's Skip: the browser has already moved to `n`.
            return self.skip_to(int(rest[0]), door)
        if verb == "skip":
            return self.move(+1, door, why="skip")
        if verb == "goto" and rest and rest[0].isdigit():
            return self.goto(int(rest[0]), door)
        if verb in ("end", "stop", "finish", "done", "quit", "exit"):
            how = {"completed": "completed", "empty": "empty"}.get(
                (rest or [""])[0], "finished")
            return self.end(door, how=how)
        if verb == "decline":
            return self.decline()
        if verb == "status":
            return self.status()
        if verb.startswith(("first", "whats")) or re.fullmatch(r"[a-z0-9.\-]+", verb):
            return self.start(verb, door)
        return f"tour: unknown argument {arg!r}"

    def start(self, tour_id: str, door: str = PERSON) -> str:
        with self._lock:
            if door == ASSISTANT and not self._grounded():
                # ADR 0038: a start needs a request or a yes in the CURRENT
                # turn of the user's. A turn the system generated (a nudge, a task
                # report, the boot brief) authorises nothing — refuse rather
                # than guess, and this is also what keeps an ended tour from
                # coming back on vori's own initiative.
                self._log(f"tour start refused: {tour_id} (no turn of the user's asked)")
                return ("tour not started: only the user can start a tour — in this "
                        "turn, by asking or saying yes")
            nonce = uuid.uuid4().hex[:12]
            seq = (self.active or {}).get("seq", 0) + 1
            self.active = {"id": tour_id, "nonce": nonce, "step": 0,
                           "seq": seq, "total": 0, "title": "", "next_title": ""}
            self._awaiting = False
            self._nudged = False
            self._offered = True        # a tour the user took needs no offer
        self._log(f"tour started: {tour_id} ({door})")
        self._push()
        return (f"tour {tour_id} started — the screen moves with it. Each step "
                f"arrives as a bracketed note; say nothing about the tour until "
                f"the first one does.")

    def move(self, delta: int, door: str = PERSON, why: str = "next") -> str:
        with self._lock:
            a = self.active
            if not a:
                return "no tour running"
            target = a["step"] + delta
        if why == "skip" or door == PERSON:
            # The user moved it themselves — whatever vori was saying about the old
            # step is now about the wrong screen.
            self._cut(why, door)
        if why == "skip" and door == PERSON:
            self._note(_SKIPPED_TURN.format(title=a.get("title") or "that step"))
        return self.goto(target, door, _cut=False)

    def skip_to(self, step: int, door: str = PERSON) -> str:
        with self._lock:
            a = self.active
            if not a:
                return "no tour running"
            title = a.get("title") or "that step"
        self._cut("skip", door)
        if door == PERSON:
            self._note(_SKIPPED_TURN.format(title=title))
        return self.goto(step, door, _cut=False)

    def goto(self, step: int, door: str = PERSON, _cut: bool = True) -> str:
        with self._lock:
            a = self.active
            if not a:
                return "no tour running"
            if step < 0:
                step = 0
            total = a.get("total") or 0
            if total and step >= total:
                finished = True
            else:
                finished = False
                if step == a["step"]:
                    return self.status()
                a["step"] = step
                a["seq"] += 1
                self._name_step(a)
                self._awaiting = False
                self._nudged = False
        if finished:
            return self.end(door, how="completed", cut=False)
        if _cut and door == PERSON:
            self._cut("goto", door)
        self._push()
        return self.status()

    @staticmethod
    def _name_step(a: dict) -> None:
        """Point `title` / `next_title` at the step `a["step"]` now is. The
        browser's report names them only once the step has rendered, which
        is after the command that moved it has printed its status — so the
        titles are looked up from the step list the last report carried, and
        left unnamed (never the old step's) when there is none."""
        titles = a.get("titles") or []
        i = a["step"]
        a["title"] = titles[i] if i < len(titles) else ""
        a["next_title"] = titles[i + 1] if i + 1 < len(titles) else None

    def end(self, door: str = PERSON, how: str = "finished",
            cut: bool = True) -> str:
        """Stop the tour, cut its speech, mark it seen. Idempotent."""
        with self._lock:
            a = self.active
            if not a:
                return "no tour running"
            self.active = None
            self._awaiting = False
            self._nudged = False
            tour_id = a["id"]
        if cut:
            # Before anything else that could take time: the speech stops
            # the instant the user asks, not after a settings write.
            self._cut("end", door)
        self._mark_seen(tour_id)
        self._log(f"tour ended: {tour_id} ({how}, {door})")
        self._push(ended=a["seq"] + 1)
        if how == "empty":
            # The user asked ("what's new?") and there is nothing to show: the
            # honest answer is said, once, in vori's words.
            self._tell(_EMPTY_TURN.format(id=tour_id))
        elif door == PERSON:
            # The brain ran `tour end` itself and knows; anything else ended
            # it under the brain's feet, and its next turn must not carry on
            # a tour that is gone. A NOTE on the user's next turn, not a turn of
            # its own: the user pressed Finish, and a spoken "okay, tour ended"
            # nobody asked for is exactly the filler they have turned off.
            self._note((_COMPLETED_TURN if how == "completed"
                        else _ENDED_TURN).format(how=how))
        return f"tour {tour_id} ended — say \"show me around\" to replay it"

    def decline(self) -> str:
        with self._lock:
            self._offered = True
        try:
            self._settings = self._write(
                lambda b: b.__setitem__("first_run_declined", True))
        except Exception as e:  # noqa: BLE001
            self._log(f"tours.seen write failed: {e}")
            self._settings["first_run_declined"] = True
        self._push()
        return "no tour — say \"show me around\" any time"

    def _mark_seen(self, tour_id: str) -> None:
        key = WHATS_NEW if tour_id.startswith(WHATS_NEW) else tour_id
        version = self._version
        try:
            self._settings = self._write(
                lambda b: b["seen"].__setitem__(key, version))
        except Exception as e:  # noqa: BLE001 — seen is a courtesy
            self._log(f"tours.seen write failed: {e}")
            self._settings.setdefault("seen", {})[key] = version

    def _push(self, ended: int | None = None) -> None:
        slot = self.slot()
        if ended is not None:
            slot["seq"] = ended
        try:
            self._publish(slot)
        except Exception as e:  # noqa: BLE001
            self._log(f"tour publish failed: {e}")

    # -- the browser's report --------------------------------------------------

    def report(self, p: dict) -> tuple[bool, str]:
        """The browser rendered a step: speak its lead and tell the brain.

        Stale reports (an ended tour, an older nonce) are refused, so a
        report racing an end can never put the tour's voice back."""
        nonce = str(p.get("nonce") or "")
        try:
            step = int(p.get("step", -1))
            total = int(p.get("total", 0))
        except (TypeError, ValueError):
            return False, "bad step"
        lead = str(p.get("lead") or "").strip()[:_LEAD_MAX]
        title = str(p.get("title") or "").strip()[:_TITLE_MAX]
        nxt = str(p.get("next_title") or "").strip()[:_TITLE_MAX]
        info = str(p.get("info") or "").strip()[:_INFO_MAX]
        ask = str(p.get("ask") or "questions")
        with self._lock:
            a = self.active
            if not a or a["nonce"] != nonce:
                return False, "no such tour running"
            if step < 0 or not lead:
                return False, "bad step"
            # The browser is the step's authority (Next is applied there at
            # once); the server follows, so the brain's next `tour next`
            # counts from where the screen actually is.
            if step != a["step"]:
                a["step"] = step
                a["seq"] += 1
            a.update(total=max(total, 1), title=title, next_title=nxt)
            titles = p.get("titles")
            if isinstance(titles, list):
                a["titles"] = [str(x).strip()[:_TITLE_MAX] for x in titles[:64]]
            # The same step reported twice in a row is a reload or a
            # re-render, not a request to hear it again. Back to an earlier
            # step is a different step, and is narrated again.
            key = (nonce, step)
            if key == self._last_narrated:
                return True, "already narrated"
            self._last_narrated = key
            self._awaiting = True
            self._nudged = False
            n, m = step + 1, a["total"]
        self._speak(lead)
        ask_clause = (_ASK_LAST if not nxt or n >= m
                      else _ASK.get(ask, _ASK["questions"]).format(next=nxt))
        info_clause = (f" The full help text for this screen, for answering "
                       f"the user's questions (never read it out): {info}" if info else "")
        self._tell(_STEP_TURN.format(n=n, m=m, title=title or "this screen",
                                     lead=lead, info=info_clause,
                                     ask=ask_clause, verb=_VERB))
        return True, "narrated"

    # -- the user's words and their silence --------------------------------------------

    def heard(self, text: str) -> str | None:
        """A turn of the user's, before the brain sees it. Returns the action taken
        ('end' / 'skip') when the words were a tour control, else None —
        and any turn of the user's answers vori's question, so the nudge is off."""
        with self._lock:
            if not self.active:
                return None
            self._awaiting = False
        intent = words_intent(text)
        if intent == "end":
            self.end(PERSON, how="by voice")
            return "end"
        if intent == "skip":
            self.move(+1, PERSON, why="skip")
            return "skip"
        return None

    def should_nudge(self, quiet_s: float, gap_s: float) -> bool:
        """Decision 3: after vori's question, ONE nudge into a silence."""
        with self._lock:
            if not self.active or not self._awaiting or self._nudged:
                return False
            if quiet_s < gap_s:
                return False
            self._nudged = True
            title = self.active.get("title") or "this screen"
        self._tell(_NUDGE_TURN.format(title=title))
        return True

    # -- the first-run offer (decision 4) -------------------------------------

    def should_offer(self, quiet_s: float, wait_s: float) -> bool:
        """The ONE spoken offer, after a longer pause, at most once a
        session, and never once the user has seen or declined it."""
        with self._lock:
            if self._offered or self.active or not self._offer_visible():
                return False
            if quiet_s < wait_s:
                return False
            self._offered = True
        self._log("first-run tour offered (once this session)")
        self._tell(_OFFER_TURN.format(verb=_VERB))
        return True
