"""Waiting out a usage limit, and picking the work back up.

A person on a small plan hits the five-hour cap several times a day. Until
this existed, `engine_errors` classified that as RATE_LIMIT and spoke it,
and then nothing acted: the tasks that died on it stayed dead, and the main
conversation sat until somebody nudged it. The model cannot do this job (it
cannot run while limited), so it is the harness's.

**Per engine.** Claude, Codex and Gemini each have their own limit; a pause
is keyed by platform and never touches another engine's work.
**Two ways to know when.** What each CLI actually says is in
`docs/engine-usage-limits.md` (probed):

- a reset time is known (Claude's structured `rate_limit_event.resetsAt`, or
  the prose "resets 4:15pm (America/Denver)", or Codex's `resetsAt`): wake at
  that time plus `MARGIN_S`;
- it is not (Gemini states nothing; Claude's prose can be missing): probe
  every `PROBE_EVERY_S`, growing gently to `PROBE_CAP_S`, at most
  `MAX_PROBES` times. A probe is the cheapest honest question the engine
  offers (`probes.py`-style functions below); it never does real work.

Even a known time is checked with the probe before resuming when one exists:
a clock that disagrees with the server's costs one cheap call, where a blind
resume costs a task that dies again.

**Never loop-spend.** Resuming what hits the limit again within
`REHIT_WINDOW_S` is a re-hit, and the next wait doubles (`PROBE_EVERY_S * 2**n`,
capped at `REHIT_CAP_S`) instead of retrying at the parsed time. The count
survives a restart with the rest of the state.

**Survives a quit.** The pending wake lives in one JSON file, written
atomically on every change; a new `LimitWatcher` on the same path picks it up
and fires whatever came due while the app was closed.

**Degrades, never crashes.** Anything unknown (an unparseable time, a probe
that raises, a missing binary) falls back to the probe path and is logged
with the reason; nothing here raises into a turn.

The decision is separated from the mechanism the way `wakeup.py` does it:
`LimitWatcher.tick(now)` is pure given its injected clock, probe and
callbacks, so every path is driven from a test with no thread and no CLI.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Callable

from . import ui

MARGIN_S = 90.0              # past the stated reset, so a skewed clock still lands after it
PROBE_EVERY_S = 600.0        # "roughly every 10 minutes"
PROBE_GROWTH = 1.25          # each failed probe waits a little longer
PROBE_CAP_S = 3600.0         # ...never longer than this between probes
MAX_PROBES = 48              # then one last resume attempt rather than waiting forever
REHIT_WINDOW_S = 600.0       # limited again this soon after a resume = a re-hit
REHIT_CAP_S = 4 * 3600.0
TICK_S = 30.0

#: `rate_limit_info.status` values that mean the account may still work.
#: "allowed_warning" is a warning about nearing the cap, not the cap.
_STATUS_OK = ("allowed", "allowed_warning")

# The source of a wake time, in the words the log and the card use.
PARSED, STRUCTURED, PROBING, BACKOFF = "parsed", "structured", "probe", "backoff"


# -- reading a reset time ------------------------------------------------------

_CLOCK_RE = re.compile(
    r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?:\s*\(([A-Za-z_]+/[A-Za-z_+\-0-9/]+|UTC|GMT)\))?",
    re.IGNORECASE)
_RELATIVE_RE = re.compile(
    r"(?:resets?\s+(?:in|after)|(?:reset|retry)\s+(?:in|after)|in)\s+"
    r"((?:\d+\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?![a-z])\s*(?:and\s+)?)+)",
    re.IGNORECASE)
_UNIT_RE = re.compile(r"(\d+)\s*(h|m|s)", re.IGNORECASE)


def parse_reset(text: str, now: float | None = None) -> float | None:
    """Epoch seconds a limit message says it clears, or None.

    Handles the two spellings the three CLIs are known to use: a wall-clock
    time, optionally with an IANA zone ("resets 4:15pm (America/Denver)"; no
    zone means this machine's), and a duration ("quota will reset after
    1h20m30s", "resets in 2 hours 15 minutes"). A clock time already past
    today means tomorrow. Anything else is None, never a guess.
    """
    if not text:
        return None
    now = time.time() if now is None else now
    m = _CLOCK_RE.search(text)
    if m:
        hour, minute, ampm, zone = m.group(1), m.group(2), m.group(3), m.group(4)
        h, mi = int(hour), int(minute or 0)
        # "resets 3" alone is too thin to call a time; a bare number needs a
        # minute part or an am/pm to be one.
        if ampm is None and minute is None:
            m = None
        else:
            if ampm:
                if not 1 <= h <= 12:
                    return None
                h = h % 12 + (12 if ampm.lower() == "pm" else 0)
            if h > 23 or mi > 59:
                return None
            tz = None
            if zone:
                try:
                    from zoneinfo import ZoneInfo
                    tz = ZoneInfo(zone)
                except Exception:
                    tz = None       # unknown zone: this machine's, and said so in the log
            local = datetime.fromtimestamp(now, tz)
            when = local.replace(hour=h, minute=mi, second=0, microsecond=0)
            if when.timestamp() <= now:
                when += timedelta(days=1)
            return when.timestamp()
    m = _RELATIVE_RE.search(text)
    if m:
        secs = 0
        for n, unit in _UNIT_RE.findall(m.group(1)):
            secs += int(n) * {"h": 3600, "m": 60, "s": 1}[unit.lower()]
        return now + secs if secs else None
    return None


# -- the engines' own answers --------------------------------------------------

@dataclass(frozen=True)
class ProbeResult:
    """`clear` True: usable again. False: still limited. None: could not tell.
    `reset_at` is the engine's own epoch when it gave one."""
    clear: bool | None
    reset_at: float | None = None
    detail: str = ""


def reset_from_claude_event(info: dict | None) -> float | None:
    """`rate_limit_event.rate_limit_info` -> the epoch the CURRENT block ends.

    Only meaningful when the status is not "allowed": on an allowed turn
    `resetsAt` is just the next window boundary. A rejected turn names the
    window that rejected it in `rateLimitType`; fall back to the latest
    window that is fully used.
    """
    if not isinstance(info, dict):
        return None
    status = str(info.get("status") or "")
    if status in _STATUS_OK or not status:
        return None
    resets = info.get("resetsAt")
    if isinstance(resets, (int, float)) and resets > 0:
        return float(resets)
    best = None
    for w in (info.get("unifiedWindows") or {}).values():
        if isinstance(w, dict) and (w.get("utilization") or 0) >= 1.0:
            r = w.get("resetsAt")
            if isinstance(r, (int, float)):
                best = max(best or 0.0, float(r))
    return best


def parse_claude_probe(stdout: str) -> ProbeResult:
    """A tiny `claude -p --output-format stream-json --verbose` run."""
    info, errored, errtext = None, False, ""
    for line in (stdout or "").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "rate_limit_event":
            info = ev.get("rate_limit_info")
        elif ev.get("type") == "result" and ev.get("is_error"):
            errored, errtext = True, str(ev.get("result") or "")
    status = str((info or {}).get("status") or "")
    if status and status not in _STATUS_OK:
        return ProbeResult(False, reset_from_claude_event(info), f"status={status}")
    if errored:
        # An error that is not a limit says nothing about the limit; but the
        # prose may still be one.
        from . import engine_errors
        kind = engine_errors._classify_prose(errtext)
        if kind is engine_errors.ErrorKind.RATE_LIMIT:
            return ProbeResult(False, parse_reset(errtext), errtext[:200])
        return ProbeResult(None, None, f"probe errored: {errtext[:200]}")
    if status:
        return ProbeResult(True, None, f"status={status}")
    return ProbeResult(None, None, "no rate_limit_event and no result")


def parse_codex_rate_limits(result: dict | None) -> ProbeResult:
    """`account/rateLimits/read`'s `result`."""
    if not isinstance(result, dict):
        return ProbeResult(None, None, "no result")
    snap = result.get("rateLimits") or {}
    reached = snap.get("rateLimitReachedType")
    allowed = result.get("ordinaryUsageAllowed")
    if allowed is True and not reached:
        return ProbeResult(True, None, "ordinaryUsageAllowed")
    if allowed is False or reached:
        full = [w.get("resetsAt") for w in (snap.get("primary"), snap.get("secondary"))
                if isinstance(w, dict) and (w.get("usedPercent") or 0) >= 100
                and isinstance(w.get("resetsAt"), (int, float))]
        any_reset = [w.get("resetsAt") for w in (snap.get("primary"), snap.get("secondary"))
                     if isinstance(w, dict) and isinstance(w.get("resetsAt"), (int, float))]
        pick = min(full) if full else (min(any_reset) if any_reset else None)
        return ProbeResult(False, float(pick) if pick else None,
                           f"reached={reached} allowed={allowed}")
    return ProbeResult(None, None, "ordinaryUsageAllowed absent")


def parse_gemini_probe(stdout: str) -> ProbeResult:
    """A tiny `agy -p --output-format json` run."""
    try:
        d = json.loads((stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return ProbeResult(None, None, "unparseable output")
    d = d.get("result", d) if isinstance(d, dict) else {}
    status = str(d.get("status") or "")
    if status == "SUCCESS":
        return ProbeResult(True, None, "SUCCESS")
    text = " ".join(str(d.get(k) or "") for k in ("error", "response"))
    from . import engine_errors
    if engine_errors._classify_prose(text) is engine_errors.ErrorKind.RATE_LIMIT:
        return ProbeResult(False, parse_reset(text), text[:200])
    return ProbeResult(None, None, f"status={status or '?'} {text[:160]}")


def _run(argv: list[str], stdin: str = "", timeout: float = 60.0) -> str:
    from . import winproc
    proc = subprocess.run(argv, input=stdin, encoding="utf-8", errors="replace",
                          capture_output=True, timeout=timeout, cwd=_bare_dir(),
                          creationflags=winproc.creationflags())
    return proc.stdout or ""


def _bare_dir() -> str:
    from . import oneshot
    os.makedirs(oneshot.BARE_DIR, exist_ok=True)
    return oneshot.BARE_DIR


def default_probe(platform: str) -> ProbeResult:
    """The cheapest honest question each engine offers. Never raises."""
    try:
        from . import cli_discovery, models
        spec = models.REGISTRY.get(platform)
        binary = (cli_discovery.resolve_binary(spec.binary) or spec.binary) if spec else platform
        if platform == "codex":
            return _probe_codex(binary)
        if platform == "claude":
            out = _run([binary, "-p", "--model", "haiku", "--output-format", "stream-json",
                        "--verbose", "--no-session-persistence",
                        "--disallowed-tools", "Bash", "Read", "Write", "Edit"],
                       stdin="reply with the single word ok")
            return parse_claude_probe(out)
        if platform == "gemini":
            out = _run([binary, "-p", "reply with the single word ok",
                        "--output-format", "json"])
            return parse_gemini_probe(out)
        return ProbeResult(None, None, f"no probe for engine {platform!r}")
    except Exception as e:      # noqa: BLE001 — a probe must never take a turn down
        return ProbeResult(None, None, f"probe raised {type(e).__name__}: {e}")


def _probe_codex(binary: str) -> ProbeResult:
    """`account/rateLimits/read` over the app-server: free, no model call."""
    from . import winproc
    p = subprocess.Popen([binary, "app-server", "--listen", "stdio://"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, cwd=_bare_dir(),
                         creationflags=winproc.creationflags())
    done = threading.Timer(30.0, p.kill)
    done.start()
    try:
        def send(o):
            p.stdin.write(json.dumps(o) + "\n")
            p.stdin.flush()

        def read(i):
            for line in p.stdout:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("id") == i:
                    return d
            return None
        send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "limitwatch", "version": "0.1"},
            "capabilities": {"experimentalApi": True}}})
        read(1)
        send({"method": "initialized", "params": {}})
        send({"id": 2, "method": "account/rateLimits/read", "params": None})
        reply = read(2) or {}
        return parse_codex_rate_limits(reply.get("result"))
    finally:
        done.cancel()
        try:
            p.kill()
        except Exception:
            pass


