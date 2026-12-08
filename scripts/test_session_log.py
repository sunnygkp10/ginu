#!/usr/bin/env python3
"""The conversation reaches the dreamer — vori/storage/sessions.py.

The `sessions` log kind was declared in storage/logs.py and read by
dreamer/scope.py from the day both landed, and for that whole time nothing
wrote a single line into it: extraction ran on an empty dict and the memory
store could never fill from conversation. These are the guards on the
writer that closes that, and on the two contracts it has to honour.

  - a turn lands in `sessions/<UTC day>.jsonl` carrying who, when and the
    words — and nothing acoustic; junk is refused, long turns are cut
  - one file per day is what makes the declared 90-day retention real: the
    janitor drops an aged day file and keeps today's
  - scope.compute hands those rows to the extraction job as `log_records`
  - the §8.3 offset contract: a second pass reads only what was said since
    the first, across a day rollover included
  - the cost cap: a heavy day is windowed down before it reaches the model,
    newest kept (memory/model.py's 60k budget is the real risk here)
  - the session writes both halves of a real turn, and writes nothing at
    all incognito

Run:  python scripts/test_session_log.py
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-session-log-")
os.environ["VORI_HOME"] = _TMP
atexit.register(shutil.rmtree, _TMP, True)

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}"
          + (f"\n        {detail}" if detail and not ok else ""))


from vori.storage import logs, paths, sessions, vault as vault_mod  # noqa: E402


def rows(day: datetime | None = None) -> list[dict]:
    return [json.loads(ln) for ln in
            logs.tail(sessions.path_for(day), 10_000)]


# ── the record ────────────────────────────────────────────────────────────
print("\n  the record\n")

sessions.record_turn("user", "  never use npm in this repo,\n  it desyncs "
                     "the lockfile ", session="20260904-091210")
sessions.record_turn("vori", "Understood — pnpm only.", session="20260904-091210")
got = rows()
check("both halves written", len(got) == 2, str(got))
check("the words, whitespace collapsed",
      got[0]["text"] == "never use npm in this repo, it desyncs the lockfile",
      repr(got[0].get("text")))
check("who said it", [r["who"] for r in got] == ["user", "vori"], str(got))
check("when, in UTC", got[0]["at"].endswith("Z") and got[0]["at"][:2] == "20",
      got[0]["at"])
check("traceable to the transcript", got[0]["session"] == "20260904-091210")
check("nothing acoustic rides along",
      set(got[0]) == {"at", "session", "who", "text"}, str(sorted(got[0])))

before = len(rows())
check("empty refused", not sessions.record_turn("user", "   "))
check("unknown speaker refused", not sessions.record_turn("nobody", "hello"))
check("...and neither reached disk", len(rows()) == before)

long_turn = "word " * 2000
check("long turn accepted", sessions.record_turn("vori", long_turn))
last = rows()[-1]
check("...but truncated under the extractor's per-line cap",
      len(last["text"]) <= sessions.MAX_TEXT_CHARS + 3
      and last["text"].endswith("...")
      and "\\u" not in json.dumps(last["text"]),
      str(len(last["text"])))

check("today's file, named by UTC day",
      sessions.path_for() ==
      f"sessions/{datetime.now(timezone.utc):%Y-%m-%d}.jsonl",
      sessions.path_for())

# ── retention: the day file is the unit the 90-day rule acts on ───────────
print("\n  retention\n")

aged = paths.logs() / sessions.path_for(
    datetime.now(timezone.utc) - timedelta(days=120))
aged.parent.mkdir(parents=True, exist_ok=True)
aged.write_text('{"at":"2026-05-07T09:00:00Z","who":"user","text":"old"}\n')
old_t = time.time() - 120 * 86400
os.utime(aged, (old_t, old_t))
removed = logs.janitor()
check("a day file past 90 days is dropped", aged.name in " ".join(removed),
      str(removed))
check("today's is kept", (paths.logs() / sessions.path_for()).exists())

# ── the dreamer is handed the material ────────────────────────────────────
print("\n  the dreamer's intake\n")

from vori.memory.dreamer import scope as scope_mod  # noqa: E402
from vori.memory.dreamer.jobs import Ctx, extraction  # noqa: E402

vault = vault_mod.create(paths.vault())
first = scope_mod.compute(vault)
said = [json.loads(ln)["text"] for ln in first.log_records.get("sessions", [])]
check("the pass sees the conversation",
      "never use npm in this repo, it desyncs the lockfile" in said, str(said))
check("...under the kind the pass reads",
      set(first.log_records) <= set(scope_mod._LOG_KINDS)
      and "sessions" in first.log_records, str(sorted(first.log_records)))
check("offsets recorded", first.log_offsets["sessions"] == len(first.log_records["sessions"]),
      str(first.log_offsets))

# extraction() is the consumer: it must receive those same lines.
handed: dict[str, list[str]] = {}


def spy(log_records):
    handed.update(log_records)
    return []


list(extraction(Ctx(vault=vault, index=None, store=None, scope=first),
                extractor=spy))
check("extraction() receives them",
      len(handed.get("sessions", [])) == len(first.log_records["sessions"]),
      str(len(handed.get("sessions", []))))

# ── §8.3: the next pass reads the diff, not the world ─────────────────────
print("\n  the offset contract\n")

logs.append(scope_mod.PASS_LOG, {"id": "pass_1", "to_head": vault.head(),
                                 "log_offsets": first.log_offsets})
# more of today, and a rollover into a new day file — a later name, so the
# new lines land at the end of the concatenation, which is what the flat
# per-kind offset assumes
sessions.record_turn("user", "and always run the tests before you push")
tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
sessions.record_turn("user", "tomorrow's turn", when=tomorrow)

second = scope_mod.compute(vault)
fresh = [json.loads(ln)["text"] for ln in second.log_records["sessions"]]
check("only what was said since", fresh ==
      ["and always run the tests before you push", "tomorrow's turn"], str(fresh))
check("the day rollover did not reorder history",
      second.log_offsets["sessions"] == first.log_offsets["sessions"] + 2,
      str(second.log_offsets))

# ── the cost cap ──────────────────────────────────────────────────────────
print("\n  the cost cap\n")

from vori.memory import model as mem_model  # noqa: E402

heavy = [json.dumps({"at": "2026-09-04T09:00:00Z", "who": "user",
                     "text": f"turn number {i} " + "x" * 400})
         for i in range(400)]
chunks = mem_model._chunk_logs({"sessions": heavy})
check("a heavy day becomes several per-call excerpts", len(chunks) > 1,
      str(len(chunks)))
check("each one inside the per-call limit",
      all(sum(len(ln) + 1 for v in c.values() for ln in v)
          <= mem_model._MAX_PROMPT_CHARS for c in chunks))
check("...and the whole day is in them, oldest first",
      [ln for c in chunks for ln in c["sessions"]] == heavy)

# ── the session writes it ─────────────────────────────────────────────────
print("\n  the session\n")

from types import SimpleNamespace  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402


def _fake_turn(text: str):
    return SimpleNamespace(
        full_text=text, was_interrupted=False, is_error=False,
        superseded=False,
        tool_calls=[], cost_usd=0.0, context_tokens=0, max_call_tokens=0,
        cache_read=0, cache_creation=0, input_tokens=0, output_tokens=0)


def _drive(sess: VoiceSession, said: str, spoken: str) -> None:
    """One whole turn through the real `_send_turn`, with the model
    replaced by a bridge that answers instantly. The reply is emitted from
    inside `wait_for_turn`, where the stream would really have produced it
    — `_send_turn` clears the turn's state on the way in, so a line emitted
    before the call is a line the turn never said."""
    def wait_for_turn(timeout=600.0, turn=None):
        sess._emit(spoken)
        return _fake_turn(spoken)

    sess.bridge = SimpleNamespace(
        alive=True, send=lambda payload: None, wait_for_turn=wait_for_turn,
        stderr_tail=lambda: [], interrupt=lambda: None)
    sess._send_turn(said)


CFG.TRANSCRIPT_DIR = _TMP          # the markdown half goes to the scratch dir too
sess = VoiceSession(no_ears=True)
mark = len(rows())
_drive(sess, "we're keeping Kokoro, the swap isn't worth it",
       "Right — Kokoro stays.")
wrote = rows()[mark:]
check("the session writes the user's turn and ours",
      [r["who"] for r in wrote] == ["user", "vori"], str(wrote))
check("the user's words, not the payload wrapper",
      wrote[0]["text"] == "we're keeping Kokoro, the swap isn't worth it",
      repr(wrote[0].get("text")))
check("our reply as delivered", "Kokoro stays" in wrote[1]["text"],
      repr(wrote[1].get("text")))
check("stamped with the session that said it",
      wrote[0]["session"] == sess._session_id, str(wrote[0]))

mark = len(rows())
CFG.INCOGNITO = True
try:
    _drive(sess, "this one is off the record", "Not writing that down.")
finally:
    CFG.INCOGNITO = False
check("incognito writes nothing", len(rows()) == mark, str(rows()[mark:]))

# a system nudge is labelled as such — the machine talking to itself must
# never be read back as something the user said
mark = len(rows())
sess._log_turn("system", "[background task update — mention it briefly]")
check("nudges are labelled system", rows()[mark]["who"] == "system",
      str(rows()[mark]))

failed = _results.count(False)
print(f"\n  {len(_results) - failed}/{len(_results)} pass"
      + (f"  —  {failed} FAILED" if failed else ""))
sys.exit(1 if failed else 0)
