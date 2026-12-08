"""Validate-on-restore: trust nothing, report honestly.

Two frames of reference (spec §2.7): vori's ground truth is the OS — a
restored agent has a PID now, so we ask the kernel, never infer. A pending
permission ask can NEVER be restored (its request id belonged to a dead
pipe), only reported as died. Attention items with no expiry are carried
over for re-announcement; everything expiring is dropped explicitly.

The product is a RestoreReport of facts — counts and lists, no prose. The
session turns it into one honest spoken line (state/15); this module never
speaks and never writes slices (writers own their slices; the registry
remains the agents' source of truth on disk).
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from ..config import CFG


def pid_alive(pid: int) -> bool:
    """Does this pid still name a live process? Signal 0 probes without
    sending anything real. The one liveness check in the codebase — the
    worker pool's reconciliation pass imports it from here rather than
    growing a second copy that can drift."""
    if not pid or pid < 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True      # exists, not ours — alive as far as truth goes
    except Exception:
        return False


_pid_alive = pid_alive      # the name this module was written with


@dataclass
class RestoreReport:
    found: bool = False                     # was there any prior state at all
    prior_session_started: float = 0.0
    agents_running: list = field(default_factory=list)   # labels, OS-confirmed
    agents_dead: list = field(default_factory=list)      # labels
    asks_died: list = field(default_factory=list)        # {agent, obj}
    carried_items: list = field(default_factory=list)    # attention entries
    dropped_items: int = 0
    notes: list = field(default_factory=list)

    @property
    def has_news(self) -> bool:
        return bool(self.agents_dead or self.agents_running
                    or self.asks_died or self.carried_items)


def _load(directory: str, name: str) -> dict | None:
    try:
        with open(os.path.join(directory, f"{name}.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except Exception:
        return None      # corrupt restores to nothing, never to an error


def restore(directory: str | None = None) -> RestoreReport:
    d = os.path.expanduser(directory or CFG.STATE_DIR)
    report = RestoreReport()
    manifest = _load(d, "manifest")
    if manifest is None:
        return report
    report.found = True
    report.prior_session_started = float(
        manifest.get("session_started_at", 0.0) or 0.0)

    agents = _load(d, "agents") or {}
    open_states = {"spawned", "running", "blocked"}
    for label, rec in (agents.get("agents") or {}).items():
        if rec.get("status") in open_states:
            if _pid_alive(int(rec.get("pid") or 0)):
                report.agents_running.append(label)
            else:
                report.agents_dead.append(label)

    perms = _load(d, "permissions") or {}
    for ask in perms.get("pending") or []:
        # mechanically unrestorable — the request id died with the pipe
        report.asks_died.append({"agent": ask.get("agent", ""),
                                 "obj": ask.get("obj", "")})

    attention = _load(d, "attention") or {}
    now = time.time()
    for item in attention.get("queue") or []:
        expires = item.get("expires_at")
        if expires is None:
            report.carried_items.append(item)
        elif expires <= now:
            report.dropped_items += 1
        else:
            # still alive by wall clock, but its context (the conversation it
            # interrupted) is gone; carry only open loops, drop the rest —
            # explicitly counted, never silently forgotten
            report.dropped_items += 1
    if report.dropped_items:
        report.notes.append(
            f"{report.dropped_items} queued line(s) from the previous "
            "session were dropped (expired or context gone)")
    return report