# -- the watcher ---------------------------------------------------------------

@dataclass
class Pause:
    """One engine's pending limit."""
    platform: str
    since: float
    wake_at: float
    source: str                      # PARSED | STRUCTURED | PROBING | BACKOFF
    detail: str = ""
    attempts: int = 0                # failed probes so far
    rehits: int = 0
    labels: list = field(default_factory=list)   # paused team tasks
    main: bool = False                           # the main conversation was paused too


OnReset = Callable[[str, "Pause", str], None]
Probe = Callable[[str], ProbeResult]


class LimitWatcher:
    def __init__(self, path: str, *, clock: Callable[[], float] = time.time,
                 probe: Probe | None = None, on_reset: OnReset | None = None,
                 on_change: Callable[[str, "Pause"], None] | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self.path = path
        self._clock = clock
        self._probe = probe if probe is not None else default_probe
        self.on_reset = on_reset
        self.on_change = on_change
        self._log = log or (lambda m: ui.event("notice", f"[limitwatch] {m}", ui.DEBUG))
        self._lock = threading.RLock()
        self.pauses: dict[str, Pause] = {}
        #: platform -> {"at": epoch, "rehits": n}; what makes a re-hit knowable
        #: after a restart.
        self.resumed: dict[str, dict] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._load()

    # -- persistence

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            for p in data.get("pauses", []):
                pause = Pause(**{k: v for k, v in p.items() if k in Pause.__dataclass_fields__})
                self.pauses[pause.platform] = pause
            self.resumed = dict(data.get("resumed", {}))
        except FileNotFoundError:
            pass
        except Exception as e:      # noqa: BLE001 — a corrupt file must not stop boot
            self._log(f"could not read {self.path} ({type(e).__name__}: {e}); starting clean")

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"pauses": [asdict(p) for p in self.pauses.values()],
                           "resumed": self.resumed}, fh, indent=1)
            os.replace(tmp, self.path)
        except Exception as e:      # noqa: BLE001
            self._log(f"could not persist the pending wake: {type(e).__name__}: {e}")

    # -- recording a hit

    def note_hit(self, platform: str, detail: str = "", *, label: str = "",
                 main: bool = False, reset_at: float | None = None) -> Pause:
        """An engine said no. Record who was paused and decide when to look again."""
        now = self._clock()
        with self._lock:
            src, why = PARSED, ""
            wake = None
            if reset_at:
                wake, src = reset_at + MARGIN_S, STRUCTURED
            else:
                parsed = parse_reset(detail, now)
                if parsed:
                    wake = parsed + MARGIN_S
                else:
                    src, why = PROBING, "no reset time in the message"
                    wake = now + PROBE_EVERY_S
            if wake <= now:
                wake = now + MARGIN_S       # a stated time already past: look soon, not never

            prev = self.pauses.get(platform)
            last = self.resumed.get(platform)
            rehits = prev.rehits if prev else 0
            if prev is None and last and now - last.get("at", 0) <= REHIT_WINDOW_S:
                rehits = int(last.get("rehits", 0)) + 1
            elif prev is None:
                rehits = 0
            if rehits:
                back = now + min(PROBE_EVERY_S * 2 ** rehits, REHIT_CAP_S)
                if back > wake:
                    wake, src, why = back, BACKOFF, f"re-hit #{rehits} right after a resume"
            pause = prev or Pause(platform, now, wake, src)
            pause.wake_at, pause.source, pause.detail = wake, src, (detail or pause.detail)[:300]
            pause.rehits = rehits
            if prev is None or src == PROBING:
                pause.attempts = 0
            if label and label not in pause.labels:
                pause.labels.append(label)
            pause.main = pause.main or main
            self.pauses[platform] = pause
            self._save()
            self._log(f"{platform} limited ({src}{'; ' + why if why else ''}); "
                      f"wake at {datetime.fromtimestamp(wake):%H:%M}")
        self._changed(platform, pause)
        return pause

    def _changed(self, platform: str, pause: Pause) -> None:
        if self.on_change:
            try:
                self.on_change(platform, pause)
            except Exception as e:      # noqa: BLE001
                self._log(f"on_change raised {type(e).__name__}: {e}")

    # -- the clock

    def next_wake(self) -> float | None:
        with self._lock:
            return min((p.wake_at for p in self.pauses.values()), default=None)

    def tick(self, now: float | None = None) -> list[str]:
        """Act on whatever has come due. Returns the platforms resumed."""
        now = self._clock() if now is None else now
        with self._lock:
            due = [p for p in self.pauses.values() if p.wake_at <= now]
        resumed = []
        for pause in due:
            if self._due(pause, now):
                resumed.append(pause.platform)
        return resumed

    def _due(self, pause: Pause, now: float) -> bool:
        """One pause has reached its time. True if the engine was resumed."""
        res = ProbeResult(None, None, "no probe")
        try:
            res = self._probe(pause.platform)
        except Exception as e:      # noqa: BLE001
            res = ProbeResult(None, None, f"probe raised {type(e).__name__}: {e}")
        if res.clear is True:
            return self._fire(pause, now, f"probe says clear ({res.detail})")
        if res.clear is None and pause.source in (PARSED, STRUCTURED):
            # We were told a time, it has passed, and the probe cannot say
            # otherwise: trust the stated time. Said in the log, not silent.
            return self._fire(pause, now, f"stated time reached; probe unavailable ({res.detail})")
        with self._lock:
            pause.attempts += 1
            if res.clear is False and res.reset_at and res.reset_at + MARGIN_S > now:
                pause.wake_at, pause.source = res.reset_at + MARGIN_S, STRUCTURED
                why = "still limited; the engine now states its reset"
            else:
                if pause.attempts >= MAX_PROBES:
                    return self._fire(pause, now, f"gave up probing after {pause.attempts}")
                step = min(PROBE_EVERY_S * PROBE_GROWTH ** pause.attempts, PROBE_CAP_S)
                pause.wake_at, pause.source = now + step, PROBING
                why = f"still limited or unknown ({res.detail}); probing again in {int(step)}s"
            self._save()
        self._log(f"{pause.platform}: {why}")
        self._changed(pause.platform, pause)
        return False

    def _fire(self, pause: Pause, now: float, reason: str) -> bool:
        with self._lock:
            self.pauses.pop(pause.platform, None)
            self.resumed[pause.platform] = {"at": now, "rehits": pause.rehits}
            self._save()
        self._log(f"{pause.platform} resuming: {reason}")
        if self.on_reset:
            try:
                self.on_reset(pause.platform, pause, reason)
            except Exception as e:      # noqa: BLE001
                self._log(f"on_reset raised {type(e).__name__}: {e}")
        return True

    def summary(self, platform: str) -> Pause | None:
        with self._lock:
            return self.pauses.get(platform)

    # -- the thread

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="limitwatch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:      # noqa: BLE001
                self._log(f"tick raised {type(e).__name__}: {e}")
            nxt = self.next_wake()
            wait = TICK_S if nxt is None else max(1.0, min(TICK_S, nxt - self._clock()))
            self._stop.wait(wait)


# -- the one watcher a session owns ---------------------------------------------

_current: LimitWatcher | None = None


def current() -> LimitWatcher | None:
    return _current


def install(watcher: LimitWatcher | None) -> None:
    global _current
    _current = watcher


def card_phrase(pause: Pause | None) -> str:
    """The task card's line: 'paused: usage limit, resumes ~2:30'."""
    if pause is None:
        return "paused: usage limit"
    return f"paused: usage limit, resumes ~{datetime.fromtimestamp(pause.wake_at):%H:%M}"
