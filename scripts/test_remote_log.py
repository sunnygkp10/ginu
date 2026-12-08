#!/usr/bin/env python3
"""The remote log records what happened and never records the credential.

Cause 8 of `docs/remote-instability-diagnosis.md`: `vori/remote/` wrote
nothing durable, so two investigations a month apart both had to infer what
happened from code paths. `vori/remote/log.py` closes that, and this file
holds the two things that have to stay true about it:

  1. THE CREDENTIAL NEVER LANDS. `remote-build-plan.md` ruling 3 is stricter
     than the spec asked — "the pairing token must never reach any log file"
     — and it still stands. The guard is at the choke point, in `log.event`,
     not in every caller's memory, so a call site added next month inherits
     it. Asserted both ways: the runtime redaction, and a source scan of
     every real call site in the package.
  2. IT RECORDS SOMETHING WORTH READING. A log that is safe and empty solves
     nothing; the whole point is that the next drop is answerable in ten
     minutes instead of a day.

Run:  python scripts/test_remote_log.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.remote import log as rlog  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> None:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")


TOKEN = "kQ7pZ2mXsecrettoken9vAr4bN6tY1wE"
PASSCODE = "042719"


def main() -> int:
    print(f"\n{BOLD}the remote log (cause 8){OFF}\n")

    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "remote-log.jsonl")
        was_path, was_on = CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG
        CFG.REMOTE_LOG_PATH = path
        CFG.REMOTE_LOG = True
        os.environ["VORI_REMOTE_LOG_PATH"] = path   # not the scripts sibling
        try:
            rlog.event("lifecycle", state="waiting", was="off", reason="")
            rlog.event("peer_state", state="disconnected")
            rlog.event("adopt", to="remote", was="local")
            # Every forbidden name, passed on purpose, the way a careless
            # future call site would pass it.
            rlog.event(
                "open", duration_s=1800,
                token=TOKEN, passcode=PASSCODE, credential=TOKEN,
                secret=TOKEN, authorization=f"Bearer {TOKEN}",
                sdp="v=0\r\no=- 4611731400430051336 2 IN IP4 127.0.0.1",
                url=f"https://remote.vori.dev/r/{TOKEN}")

            raw = Path(path).read_text()
            rows = rlog.read(path)

            check(TOKEN not in raw,
                  "the pairing token is nowhere in the file",
                  "THE PAIRING TOKEN REACHED THE LOG — ruling 3 is broken")
            check(PASSCODE not in raw,
                  "the passcode is nowhere in the file",
                  "the passcode reached the log")
            check("Bearer" not in raw and "v=0" not in raw,
                  "no bearer header and no SDP body either",
                  f"a forbidden body landed: {raw!r}")
            check(all(k not in row for row in rows
                      for k in ("token", "passcode", "credential", "secret",
                                "authorization", "sdp", "url")),
                  "...and none of those keys survive into a row at all",
                  f"a forbidden key survived: {rows!r}")

            # ...while the row it belonged to is still USEFUL.
            opened = [r for r in rows if r["event"] == "open"]
            check(len(opened) == 1 and opened[0].get("duration_s") == 1800,
                  "the safe fields on the same row came through intact",
                  f"the open row lost its duration: {opened!r}")
            check([r["event"] for r in rows]
                  == ["lifecycle", "peer_state", "adopt", "open"],
                  "the four events are in the order they happened",
                  f"rows out of order: {[r['event'] for r in rows]}")
            check(all(isinstance(r.get("ts"), float) for r in rows),
                  "every row carries a timestamp — the point of the exercise",
                  "a row has no usable ts")

            # Incognito means incognito (state/16), same as every other log.
            before = len(rlog.read(path))
            was_incognito = CFG.INCOGNITO
            CFG.INCOGNITO = True
            try:
                rlog.event("adopt", to="remote", was="local")
            finally:
                CFG.INCOGNITO = was_incognito
            check(len(rlog.read(path)) == before,
                  "incognito writes nothing",
                  "a row was written during an incognito session")

            # Bookkeeping must never be the second thing that fails during a
            # connection that is already failing.
            CFG.REMOTE_LOG_PATH = "/proc/definitely/not/writable/x.jsonl"
            os.environ["VORI_REMOTE_LOG_PATH"] = CFG.REMOTE_LOG_PATH
            raised = False
            try:
                rlog.event("peer_closed", was_live=True)
            except Exception:
                raised = True
            check(not raised,
                  "an unwritable path is swallowed, never raised at a caller",
                  "log.event raised — a drop would now take the caller with it")
        finally:
            CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG = was_path, was_on
            os.environ.pop("VORI_REMOTE_LOG_PATH", None)

    # -- the static half: no call site anywhere hands it a credential --------
    print()
    forbidden = re.compile(
        r"\b(token|passcode|credential|secret|password|sdp)\s*=", re.I)
    offenders: list[str] = []
    for src in sorted(Path("vori/remote").glob("*.py")):
        text = src.read_text()
        for match in re.finditer(r"log\.event\((.*?)\)", text, re.S):
            if forbidden.search(match.group(1)):
                offenders.append(f"{src}: {match.group(0)[:80]}")
    # session.py calls it too — the adopt/revert rows.
    text = Path("vori/session.py").read_text()
    for match in re.finditer(r"remote_log\.event\((.*?)\)", text, re.S):
        if forbidden.search(match.group(1)):
            offenders.append(f"vori/session.py: {match.group(0)[:80]}")
    check(not offenders,
          "no call site in the package passes a credential-shaped field",
          f"a call site names a credential: {offenders}")

    # And the file that HOLDS the token still has no way to write one. Its
    # own docstring offers that as the simplest possible proof the credential
    # cannot leak into a log, so the proof is asserted rather than trusted:
    # nothing it imports can reach a file, a socket or stdout.
    import ast
    tree = ast.parse(Path("vori/remote/lifecycle.py").read_text())
    imported = {
        (node.module or "").split(".")[0] if isinstance(node, ast.ImportFrom)
        else node.names[0].name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
    }
    check(imported <= {"__future__", "enum", "secrets", "dataclasses",
                       "typing"},
          "lifecycle.py — which holds the credential — imports nothing that "
          "can reach a file, which is its own proof",
          f"lifecycle.py gained a way to write to disk: {sorted(imported)}")

    print(f"\n{BOLD}summary{OFF}")
    if _fails:
        print()
        for f in _fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the remote layer writes down what happened, and never "
          f"what unlocks it{OFF}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
