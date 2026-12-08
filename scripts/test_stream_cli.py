#!/usr/bin/env python3
"""`taskctl work stream …` — the CLI door into the register.
This file exists because the door was DEAD. `VoiceSession._work_stream_verb`
has been in the tree since session-continuity step 5b, and the `work` parser
in `vori/taskctl.py` had no `stream` branch: every `work stream list` typed
at the CLI fell through to `{"ok": false, "error": "work wants list |
product | …"}`. `scripts/test_stream_verbs.py` calls the session method
directly and so never noticed, and `~/.vori/vault/streams/`
did not exist — no stream had ever been owned.

So what is pinned here is the PARSE, against a monkeypatched transport: what
payload each spoken form turns into, and which malformed forms refuse before
a socket is ever opened.

Run:  python scripts/test_stream_cli.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-stream-cli-")

from vori import taskctl  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


_sent: list[dict] = []
taskctl.request = lambda payload, *a, **k: (_sent.append(payload),
                                            {"ok": True})[1]


def run(*argv) -> dict | None:
    """The payload the CLI would send, or None when it refused first."""
    _sent.clear()
    taskctl.main(list(argv))
    return _sent[0] if _sent else None


print("\n\033[1mthe verb reaches the session at all\033[0m")
p = run("work", "stream", "list")
check("`work stream list` is no longer a usage error",
      (p or {}).get("verb"), "work")
check("...dispatched as the stream action", (p or {}).get("action"), "stream")
check("...with the sub", (p or {}).get("sub"), "list")

print("\n\033[1mnames read the way the user says them\033[0m")
p = run("work", "stream", "own", "beta sign-in")
check("a quoted name arrives whole", p.get("name"), "beta sign-in")
p = run("work", "stream", "own", "beta", "sign-in")
check("...and so does an unquoted one", p.get("name"), "beta sign-in")

print("\n\033[1mflags\033[0m")
p = run("work", "stream", "own", "beta sign-in",
        "--done-when", "the shipped app signs in against beta")
check("--done-when takes the words after it",
      p.get("done_when"), "the shipped app signs in against beta")
check("...without eating the name", p.get("name"), "beta sign-in")
p = run("work", "stream", "done", "old spike",
        "--why", "the spike it was for merged", "--judgement")
check("a text flag stops at the next flag",
      p.get("why"), "the spike it was for merged")
check("...so --judgement is still seen", p.get("judgement"), True)
check("...and it is not a text flag itself", "note" in p, False)
p = run("work", "stream", "list", "--all")
check("--all is a flag, not a name", (p.get("all"), p.get("name")), (True, ""))
p = run("work", "stream", "touch", "--note", "waiting on the redeploy")
check("touch with no name and a note keeps the name empty", p.get("name"), "")
check("...and carries the note", p.get("note"), "waiting on the redeploy")

print("\n\033[1mrefusals — before any socket is opened\033[0m")
check("an unknown sub refuses", run("work", "stream", "bogus"), None)
check("own with no name refuses", run("work", "stream", "own"), None)
check("show with no name refuses", run("work", "stream", "show"), None)
check("promote with no name refuses", run("work", "stream", "promote"), None)
check("an unknown flag refuses rather than being swallowed",
      run("work", "stream", "own", "x", "--every", "1d"), None)

print("\n\033[1mpark/done/touch with no name are ALLOWED — the active "
      "stream is the default\033[0m")
for sub in ("park", "done", "touch"):
    p = run("work", "stream", sub)
    check(f"`work stream {sub}` reaches the session",
          (p or {}).get("sub"), sub)
    check(f"...with an empty name, for it to resolve", p.get("name"), "")

print("\n\033[1mthe usage line names it\033[0m")
p = run("work", "nonsense-action")
check("an unknown work action refuses", p, None)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
