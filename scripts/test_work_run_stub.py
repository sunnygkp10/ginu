#!/usr/bin/env python3
"""A harness instruction to the assistant never renders in the conversation.
`task_run_request` composes a long bracketed brief for the model. It used
to be echoed whole as if the user had typed it. Now the conversation shows
nothing for it: the machine feed gets a one-line record and the model
still receives the full text. The same holds for the attachment note.

Run:  python scripts/test_work_run_stub.py
"""
from __future__ import annotations

import os
import pathlib
import queue
import sys
import threading

os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


NOTE = ('[run request from the Work screen — project Workspace boundaries (workspace-boundaries), '
        'task: "T8 Desk auto-merge at harvest" (task id abc123def456, not on the board yet). '
        'Stated dependencies: none stated. The user pressed Run; nothing has been started.]')


def main() -> int:
    from vori.session import VoiceSession as Session
    from vori.work import Work

    check("a run-request note has a one-line stub naming the task",
          Work.run_request_stub(NOTE) == 'you pressed Run on "T8 Desk auto-merge at harvest"',
          Work.run_request_stub(NOTE))
    check("any other text has no stub", Work.run_request_stub("[attached a.txt]") == "")

    from vori import ui

    spoken: list[str] = []
    logged: list[str] = []
    events: list[tuple[str, str]] = []

    def make():
        s = Session.__new__(Session)
        s.ui = type("U", (), {
            "speaker": lambda self, who, text, typed=False: spoken.append(text),
            "event": lambda self, kind, text, *a, **k: events.append((kind, text)),
        })()
        s._leave_landing = lambda: None
        s._log = lambda t: logged.append(t)
        s._on_keystroke = lambda: None
        s._note_reply_owed = lambda: None
        s._typed_lock = threading.Lock()
        s._typed_pending = 0
        s._typed_q = queue.Queue()
        s.bridge = object()
        return s

    s = make()
    ok, _ = Session._deliver_work_note(s, NOTE)
    check("delivered", ok)
    check("the conversation shows nothing for it — not even a stub", spoken == [], spoken)
    check("the log does not record it as something the user said",
          all("**you**" not in x for x in logged), logged)
    check("the machine feed gets the one-line record",
          events == [(ui.KIND_NOTICE, '   ⌁ you pressed Run on "T8 Desk auto-merge at harvest"')],
          events)
    check("the model still receives the full brief", s._typed_q.get_nowait() == NOTE)

    spoken.clear(); events.clear()
    s._on_typed_line("hello there")
    check("what the user types still shows as their turn", spoken == ["hello there"], spoken)
    check("…and is not a machine note", events == [])

    spoken.clear(); events.clear()
    s._on_typed_line("[file attached from the browser: a.txt — saved at /x]",
                     preempt=False, machine="")
    check("an attachment note is not shown in the conversation either",
          spoken == [], spoken)
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
