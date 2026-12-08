"""An engine's login expired: hold its work, say so once, retry when it's back.
When the Claude CLI is logged out, every lane Ginu spawns dies with
`Failed to authenticate. API Error: 403 Attention Required! | Cloudflare` —
the CLI's token is rejected at the edge, so the 403 is a Cloudflare page, not a
permission problem. Ginu used to file each death as an ordinary task failure
with that raw string, so it read as a Cloudflare outage and three lanes
(animpage, animpage2, verify2) each reported it separately.

**Per engine, and a table.** `ROWS` holds one `LoginRow` per engine: the
phrases that mean "the credential, not the work, was refused" and the words to
say. Claude is the only row today; adding Codex is a row, not new code.

**What the table matches** — real strings, nothing guessed:
- `Failed to authenticate. API Error: 403 Attention Required! | Cloudflare`
  (animpage/animpage2/verify2 task records)
- `Failed to authenticate: OAuth session expired and could not be refreshed`
  (Windows machine feed, task record `authexpired`)
- the CLI's own 401 body (`authentication_error`, `authentication_failed`,
  `Invalid authentication credentials`) and its sign-in prompts
  (`Not logged in`, `Please run /login`, `OAuth token has expired`).

A bare `403` or `401` is NOT enough: a 403 is also "this plan has no access to
that model" (`engine_errors._HTTP_STATUS_KIND`), which is not fixed by logging
in. The status counts only with an auth word beside it, or the Cloudflare
challenge page that Claude's login failure produces.

**One hold per engine.** The first login failure for an engine flips it to
held and returns `True` from `note_failure` — that caller speaks. Every later
failure for the same engine only records the label. While held, `WorkerPool`
queues spawns for that engine rather than starting them; running lanes are
never touched.

**Retry.** `probe()` asks the engine the cheapest honest question (`claude -p`)
with a hard timeout. `release()` hands back the held and the failed-for-login
labels so the pool can start them again. A probe that cannot tell (timeout,
missing binary) answers `None` — the explicit `taskctl login retry` goes ahead
on that, the automatic check does not.

State is one small JSON file, written atomically, so a quit does not forget
the hold.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

PROBE_TIMEOUT_S = 30.0
#: The automatic check while held: not more often than this (each is one real
#: API call), and not forever.
AUTO_PROBE_EVERY_S = 300.0
TICK_S = 30.0


@dataclass(frozen=True)
class LoginRow:
    platform: str
    label: str                      # as spoken: "Claude"
    #: lower-case substrings that, on their own, mean the login is the problem
    phrases: tuple[str, ...]
    #: an HTTP status only counts beside one of these
    status_context: tuple[str, ...]
    #: what to tell the user to type, in words
    login_words: str
    #: argv for the cheap "am I logged in" question; first element resolved
    #: through cli_discovery at call time
    probe_args: tuple[str, ...] = ()


ROWS: dict[str, LoginRow] = {
    "claude": LoginRow(
        platform="claude",
        label="Claude",
        phrases=(
            "failed to authenticate",
            "not logged in",
            "please run /login",
            "run /login",
            "oauth token has expired",
            "oauth session expired",
            "token has expired",
            "invalid authentication credentials",
            "authentication_error",
            "authentication_failed",
            "invalid api key",
        ),
        status_context=("cloudflare", "attention required", "authenticat",
                        "unauthorized", "login", "log in", "credential",
                        "oauth", "token"),
        login_words="run claude and log in",
        probe_args=("-p", "Reply with the single word ok."),
    ),
}

_STATUS_RE = re.compile(r"\b(401|403)\b")


def row_for(platform: str) -> LoginRow | None:
    return ROWS.get((platform or "").lower())


def is_login_failure(platform: str, *texts: str, http_status: int | None = None,
                     auth_flag: bool = False) -> bool:
    """Did this engine refuse the credential rather than the work?

    `auth_flag` is the bridge's structured signal (`Turn.auth_failed`, set from
    the CLI's own 401 event) and wins on its own. Otherwise the prose in
    `texts` is matched against the platform's row. Unknown platforms are never
    a login failure. Never raises.
    """
    row = row_for(platform)
    if row is None:
        return False
    try:
        if auth_flag:
            return True
        blob = " ".join(t for t in texts if t).lower()
        if any(p in blob for p in row.phrases):
            return True
        has_status = http_status in (401, 403) or bool(_STATUS_RE.search(blob))
        if has_status and any(c in blob for c in row.status_context):
            return True
        return False
    except Exception:       # noqa: BLE001 — a classifier on the failure path
        return False


def message(platform: str) -> str:
    """The one plain line for the user. Voice-safe: no raw error, no path."""
    row = row_for(platform)
    if row is None:
        return f"{platform or 'The engine'} is logged out — log in again, then say retry."
    return f"{row.label} is logged out — {row.login_words}, then say retry."


# -- probing --------------------------------------------------------------------

#: True = logged in, False = definitely logged out, None = couldn't tell.
def probe(platform: str, *, timeout: float = PROBE_TIMEOUT_S,
          run: Callable[..., "subprocess.CompletedProcess"] | None = None) -> bool | None:
    row = row_for(platform)
    if row is None or not row.probe_args:
        return None
    try:
        from . import cli_discovery
        binary = cli_discovery.resolve_binary(
            cli_discovery._binary(platform)) or cli_discovery._binary(platform)
        runner = run or subprocess.run
        proc = runner([binary, *row.probe_args], stdin=subprocess.DEVNULL,
                      capture_output=True, text=True, timeout=timeout,
                      cwd=tempfile.gettempdir())
        out = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        if is_login_failure(platform, out):
            return False
        return True if proc.returncode == 0 else None
    except Exception:       # noqa: BLE001 — timeout, missing binary, anything
        return None


# -- the hold -------------------------------------------------------------------

@dataclass
class Hold:
    since: float
    held: list = field(default_factory=list)      # queued, never started
    failed: list = field(default_factory=list)    # died on the login
    last_probe: float = 0.0


class LoginWatch:
    def __init__(self, path: str | None = None, *,
                 clock: Callable[[], float] = time.time,
                 probe: Callable[[str], bool | None] | None = None,
                 on_back: Callable[[str], None] | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self.path = path
        self._clock = clock
        self._probe = probe or probe_default
        self._on_back = on_back
        self._log = log or (lambda m: None)
        self._lock = threading.RLock()
        self.holds: dict[str, Hold] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._load()

    # state ---------------------------------------------------------------

    def held(self, platform: str) -> bool:
        with self._lock:
            return (platform or "").lower() in self.holds

    def note_failure(self, platform: str, label: str) -> bool:
        """Record a lane that died on the login. True only for the first
        failure of an engine — the caller that gets True speaks."""
        platform = (platform or "").lower()
        with self._lock:
            first = platform not in self.holds
            h = self.holds.setdefault(platform, Hold(since=self._clock()))
            if label and label not in h.failed:
                h.failed.append(label)
            self._save()
        if first:
            self._log(f"{platform} login lost — holding spawns")
        return first

    def hold_spawn(self, platform: str, label: str) -> None:
        platform = (platform or "").lower()
        with self._lock:
            h = self.holds.get(platform)
            if h is not None and label not in h.held:
                h.held.append(label)
                self._save()

    def forget(self, platform: str, label: str) -> None:
        """A lane left the hold by another door (cancelled, started by hand)."""
        with self._lock:
            h = self.holds.get((platform or "").lower())
            if h is None:
                return
            for lst in (h.held, h.failed):
                if label in lst:
                    lst.remove(label)
            self._save()

    def release(self, platform: str) -> tuple[list[str], list[str]]:
        """Lift the hold. Returns (held, failed-for-login) labels to restart."""
        with self._lock:
            h = self.holds.pop((platform or "").lower(), None)
            self._save()
        return (list(h.held), list(h.failed)) if h else ([], [])

    def status(self) -> dict:
        with self._lock:
            return {p: {"since": h.since, "held": list(h.held),
                        "failed": list(h.failed)} for p, h in self.holds.items()}

    # automatic check -----------------------------------------------------

    def tick(self) -> list[str]:
        """Probe each held engine (rate-limited). Engines found logged in are
        passed to `on_back`, which does the restart. Returns those platforms."""
        now = self._clock()
        due = []
        with self._lock:
            for p, h in self.holds.items():
                if now - h.last_probe >= AUTO_PROBE_EVERY_S:
                    h.last_probe = now
                    due.append(p)
            if due:
                self._save()
        back = []
        for p in due:
            try:
                ok = self._probe(p)
            except Exception:       # noqa: BLE001
                ok = None
            if ok is True:
                back.append(p)
                if self._on_back:
                    try:
                        self._on_back(p)
                    except Exception as e:      # noqa: BLE001
                        self._log(f"on_back raised {type(e).__name__}: {e}")
        return back

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="loginwatch",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:      # noqa: BLE001
                self._log(f"tick raised {type(e).__name__}: {e}")
            self._stop.wait(TICK_S)

    # persistence ---------------------------------------------------------

    def _save(self) -> None:
        if not self.path:
            return
        try:
            data = {p: {"since": h.since, "held": h.held, "failed": h.failed,
                        "last_probe": h.last_probe} for p, h in self.holds.items()}
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)
        except OSError as e:
            self._log(f"could not save: {e}")

    def _load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            for p, d in data.items():
                self.holds[p] = Hold(since=float(d.get("since", 0)),
                                     held=list(d.get("held", [])),
                                     failed=list(d.get("failed", [])),
                                     last_probe=float(d.get("last_probe", 0)))
        except (OSError, ValueError, AttributeError):
            self.holds = {}


def probe_default(platform: str) -> bool | None:
    return probe(platform)


# -- the one watch a session owns -------------------------------------------------

_current: LoginWatch | None = None


def current() -> LoginWatch | None:
    return _current


def install(watch: LoginWatch | None) -> None:
    global _current
    _current = watch
