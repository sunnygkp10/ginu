"""One append-only line per remote lifecycle event, so the next failure is
evidence instead of inference.
Cause 8 of `docs/remote-instability-diagnosis.md`: the remote layer wrote
nothing durable at all. `grep -rn "log\\|jsonl\\|logger" vori/remote/*.py`
returned only prose, there was no file handle anywhere in the package, and
`remote` appeared in none of the other logs. So every connect, drop and
adopt demo is unrecoverable, and the analysis of it
had to be read out of code paths rather than out of what happened. That
was the SECOND investigation to hit the same wall — `remotedbg` had already
written in its handover "I cannot prove whether `adopt_transport` returned True."

The silence was not an oversight. It came from `remote-build-plan.md`
ruling 3 — *the pairing token must never reach any log file* — taken to
its strictest possible form. The ruling stands, and this file does not
weaken it. What it rejects is the generalisation drawn from it, that a
module holding a credential may therefore record nothing. There is a wide
safe middle: connect, drop, adopt, revert, poll failures, ICE state,
timestamps. None of that is a credential.

`lifecycle.py` still has no file handle, deliberately — it is the object
that HOLDS the token, and its own docstring offers that as the simplest
possible proof the token cannot leak into a log. Everything here is
written by its callers, about it.

THE REDACTION IS AT THE CHOKE POINT, not in the callers' discipline. Any
field whose name is in `_FORBIDDEN` is dropped before the row is
serialised, whatever a caller passes and whoever adds the next call site.
A guard that lives in one function stays true; a guard that lives in a
rule everyone must remember does not. `scripts/test_remote_log.py`
asserts both the runtime redaction and the absence of any credential
attribute at the call sites.

Never raises. Bookkeeping must not be the second thing that fails during
a connection that is already failing.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time

_lock = threading.Lock()

# Never written, at any nesting, no matter which caller asks. `sdp` and the
# offer/answer bodies are here not because they are secrets but because they
# are enormous and would make the file unreadable — the same practical reason
# `text` is truncated below.
_FORBIDDEN = frozenset({
    "token", "passcode", "credential", "secret", "password", "auth",
    "authorization", "bearer", "sdp", "offer", "answer", "url", "base_url",
})

_MAX_VALUE = 200


def _path() -> str:
    """The live log, or a sibling for anything launched out of `scripts/`.
    Same rule the drop log settled on: a test that drives a controller
    produces real rows, but they are not the user's session, and mixing them into
    the file the next investigation reads is how a log stops being trusted.
    """
    from ..config import CFG

    path = os.path.expanduser(CFG.REMOTE_LOG_PATH)
    if os.environ.get("VORI_REMOTE_LOG_PATH"):
        return path             # named on purpose; nobody second-guesses it
    try:
        argv0 = os.path.abspath(sys.argv[0] or "")
    except Exception:
        return path
    if os.path.basename(os.path.dirname(argv0)) != "scripts":
        return path
    root, ext = os.path.splitext(path)
    return f"{root}.scripts{ext}"


def _clean(value):
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, (int, bool)) or value is None:
        return value
    text = str(value)
    return text if len(text) <= _MAX_VALUE else text[:_MAX_VALUE] + "…"


def event(what: str, **fields) -> None:
    """One row. `what` is the event name — `peer_state`, `drop`, `adopt`,
    `revert`, `poll_failed`, `lifecycle` — and the fields are whatever that
    event knows, minus anything `_FORBIDDEN` names."""
    from ..config import CFG

    if CFG.INCOGNITO or not CFG.REMOTE_LOG:
        return
    row = {"ts": round(time.time(), 3), "event": what}
    for key, value in fields.items():
        if key.lower() in _FORBIDDEN:
            continue
        row[key] = _clean(value)
    try:
        path = _path()
        with _lock:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, mode=0o700, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass


def read(path: str | None = None) -> list[dict]:
    """Every row — for diagnosis and for tests. A corrupt line hides only
    itself, the same rule the task log and the registry follow."""
    out: list[dict] = []
    try:
        with open(os.path.expanduser(path or _path()), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out
