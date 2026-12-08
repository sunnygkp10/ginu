"""state/16 — incognito: the gated files stay byte-identical; work continues.

    python scripts/test_incognito.py
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def digest(path: str) -> str:
    if not os.path.exists(path):
        return "ABSENT"
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def main() -> int:
    print("\n\033[1mincognito (state/16)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        drop_log = os.path.join(td, "drops.jsonl")
        turn_log = os.path.join(td, "turns.jsonl")
        ctx_log = os.path.join(td, "ctx.jsonl")
        note_path = os.path.join(td, "session.md")
        CFG.DROP_LOG_PATH = drop_log
        CFG.TURN_LOG_PATH = turn_log
        CFG.CTX_LOG_PATH = ctx_log
        # scripts/-run redirection would move the drop log; naming it wins
        os.environ["VORI_DROP_LOG_PATH"] = drop_log

        from vori import context, drops, tasks
        from vori.turn_model import TurnModel
        tasks._NOTE = note_path

        # normal mode: everything writes
        CFG.INCOGNITO = False
        drops.record("test.site", "no words", "hm")
        TurnModel().log("veto", prob=0.7)
        context._write({"ts": 1, "turn": 1}, ctx_log)
        tasks.note("worker 'x' finished")
        writes_happen = all(os.path.exists(p) and os.path.getsize(p) > 0
                            for p in (drop_log, turn_log, ctx_log, note_path))
        check(writes_happen, "normal mode: all four writers write")

        before = {p: digest(p) for p in (drop_log, turn_log, ctx_log, note_path)}

        # incognito: same calls, zero bytes change
        CFG.INCOGNITO = True
        drops.record("test.site", "no words", "secret words")
        TurnModel().log("commit", prob=0.9)
        context._write({"ts": 2, "turn": 2}, ctx_log)
        tasks.note("something private happened")
        after = {p: digest(p) for p in before}
        check(before == after,
              "incognito: the same calls leave every file byte-identical")

        # the registry still works (agents must function)
        store = tasks.TaskStore(root=os.path.join(td, "tasks"))
        store.save(tasks.TaskRecord(label="job", status="running"))
        check(store.load("job") is not None,
              "the task registry still writes — agents keep working")

        # flipping back resumes the record
        CFG.INCOGNITO = False
        tasks.note("back on the record")
        check(digest(note_path) != before[note_path],
              "flipping off resumes writes at once")

        # rhythm/owner learning writes are gated (spot check rhythm)
        from vori.rhythm import Rhythm, Sample
        CFG.INCOGNITO = True
        prior_path = os.path.join(td, "rhythm.json")
        r = Rhythm(prior_path=prior_path)
        for _ in range(CFG.RHYTHM_MIN_GAPS + 1):
            tok = r.offer(Sample(gaps_ms=[300.0, 400.0, 500.0],
                                 voiced_ms=2000.0, total_ms=3500.0))
            r.accept(tok)
        check(not os.path.exists(prior_path),
              "what the rhythm learned tonight stays tonight")

        CFG.INCOGNITO = False

    n = 5
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
