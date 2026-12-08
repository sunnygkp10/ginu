#!/usr/bin/env python3
"""The Stop hook: the second line behind `_judge_turn`'s yield check.

Can a lane know it is about to be killed?
There was no signal of any kind, and no place to put one.
This is the place: vori already writes a `--settings` file for every worker
CLI, and a `Stop` entry in it is the only mechanism that reaches a lane
BEFORE the harness sees its `result`.

It is defence in depth and nothing more, so most of this suite is about the
ways it must FAIL OPEN. A hook that blocks on a guess strands a worker that
had genuinely finished; a hook that lets a turn end costs one round-trip,
because `_judge_turn` catches the same thing a second later.

Run:  python scripts/test_finish_hook.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.state import finish_hook

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def transcript(*messages) -> str:
    """A CLI transcript, as the hook is handed one: JSONL, newest last."""
    path = os.path.join(tempfile.mkdtemp(), "transcript.jsonl")
    with open(path, "w") as f:
        f.write(json.dumps({"type": "user", "message": {
            "role": "user", "content": "your brief"}}) + "\n")
        for m in messages:
            f.write(json.dumps(m) + "\n")
    return path


def assistant(text) -> dict:
    content = text if isinstance(text, list) else [{"type": "text",
                                                    "text": text}]
    return {"type": "assistant", "message": {"role": "assistant",
                                             "content": content}}


def _git(*argv, cwd):
    subprocess.run(["git", "-C", cwd, *argv], capture_output=True, text=True)


def repo(dirty: bool) -> str:
    d = tempfile.mkdtemp()
    _git("init", "-q", "-b", "main", cwd=d)
    _git("config", "user.email", "t@example.com", cwd=d)
    _git("config", "user.name", "T", cwd=d)
    with open(os.path.join(d, "a.py"), "w") as f:
        f.write("one\n")
    _git("add", "-A", cwd=d)
    _git("commit", "-q", "-m", "init", cwd=d)
    if dirty:
        with open(os.path.join(d, "b.py"), "w") as f:
            f.write("uncommitted\n")
    return d


print("\n  a turn ending mid-wait is blocked, with the fact it is missing\n")

clean = repo(dirty=False)
r = finish_hook.verdict({
    "transcript_path": transcript(assistant(
        "Waiting for the offline test suite to finish (monitored in the "
        "background) before committing.")),
    "cwd": clean,
})
check("`nightwatcher`'s real last words are blocked", bool(r), True)
check("...and told the one thing it did not know",
      "do not reach you in this harness" in r, True)
check("...and what to do instead", "foreground" in r, True)
check("...and the safe way to stop, if it is genuinely stuck",
      "question mark" in r, True)


print("\n  a finish line over a clean tree ends the turn\n")

check("a real handover is allowed through", finish_hook.verdict({
    "transcript_path": transcript(assistant(
        "Committed on task/nightwatcher.\n\nNEWS: the night watcher is in.")),
    "cwd": clean,
}), "")


print("\n  a finish line over a DIRTY tree is the harness's other lie\n")

dirty = repo(dirty=True)
r = finish_hook.verdict({
    "transcript_path": transcript(assistant("Done.\n\nNEWS: it is done.")),
    "cwd": dirty,
})
check("'done' over uncommitted files is blocked", bool(r), True)
check("...counting them, so the claim is checkable", "1 file(s)" in r, True)
check("...and asking for the worker's message, not the harness's",
      "strictly worse than yours" in r, True)


print("\n  every way it must fail OPEN\n")

# The loop guard. Without this, "no NEWS line" is a condition the model can
# fail to fix twice and the hook blocks forever.
check("a second stop in a row is allowed — one nudge, then the harness's "
      "counted cap takes over",
      finish_hook.verdict({
          "transcript_path": transcript(assistant("Still waiting.")),
          "cwd": clean, "stop_hook_active": True}), "")
check("no transcript path at all: allowed",
      finish_hook.verdict({"cwd": clean}), "")
check("a transcript that does not exist: allowed",
      finish_hook.verdict({"transcript_path": "/nope/nothing.jsonl",
                           "cwd": clean}), "")
check("a transcript with no assistant message: allowed",
      finish_hook.verdict({"transcript_path": transcript(), "cwd": clean}), "")
check("an empty payload: allowed", finish_hook.verdict({}), "")
# Not a repo — nothing to be dirty. The finish line is present, so allow;
# `dirty_count` returning -1 must never read as "files outstanding".
check("a finish line outside a git repo: allowed, not blocked on -1",
      finish_hook.verdict({
          "transcript_path": transcript(assistant("Done.\n\nNEWS: done.")),
          "cwd": tempfile.mkdtemp()}), "")
check("...which is what dirty_count says when it cannot tell",
      finish_hook.dirty_count(tempfile.mkdtemp()), -1)

# A half-flushed final line is normal at exactly the moment a Stop hook runs.
path = transcript(assistant("Done.\n\nNEWS: it is done."))
with open(path, "a") as f:
    f.write('{"type": "assistant", "message": {"role": "assis')
check("a truncated last line is skipped, not fatal",
      finish_hook.verdict({"transcript_path": path, "cwd": clean}), "")

# The last message is often a tool call with no words in it. The model's last
# WORDS are what carry the handover.
path = transcript(assistant("Committed.\n\nNEWS: it is done."),
                  assistant([{"type": "tool_use", "id": "t1", "name": "Bash",
                              "input": {"command": "git status"}}]))
check("a trailing tool-call block does not hide the handover behind it",
      finish_hook.verdict({"transcript_path": path, "cwd": clean}), "")


print("\n  the parser tolerates how a model actually writes the line\n")

for text, want_blocked in (("- news: it is done.", False),
                           ("> NEWS: it is done.", False),
                           ("**NEWS:** it is done.", False),
                           ("I'll write the NEWS: line after the suite.", True),
                           ("NEWS: ", True)):
    got = bool(finish_hook.verdict({
        "transcript_path": transcript(assistant(text)), "cwd": clean}))
    check(f"{text!r} blocked={want_blocked}", got, want_blocked)


print("\n  end to end: the hook is a script, run as a subprocess\n")

r = subprocess.run(
    [sys.executable, finish_hook.__file__],
    input=json.dumps({
        "transcript_path": transcript(assistant("Waiting on the suite.")),
        "cwd": clean}),
    capture_output=True, text=True, timeout=30)
check("it exits 0 even when blocking", r.returncode, 0)
check("...and prints the modern hook schema on stdout",
      json.loads(r.stdout)["decision"], "block")

r = subprocess.run(
    [sys.executable, finish_hook.__file__], input="not json at all",
    capture_output=True, text=True, timeout=30)
check("garbage on stdin exits 0 and says nothing",
      (r.returncode, r.stdout.strip()), (0, ""))


print("\n  it is wired into the settings file workers already spawn with\n")

# The session writes ONE `--settings` file (`_state_wire_review`); a Stop
# entry beside the existing PreToolUse one is the whole delivery mechanism.
src = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "vori", "session.py")).read()
check("session.py installs the Stop hook beside the lease hook",
      'hooks["Stop"]' in src and "finish_hook" in src, True)
# §7.5: the write used to be wrapped in a bare `except Exception: pass`,
# which meant a session could spawn every worker unguarded and say nothing.
check("...and a settings file that will not write is now said out loud",
      "worker hooks NOT installed" in src, True)


# The hook cannot import vori, so its copy of the NEWS parser is the one
# place in this change where the token has two readers. Pin them together:
# a drift here is a lane blocked over a line the harness would have accepted.
from vori import summarize                                        # noqa: E402
check("the hook's copied parser has not drifted from the summariser's",
      (finish_hook._NEWS_RE.pattern, finish_hook._NEWS_RE.flags),
      (summarize._NEWS_RE.pattern, summarize._NEWS_RE.flags))


print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
