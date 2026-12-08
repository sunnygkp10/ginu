#!/usr/bin/env python3
"""mem/session-summary — one line per session, where the dreamer reads.

A session records what it did in one line so memory reads it back rather than
reverse-engineering logs. That is the
prerequisite for the dreamer having session history worth reading.

Guards:
  - one line, and only one, per session
  - it lands in the session's own day file, AFTER that session's turns —
    the pass-offset invariant `storage/sessions.py` documents
  - the model is never called for a session with nothing in it, and a
    line is written anyway
  - a model that answers NOTHING, times out, or explodes still leaves a
    line
  - incognito writes nothing at all
  - a session that died without writing its line is found and backfilled;
    the live session is not
  - `summaries()` reads them back in order

No real model call is made: `oneshot.run` is replaced, which is the
whole seam (`vori/session_summary.py` has exactly one caller of it).

Run:  python scripts/test_session_summary.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import oneshot, session_summary
from vori.config import CFG
from vori.storage import paths
from vori.storage import sessions as session_log

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def fake_model(reply: str):
    def run(prompt: str, **kw) -> str:
        fake_model.seen.append(prompt)
        if isinstance(reply, Exception):
            raise reply
        return reply
    fake_model.seen = []
    oneshot.run = run
    return run


def day_rows(when: datetime) -> list[dict]:
    p = paths.logs() / session_log.path_for(when)
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()]


def speak(session: str, n: int, when: datetime) -> None:
    for i in range(n):
        session_log.record_turn("user", f"question number {i} about the relay",
                                session=session, when=when)
        session_log.record_turn("vori", f"answer number {i}",
                                session=session, when=when)


def main() -> int:
    real_run = oneshot.run
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        CFG.SESSION_SUMMARY = True
        CFG.INCOGNITO = False
        now = datetime.now(timezone.utc)

        print("the happy path")
        speak("s-alpha", 4, now)
        fake_model("Worked through the relay's credential handling and "
                   "decided the phone keeps its pairing across a restart.")
        text = session_summary.write_for_session(
            "s-alpha", started="2026-09-22T01:00:00Z", project="vori")
        check("a line was written", "relay" in text.lower(), repr(text))
        rows = day_rows(now)
        summaries = [r for r in rows
                     if r.get("kind") == session_log.SUMMARY_KIND]
        check("exactly one summary row", len(summaries) == 1, str(len(summaries)))
        check("it is the last line of the day file",
              rows[-1] is summaries[0] or rows[-1] == summaries[0])
        check("it carries the session id",
              summaries[0].get("session") == "s-alpha")
        check("…and the counts", summaries[0].get("turns") == 8
              and summaries[0].get("user_turns") == 4, str(summaries[0]))
        check("…and the project", summaries[0].get("project") == "vori")
        check("the model saw both sides of the conversation",
              "user:" in fake_model.seen[0] and "vori:" in fake_model.seen[0])

        print("never twice")
        again = session_summary.write_for_session("s-alpha")
        check("a second call writes nothing", again == "", repr(again))
        check("still one summary row",
              len([r for r in day_rows(now)
                   if r.get("kind") == session_log.SUMMARY_KIND]) == 1)

        print("a line is written whatever the model does")
        speak("s-nothing", 4, now)
        fake_model("NOTHING.")
        text = session_summary.write_for_session("s-nothing")
        check("NOTHING falls back", "no summary was composed" in text, repr(text))
        check("…and the fallback still names the counts", "8 turns" in text,
              repr(text))

        speak("s-broken", 4, now)
        fake_model(RuntimeError("the CLI is not installed"))
        text = session_summary.write_for_session("s-broken")
        check("a raising model falls back", "no summary was composed" in text,
              repr(text))

        print("too little to summarise")
        speak("s-tiny", 1, now)
        fake_model("This should never be asked for.")
        text = session_summary.write_for_session("s-tiny")
        check("no model call for a two-turn session", fake_model.seen == [],
              str(fake_model.seen))
        check("but a line is still written", bool(text), repr(text))

        print("the flag is off")
        speak("s-flagoff", 4, now)
        CFG.SESSION_SUMMARY = False
        fake_model("Should not be asked.")
        text = session_summary.write_for_session("s-flagoff")
        check("no model call", fake_model.seen == [], str(fake_model.seen))
        check("mechanical line written", "no summary was composed" in text)
        CFG.SESSION_SUMMARY = True

        print("incognito")
        speak("s-secret", 4, now)
        CFG.INCOGNITO = True
        fake_model("Should not be asked.")
        text = session_summary.write_for_session("s-secret")
        check("nothing written", text == "", repr(text))
        check("no model call", fake_model.seen == [])
        CFG.INCOGNITO = False

        print("the crash case")
        yesterday = now - timedelta(days=1)
        speak("s-killed", 3, yesterday)
        missing = [r["session"] for r in
                   session_log.sessions_missing_summary(exclude="s-live")]
        check("a session with no line is found", "s-killed" in missing,
              str(missing))
        check("a summarised one is not", "s-alpha" not in missing, str(missing))
        speak("s-live", 3, now)
        missing = [r["session"] for r in
                   session_log.sessions_missing_summary(exclude="s-live")]
        check("the live session is excluded", "s-live" not in missing,
              str(missing))

        fake_model("Debugged the trigger engine's back-off and left the "
                   "auto-pause threshold alone.")
        done = session_summary.backfill_missing(live_session="s-live", limit=9)
        check("the dead session was backfilled", "s-killed" in done, str(done))
        # Appended to TODAY, on purpose: a line inserted into an earlier
        # file would shift every session line written after it and hand
        # the next pass a window it has already read. The row names the
        # session it is about; the file it sits in never did.
        check("its line is appended to today, not inserted into yesterday",
              any(r.get("kind") == session_log.SUMMARY_KIND
                  and r.get("session") == "s-killed" for r in day_rows(now))
              and not any(r.get("kind") == session_log.SUMMARY_KIND
                          for r in day_rows(yesterday)))
        check("nothing left missing except the live one",
              [r["session"] for r in
               session_log.sessions_missing_summary(exclude="s-live")] == [],
              str(session_log.sessions_missing_summary(exclude="s-live")))

        print("reading them back")
        got = [r["session"] for r in session_log.summaries(20)]
        check("in the order they were written, across days",
              got[0] == "s-alpha"
              and got.index("s-killed") > got.index("s-flagoff"), str(got))
        check("every summarised session is there, once",
              len(got) == len(set(got)) and {"s-alpha", "s-killed",
                                             "s-tiny"} <= set(got), str(got))
        check("every one carries text",
              all(r.get("text") for r in session_log.summaries(20)))

        os.environ.pop("VORI_HOME", None)
    oneshot.run = real_run
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
