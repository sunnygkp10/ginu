"""Review leases: while you and vori talk about a file, nobody rewrites it.

The lock has an owner — the review session — and the semantics the spec
locked in (§6.3): holder writes, everyone else is refused with a readable
sentence; granularity is the whole file; the lease id is unguessable and
NEVER placed in prompt text (a confused agent would invent one) — it
travels to the holder's own subprocesses as an environment variable, like
a session token. Leases expire (ruling R9: 30 minutes idle) and expiry is
announced — leases must not leak.

The same table keeps VS Code chat tabs apart (vscode design §4.3, T15),
as a second instance with its own clock. A tab is a holder with a
*standing* lease id (`register`): minted once per tab process, carried in
its env, and still its own after its paths drop. Each file it writes is
`claim`ed — never from another holder — and `pin`ned for as long as a turn
is open, so the 10-minute clock starts when the turn ends, not when the
file was first written. `deny_reason` lets the owner name the holder in
the sentence the blocked agent reads.

Enforcement is a Claude Code PreToolUse hook (state/42; the state/40 spike
proved deny holds for Write AND Edit on this CLI) asking this table over
localhost. Configuration, not a security boundary — fine for a cooperative
tool, stated once here and not re-litigated.
"""

from __future__ import annotations

import os
import secrets
import threading

from .. import clock

REVIEW_TIMEOUT_S = 30 * 60      # ruling R9

# The deny reason the blocked agent reads — spec §6.4's exact sentence.
DENY_REASON = "This file is under review — work on something else."


class LeaseTable:
    def __init__(self, on_expire=None, timeout_s: float = REVIEW_TIMEOUT_S,
                 deny_reason=None):
        self._lock = threading.Lock()
        # session_id -> {"lease_id", "paths": set[str], "touched": mono}
        self._sessions: dict[str, dict] = {}
        # Standing lease ids (`register`): lease id -> session id. Outlives
        # the entry, so a holder whose paths expired is still known as the
        # caller it is.
        self._standing: dict[str, str] = {}
        self._on_expire = on_expire or (lambda session_id, paths: None)
        self._timeout_s = timeout_s
        # Sessions whose lease never expires right now (a tab mid-turn).
        # Kept apart from the entry so a pin taken before the first claim
        # still holds when that claim makes the entry.
        self._pinned: set[str] = set()
        # (holder session id, caller session id or None) -> the sentence.
        self._deny_reason = deny_reason or (lambda holder, caller: DENY_REASON)

    @staticmethod
    def _norm(path: str) -> str:
        return os.path.realpath(os.path.expanduser(path))

    def acquire(self, session_id: str, paths: list[str]) -> str:
        """One review session, multiple files (§6.8) — one lease id."""
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                entry = {"lease_id": secrets.token_urlsafe(16),
                         "paths": set(), "touched": clock.now()}
                self._sessions[session_id] = entry
            entry["paths"] |= {self._norm(p) for p in paths}
            entry["touched"] = clock.now()
            return entry["lease_id"]

    def register(self, session_id: str) -> str:
        """A holder with a standing lease id (a VS Code tab): minted once,
        kept across releases, so the id in its process env stays good."""
        with self._lock:
            for lid, sid in self._standing.items():
                if sid == session_id:
                    return lid
            lid = secrets.token_urlsafe(16)
            self._standing[lid] = session_id
            return lid

    def unregister(self, session_id: str) -> list[str]:
        with self._lock:
            for lid in [k for k, v in self._standing.items() if v == session_id]:
                del self._standing[lid]
            self._pinned.discard(session_id)
            entry = self._sessions.pop(session_id, None)
            return sorted(entry["paths"]) if entry else []

    def claim(self, session_id: str, path: str) -> bool:
        """Add `path` to a registered holder's lease unless someone else
        holds it. True when the holder has it afterwards."""
        norm = self._norm(path)
        with self._lock:
            gone = self._expire_locked()
            ok = self._claim_locked(session_id, norm)
        self._notify(gone)
        return ok

    def _claim_locked(self, session_id: str, norm: str) -> bool:
        lid = next((k for k, v in self._standing.items()
                    if v == session_id), None)
        if lid is None:
            return False
        for sid, entry in self._sessions.items():
            if sid != session_id and norm in entry["paths"]:
                return False
        entry = self._sessions.get(session_id)
        if entry is None:
            entry = {"lease_id": lid, "paths": set(),
                     "touched": clock.now()}
            self._sessions[session_id] = entry
        entry["paths"].add(norm)
        entry["touched"] = clock.now()
        return True

    def pin(self, session_id: str, pinned: bool) -> None:
        """A pinned lease never expires; unpinning starts its clock now."""
        with self._lock:
            if pinned:
                self._pinned.add(session_id)
            else:
                self._pinned.discard(session_id)
            entry = self._sessions.get(session_id)
            if entry is not None:
                entry["touched"] = clock.now()

    def release(self, session_id: str) -> list[str]:
        with self._lock:
            entry = self._sessions.pop(session_id, None)
            return sorted(entry["paths"]) if entry else []

    def touch(self, session_id: str) -> None:
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is not None:
                entry["touched"] = clock.now()

    def check(self, path: str, lease_id: str = "") -> tuple[bool, str]:
        """May the caller holding `lease_id` (possibly none) write `path`?

        Called by the hook per Write/Edit. Expiry is enforced lazily here
        AND by the sweep — whichever notices first.
        """
        norm = self._norm(path)
        holder = caller = None
        with self._lock:
            gone = self._expire_locked()
            for sid, entry in self._sessions.items():
                if norm in entry["paths"]:
                    if lease_id and lease_id == entry["lease_id"]:
                        entry["touched"] = clock.now()
                    else:
                        holder = sid
                        caller = (self._standing.get(lease_id)
                                  if lease_id else None)
                    break
        self._notify(gone)
        if holder is None:
            return True, ""
        try:
            return False, self._deny_reason(holder, caller)
        except Exception:
            return False, DENY_REASON

    def sweep(self) -> list[tuple[str, list[str]]]:
        """Expire idle sessions; returns what expired so the caller can say
        so out loud. Run periodically by the owner."""
        with self._lock:
            gone = self._expire_locked()
        self._notify(gone)
        return gone

    def _expire_locked(self) -> list[tuple[str, list[str]]]:
        now = clock.now()
        gone = []
        for sid, entry in list(self._sessions.items()):
            if (sid not in self._pinned
                    and now - entry["touched"] > self._timeout_s):
                gone.append((sid, sorted(entry["paths"])))
                del self._sessions[sid]
        return gone

    def _notify(self, gone: list[tuple[str, list[str]]]) -> None:
        """Expiry callbacks, always OUTSIDE the lock: a listener that comes
        back into the table (a tab's next turn pins its lease) must not
        deadlock on it."""
        for sid, paths in gone:
            try:
                self._on_expire(sid, paths)
            except Exception:
                pass

    def visible(self) -> dict[str, list[str]]:
        """What is locked, by session — the slice's view. No lease ids."""
        with self._lock:
            gone = self._expire_locked()
            view = {sid: sorted(e["paths"])
                    for sid, e in self._sessions.items()}
        self._notify(gone)
        return view

    def lease_id_for(self, session_id: str) -> str | None:
        """For the holder's own env injection ONLY — never prompt text."""
        with self._lock:
            entry = self._sessions.get(session_id)
            return entry["lease_id"] if entry else None
