"""Self-echo recovery: notice it, ask once, re-measure once, then (only then) advise.
Ginu can keep interrupting itself with its own voice and then advise earphones.
`/remeasure` fixes it on the spot. The cached
canceller verdict for the device pair had gone wrong and nothing in the session
corrected it — `session._note_echo_observed` only throws the cache away for the
NEXT start, and only on a words conviction.

This module is the policy and nothing else — no audio, no threads, no session.
It decides *when* the session should offer the re-check and *whether* the
earphones advice is allowed yet; `VoiceSession` does the asking, the waiting
for a quiet gap and the measuring (the very code path `/remeasure` runs).

The rules, each of which has a test that fails without it:

- Self-echo detections are counted per device pair. At `ask_at` of them the
  session is told to ASK (never to just run — the re-check plays a test sound).
- A pair is asked about once, and re-measured at most once, per session. A
  "no" ends the asking for the whole session.
- The earphones advice is withheld until a re-measure has run on this pair and
  echo has been detected again after it. A declined re-check releases the
  advice too — the person chose not to fix it, so withholding it would be
  withholding the only remaining help.
"""

from __future__ import annotations

import re
import threading

#: Phrases a person uses when the echo cancellation is not working. Matched on
#: a whole utterance, so "echo cancellation isn't working" counts and a
#: sentence merely containing the word "echo" does not.
_COMPLAINT = re.compile(
    r"\b(echo[- ]?cancel\w*|cancell?ation|the echo|your echo|hearing (?:itself|yourself)"
    r"|hear(?:ing)? (?:your|its) own voice|interrupting (?:itself|yourself))\b"
    r".{0,40}\b(not working|isn'?t working|doesn'?t work|don'?t work|broken|"
    r"failing|not helping|is bad|keeps? (?:happening|going))\b"
    r"|\b(not working|isn'?t working|broken)\b.{0,20}\b(echo|echo[- ]?cancel\w*)\b",
    re.IGNORECASE)


def is_complaint(text: str) -> bool:
    """Is this utterance the person saying echo cancellation is not working?"""
    t = " ".join((text or "").split())
    return bool(t) and len(t.split()) <= 20 and _COMPLAINT.search(t) is not None


class _Pair:
    __slots__ = ("count", "asked", "ran", "after_run", "advised", "told")

    def __init__(self) -> None:
        self.count = 0          # detections before any re-measure
        self.asked = False
        self.ran = False        # a re-measure was started for this pair
        self.after_run = 0      # detections since that re-measure
        self.advised = False    # the "earphones are fair now" note went out
        self.told = False       # the "hold the advice" note went out


class EchoRecovery:
    """Per-session state. One instance lives on the `VoiceSession`."""

    def __init__(self, ask_at: int = 3) -> None:
        self.ask_at = max(1, int(ask_at))
        self._lock = threading.Lock()
        self._pairs: dict[str, _Pair] = {}
        self._declined = False

    def _pair(self, pair: str) -> _Pair:
        p = self._pairs.get(pair)
        if p is None:
            p = self._pairs[pair] = _Pair()
        return p

    # -- detections ---------------------------------------------------------

    def observe(self, pair: str) -> str:
        """One self-echo detection on `pair`. Returns what the session should
        do: `"ask"` (offer the re-check now), `"persists"` (echo is still
        there after the re-measure) or `""` (nothing yet)."""
        with self._lock:
            p = self._pair(pair)
            if p.ran:
                p.after_run += 1
                return "persists" if p.after_run == 1 else ""
            p.count += 1
            if (p.count >= self.ask_at and not p.asked and not self._declined):
                p.asked = True
                return "ask"
            return ""

    def reopen_ask(self, pair: str) -> None:
        """The offer could not be put (no quiet gap before its timeout). It
        was not answered, so it does not count as asked."""
        with self._lock:
            self._pair(pair).asked = False

    # -- the answer ---------------------------------------------------------

    def decline(self) -> None:
        """A "no": no more offers this session, on any pair."""
        with self._lock:
            self._declined = True

    @property
    def declined(self) -> bool:
        return self._declined

    def begin_run(self, pair: str) -> bool:
        """Claim the one re-measure this pair gets. False = already used."""
        with self._lock:
            p = self._pair(pair)
            if p.ran:
                return False
            p.ran = True
            p.after_run = 0
            return True

    # -- the earphones advice -----------------------------------------------

    def advice_allowed(self, pair: str) -> bool:
        """May the earphones advice be given on this pair yet?"""
        with self._lock:
            p = self._pairs.get(pair)
            if p is None:
                return True             # no echo seen: nothing to withhold
            if p.ran:
                return p.after_run > 0
            if p.count == 0:
                return True
            return self._declined

    def model_note(self, pair: str) -> str | None:
        """What the model should be told on its next turn, or None. First
        person, bracketed — the convention `_swallowed_note` set. Each note
        goes out once."""
        with self._lock:
            p = self._pairs.get(pair)
            if p is None or (p.count == 0 and not p.ran):
                return None
            if p.ran and p.after_run > 0:
                if p.advised:
                    return None
                p.advised = True
                return ("[Echo: I re-checked the echo canceller and your voice "
                        "still comes back through my microphone. Telling me to "
                        "use earphones is fair advice now.]")
            if self._declined and not p.ran:
                return None
            if p.told:
                return None
            p.told = True
            return ("[Echo: you have been hearing yourself through my "
                    "microphone. The harness is re-checking the echo canceller "
                    "on its own — don't tell me to use earphones or headphones "
                    "yet.]")
