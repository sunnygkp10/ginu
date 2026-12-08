#!/usr/bin/env python3
"""mem/transcript-query — memory.session.transcript, job 2 of the session-
history backend ("what the dreamer reads").
The Claude CLI's own JSONL transcripts are the receipt behind a session's
one-line summary — and they are enormous (measured : 219MB and
56MB for single sessions). This query's whole job is putting a bounded page
between a caller and that file. Guards, in the order the brief asked for
them:

  - happy path: the right turns come back, oldest first, `who` mapped to
    `user`/`vori`
  - tool noise is gone: tool_use, tool_result, thinking blocks, attachment/
    system/queue-operation lines never become rows
  - offset/limit page correctly, and `has_more` says whether another page
    exists
  - an over-large `limit` is CLAMPED to `MAX_LIMIT`, not obeyed — and the
    clamp actually bites (more real turns exist than the cap allows)
  - the total-bytes cap actually holds on a page of long turns, and
    `truncated` says the byte cap (not the count) is what cut it short
  - negative offset/limit are clamped, not refused
  - an unknown session, and a session with no transcript recorded, both
    come back `not_found` — never a traceback
  - a session whose transcript file has since been deleted also comes back
    `not_found`, not an unhandled `FileNotFoundError`
  - reading a large synthetic file stays memory-bounded — this is measured
    directly (tracemalloc peak vs. file size), not inferred from the code

Run:  python scripts/test_memory_transcript_query.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import tracemalloc

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori.memory import handlers as h
from vori.memory.system import MemorySystem
from vori.state.registry import HandlerError, Registry
from vori.storage import cli_transcript
from vori.storage import sessions as session_log

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 8))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, hash(tok) % 8] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


def expect_error(fn, code):
    try:
        fn()
        return False
    except HandlerError as e:
        return e.code == code


# ── fixture helpers ─────────────────────────────────────────────────────

def _user(text: str, at: str = "2026-09-22T01:00:00.000Z") -> dict:
    return {"type": "user", "timestamp": at,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def _assistant(text: str, at: str = "2026-09-22T01:00:01.000Z") -> dict:
    return {"type": "assistant", "timestamp": at,
            "message": {"role": "assistant",
                       "content": [{"type": "text", "text": text}]}}


def _tool_use(at: str = "2026-09-22T01:00:02.000Z") -> dict:
    return {"type": "assistant", "timestamp": at,
            "message": {"role": "assistant",
                       "content": [{"type": "tool_use", "name": "Bash",
                                   "input": {"command": "ls"}}]}}


def _tool_result(at: str = "2026-09-22T01:00:03.000Z") -> dict:
    return {"type": "user", "timestamp": at,
            "message": {"role": "user",
                       "content": [{"type": "tool_result", "content": "file1\nfile2"}]}}


def _attachment(at: str = "2026-09-22T01:00:04.000Z") -> dict:
    return {"type": "attachment", "timestamp": at,
            "attachment": {"type": "environment"}}


def _system_init(at: str = "2026-09-22T00:59:59.000Z") -> dict:
    return {"type": "system", "subtype": "init", "timestamp": at,
            "session_id": "cli-abc-123"}


def _queue_op() -> dict:
    return {"type": "queue-operation", "operation": "enqueue"}


def _write_jsonl(path: str, rows: list[dict]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


CLI_SESSION = "cli-abc-123"
WORKDIR = "/Users/alex/code/ginu"


def _transcript_file(projects_dir: str) -> str:
    munged = cli_transcript._munge(WORKDIR)
    return os.path.join(projects_dir, munged, f"{CLI_SESSION}.jsonl")


def main() -> int:
    with tempfile.TemporaryDirectory() as vori_home, \
         tempfile.TemporaryDirectory() as projects_dir:
        os.environ["VORI_HOME"] = vori_home
        os.environ["VORI_CLAUDE_PROJECTS_DIR"] = projects_dir
        script = {"verdict": "new"}
        sys_ = MemorySystem.boot(model=lambda p: json.dumps(script),
                                 encoder=BagOfWords(), model_name="fake",
                                 skip_lock=True)
        reg = Registry()
        h.register(reg, sys_)

        # A session with a resolvable transcript: recorded via the normal
        # write path, same as `_write_session_summary` would leave it.
        session_log.record_summary(
            "s-mapped", "Talked about the transcript reader.",
            cli_session=CLI_SESSION, cli_workdir=WORKDIR)
        # A session recorded the old way — no cli_session/cli_workdir at
        # all, the shape every summary had before this field existed.
        session_log.record_summary("s-unmapped", "An older session.")

        print("happy path — the right turns, oldest first, noise gone")
        rows = [
            _system_init(),
            _user("Remember the codeword PELICAN-42."),
            _attachment(),
            _assistant("Got it — PELICAN-42."),
            _tool_use(),
            _tool_result(),
            _assistant("Ran ls for you: file1, file2."),
            _queue_op(),
        ]
        _write_jsonl(_transcript_file(projects_dir), rows)

        out = reg.run_query("memory.session.transcript", {"session": "s-mapped"})
        texts = [t["text"] for t in out["turns"]]
        whos = [t["who"] for t in out["turns"]]
        check("exactly the three conversational turns, nothing else",
              len(out["turns"]) == 3, str(out["turns"]))
        check("tool_use, tool_result, attachment, system-init, queue-op "
              "never became a turn",
              all("PELICAN" in t or "ls for you" in t for t in texts), texts)
        check("oldest first", texts[0] == "Remember the codeword PELICAN-42.",
              texts)
        check("who is mapped to the product's own vocabulary",
              whos == ["user", "vori", "vori"], whos)
        check("each turn carries its own timestamp",
              all(t["at"] for t in out["turns"]), str(out["turns"]))
        check("no more pages after three turns on a default page",
              out["has_more"] is False, str(out))
        check("nothing was truncated on a small page", out["truncated"] is False,
              str(out))

        print("pagination — offset/limit")
        page1 = reg.run_query("memory.session.transcript",
                              {"session": "s-mapped", "offset": 0, "limit": 2})
        page2 = reg.run_query("memory.session.transcript",
                              {"session": "s-mapped", "offset": 2, "limit": 2})
        check("page 1 has 2 turns and says there's more",
              len(page1["turns"]) == 2 and page1["has_more"] is True, str(page1))
        check("page 2 picks up where page 1 left off",
              page2["turns"][0]["text"] == texts[2], str(page2))
        check("page 2 is the last page", page2["has_more"] is False, str(page2))

        print("an over-large limit is clamped, not obeyed")
        many_rows = [_user(f"turn {i}") for i in range(cli_transcript.MAX_LIMIT + 20)]
        _write_jsonl(_transcript_file(projects_dir), many_rows)
        big_ask = reg.run_query("memory.session.transcript",
                                {"session": "s-mapped", "limit": 10_000})
        check("the response's own limit field reports the clamped value, "
              "not the ask", big_ask["limit"] == cli_transcript.MAX_LIMIT,
              str(big_ask["limit"]))
        check("the clamp actually bit — more turns exist than came back",
              len(big_ask["turns"]) == cli_transcript.MAX_LIMIT, len(big_ask["turns"]))
        check("has_more is true — there really was more beyond the cap",
              big_ask["has_more"] is True, str(big_ask["has_more"]))

        print("negative offset/limit are clamped, not refused")
        neg = reg.run_query("memory.session.transcript",
                            {"session": "s-mapped", "offset": -5, "limit": -3})
        check("no error, and a real (clamped) page comes back",
              neg["offset"] == 0 and neg["limit"] == 1 and len(neg["turns"]) == 1,
              str(neg))

        print("the total-bytes cap actually holds")
        long_text = "x" * cli_transcript.MAX_TURN_CHARS
        # Comfortably more turns than MAX_PAGE_CHARS / MAX_TURN_CHARS, so the
        # byte cap — not the turn-count cap — is what has to stop this page.
        n_turns = (cli_transcript.MAX_PAGE_CHARS // cli_transcript.MAX_TURN_CHARS) + 10
        assert n_turns < cli_transcript.MAX_LIMIT, \
            "fixture assumption broken: byte cap must bite before the count cap"
        long_rows = [_user(long_text) for _ in range(n_turns)]
        _write_jsonl(_transcript_file(projects_dir), long_rows)
        capped = reg.run_query("memory.session.transcript",
                               {"session": "s-mapped", "limit": cli_transcript.MAX_LIMIT})
        total_chars = sum(len(t["text"]) for t in capped["turns"])
        check("returned text never exceeds the byte cap",
              total_chars <= cli_transcript.MAX_PAGE_CHARS,
              f"total={total_chars} cap={cli_transcript.MAX_PAGE_CHARS}")
        check("fewer turns came back than the (uncapped-by-count) fixture has",
              len(capped["turns"]) < n_turns, len(capped["turns"]))
        check("truncated says the byte cap is what cut it short",
              capped["truncated"] is True, str(capped["truncated"]))
        check("a single long turn is itself capped at MAX_TURN_CHARS",
              len(capped["turns"][0]["text"]) <= cli_transcript.MAX_TURN_CHARS,
              len(capped["turns"][0]["text"]))

        print("an unknown session id -> not_found, not a crash")
        check("no such session -> not_found", expect_error(
            lambda: reg.run_query("memory.session.transcript", {"session": "nope"}),
            "not_found"))

        print("a session with no cli_session on record -> not_found")
        check("an old-shape summary with nothing to resolve -> not_found",
              expect_error(
                  lambda: reg.run_query("memory.session.transcript",
                                        {"session": "s-unmapped"}),
                  "not_found"))

        print("a session whose transcript file is gone -> not_found, not a traceback")
        session_log.record_summary(
            "s-deleted-file", "Recorded, but the file never made it.",
            cli_session="cli-does-not-exist", cli_workdir=WORKDIR)
        check("missing jsonl on disk -> not_found", expect_error(
            lambda: reg.run_query("memory.session.transcript",
                                  {"session": "s-deleted-file"}),
            "not_found"))

        print("reading a large file is memory-bounded (measured, not assumed)")
        # ~25MB, one small turn per line — smaller than the 219MB the brief
        # measured, but big enough that a whole-file read would show up
        # clearly against a streaming implementation's peak.
        target_bytes = 25 * 1024 * 1024
        big_path = os.path.join(projects_dir, "big", "cli-big-session.jsonl")
        os.makedirs(os.path.dirname(big_path), exist_ok=True)
        written = 0
        i = 0
        with open(big_path, "w") as f:
            while written < target_bytes:
                line = json.dumps(_user(f"turn number {i} of a very long session"))
                f.write(line + "\n")
                written += len(line) + 1
                i += 1
        file_size = os.path.getsize(big_path)
        check("fixture is actually large enough to be a meaningful test",
              file_size > 20 * 1024 * 1024, file_size)

        tracemalloc.start()
        # read_page resolves its path from (cli_session, cli_workdir); "big"
        # munges to itself (no slashes or dots), matching the fixture above.
        page = cli_transcript.read_page("cli-big-session", "big",
                                        offset=i - 3, limit=3)
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        check("a late-offset read over a 20MB+ file still returns real turns",
              len(page["turns"]) == 3, str(page))
        check("peak traced allocation stays a small fraction of the file "
              "size — proof the file was streamed, not loaded whole",
              peak < file_size // 4,
              f"peak={peak} file_size={file_size} (would be near file_size "
              f"if the whole file were read into memory at once)")

        os.environ.pop("VORI_HOME", None)
        os.environ.pop("VORI_CLAUDE_PROJECTS_DIR", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
