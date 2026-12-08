"""How big the conversation has got, and what that is costing in wait.

Decision 0022 measured the wait from last word to first sound over 865 turns:
median 6.50 s, of which 4.12 s is the model's first token. Three candidates
were measured directly against a warm process — the tier is worth ~400 ms
(opus vs haiku), the 28 KB system prompt ~300–500 ms, the floor is ~1.5 s.
Neither is the 3 s that is missing. What is left is conversation history, and
it shows up twice in the logs: across days as sessions grew, and *within* one
session by turn index (3.85 s over turns 1–10 → 5.39 s over turns 21–30),
same model, same prompt.

The decision was blocked on one thing, and that is what this module is:
`cli_bridge` has always parsed `cache_read_input_tokens` and
`cache_creation_input_tokens` off every `result` event and shown them only at
DEBUG, in a terminal nobody was watching. They were never written down. So
there was nothing on disk to pick a threshold from, and the alternative was
guessing.

One job here: **write it down.** One JSONL row per turn in `CTX_LOG_PATH`,
carrying the context size beside the timing breakdown that turn already
prints. A day of real conversation then answers "at how many tokens does this
get slow" with evidence instead of an argument.

**Measured over one full session**: TTFT
against prompt size, 37k–164k tokens, r = −0.10. The largest context — 163,530
tokens, 99.7% cache hit — was the fastest turn (2.36 s). The
turn right after a compaction (45,948 tokens) was 5.24 s, because the cache
had to rebuild. What actually moves TTFT is tool use and cache state, not
history size. The median-TTFT trigger and the calibration loop that used to
live here (down on sustained slowness, up on an eager swap) are gone as a
result: a latency-triggered compaction makes the very next turn slower by
construction, since every compaction discards the cache, and the loop's own
log line the same night — "up 72017→90021 (swapped at median 1.63s — too
eager)" — was oscillating on noise, not signal.
(Superseded, see `should_swap`: size bands as fractions of the
model's window, latency back as a relative signal only. What follows is state.)
Compaction fired on one signal only: reported context size past a fixed size
(soft/hard fractions of the window, see `should_swap`). The stopwatch stays, in
the log and in `summary()`, as measurement — it moves nothing.
That reverses the theory this module was built on. Kept below as history, not
as the current design: Decision 0022 measured the wait from last word to
first sound over 865 turns — median 6.50 s, of which 4.12 s is the model's
first token — and argued the missing 3 s was conversation history, because it
showed up twice in the logs: across days as sessions grew, and *within* one
session by turn index (3.85 s over turns 1–10 → 5.39 s over turns 21–30, same
model, same prompt). The data above does not support that; the
correlation isn't there once cache state is accounted for.
"""
from __future__ import annotations

import json
import os
import statistics
import threading
import time
from dataclasses import dataclass, field

from .config import CFG


# Turns that are not the user waiting on an answer. They still cost tokens and
# still get a row (the file is the record of what the process was holding), but
# they never enter the TTFT window: a keep-warm ping's "ok" comes back in
# 300 ms and would drag the measured median down while every real turn was
# slow, which is the log lying about what the wait actually felt like.
USER = "user"          # the user said something
SYSTEM = "system"      # a nudge, a task update, a permission ask
WARM = "warm"          # the keep-warm ping
HANDOVER = "handover"  # the seed being written, or ingested by a replacement

_WINDOWED = frozenset({USER, SYSTEM})


@dataclass
class Reading:
    """One turn's worth of what the model was holding and what it cost."""

    tokens: int = 0            # the whole prompt: cached prefix + fresh input
    max_tokens: int = 0        # the turn's largest SINGLE api call's prompt
    cache_read: int = 0
    cache_creation: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    ttft: float | None = None  # last word of the payload → first token back
    # What the engine itself says the running model's window is (the Claude
    # CLI's `result.modelUsage.<model>.contextWindow`). 0 = not reported.
    context_window: int = 0
    # The platform of the bridge that produced this reading, "" = unknown
    # (follow the stored setting). The stored setting moves the instant
    # Settings > Engine is clicked; the process answering does not move
    # until the replacement is installed.
    platform: str = ""
    kind: str = USER
    timing: dict = field(default_factory=dict)


class ContextMeter:
    """The stopwatch and the tape measure, and the loop between them."""

    def __init__(self, log_path: str | None = None) -> None:
        self._lock = threading.Lock()
        self._log_path = log_path
        self._platform = ""         # the live bridge's; "" = follow settings
        self._ttfts: list[float] = []
        # Every usable TTFT since the last swap/start, minus the first
        # CTXSWAP_LAT_SKIP turns (cache rebuild). Separate from `_ttfts`,
        # which is the short display window `summary()` reads: the baseline
        # needs the whole conversation, the display needs the last ten.
        self._lat: list[float] = []
        # The model's own pace, learned once: median of its first
        # CTXSWAP_LAT_WARMUP usable turns. Survives note_swap() — it is a
        # property of the model, not of one conversation's context — and is
        # dropped when the model changes.
        self._base: float | None = None
        self._base_key = self._model_key()
        self._warm: list[float] = []
        self.tokens = 0             # last reported context size, 0 = unknown
        # Last reported turn's largest SINGLE api call — what the trigger
        # below actually tests. `self.tokens` is kept beside it, unchanged:
        # it is the cumulative-per-turn figure the whole context-log history
        # and every existing threshold was calibrated against, and it stays
        # the record of turn depth even though it is no longer the signal.
        self.max_tokens = 0
        self.turn_index = 0
        self.swaps = 0
        self._turns_since_swap = 0
        self._noticed: set[str] = set()
        # The engine's own word on the window, tied to the model that said
        # it; dropped when the model changes, kept across swaps.
        self._reported_window = 0
        self._reported_key = self._model_key()

    # -- recording ------------------------------------------------------------

    def record(self, reading: Reading) -> None:
        """One turn. Always logged; only real turns enter the window."""
        with self._lock:
            self.turn_index += 1
            if reading.platform:
                self._platform = reading.platform
            key = self._model_key()
            if key != self._reported_key:
                self._reported_key, self._reported_window = key, 0
            if reading.context_window:
                self._reported_window = int(reading.context_window)
                old, changed = store_reported_window(
                    key, self._reported_window)
                if changed:
                    self._notify(f"[ctxswap] context window for {key!r}: "
                                 f"{old if old else 'unknown'} → "
                                 f"{self._reported_window}")
            if reading.tokens:
                self.tokens = reading.tokens
            if reading.max_tokens:
                self.max_tokens = reading.max_tokens
            if reading.kind in _WINDOWED:
                self._turns_since_swap += 1
                if reading.ttft is not None:
                    self._ttfts.append(reading.ttft)
                    del self._ttfts[:-max(1, int(CFG.CTXSWAP_WINDOW))]
                    # Zero-usage turns (aborted, or an adapter that reports
                    # nothing) and the cache-rebuild turns right after a
                    # swap say nothing about steady-state latency.
                    key = self._model_key()
                    if key != self._base_key:       # new model: relearn
                        self._base_key, self._base = key, None
                        self._warm.clear()
                        self._lat.clear()
                    if ((reading.tokens or reading.max_tokens)
                            and self._turns_since_swap
                            > int(CFG.CTXSWAP_LAT_SKIP)):
                        self._lat.append(reading.ttft)
                        del self._lat[:-max(1, int(CFG.CTXSWAP_LAT_WINDOW))]
                        if self._base is None:
                            self._warm.append(reading.ttft)
                            if len(self._warm) >= max(
                                    1, int(CFG.CTXSWAP_LAT_WARMUP)):
                                self._base = statistics.median(self._warm)
            row = self._row(reading)
        _write(row, self._log_path)

    def window(self) -> tuple[int, str]:
        """(context window in tokens, "reported" | "stored" | "declared" |
        "fallback") for the model running now: what the engine reported this
        run, else the persisted per-model value (seeded from the registry's
        declaration), else the conservative fallback. An undeclared model is measured against the
        smallest declared window — never an assumed-big one — and says so,
        once per model, where a person will see it."""
        from . import models
        key = self._model_key()
        if self._reported_window and self._reported_key == key:
            return self._reported_window, "reported"
        known = stored_window(key)
        if known:
            return known, ("stored" if key in _store_load() else "declared")
        window = models.min_context_window()
        if key not in self._noticed:
            self._noticed.add(key)
            msg = (f"[ctxswap] no context window declared for model "
                   f"{key or '(unknown)'!r} — using the smallest declared "
                   f"window, {window // 1000}k")
            self._notify(msg)
            self.event("window_fallback", model=key, window=window)
        return window, "fallback"

    @staticmethod
    def _notify(msg: str) -> None:
        try:
            from . import ui
            ui.event(ui.KIND_NOTICE, msg, ui.DEBUG)
        except Exception:
            pass

    @property
    def threshold(self) -> int:
        """The soft floor in tokens, for the running model."""
        return int(self.window()[0] * float(CFG.CTXSWAP_SOFT_FRAC))

    @property
    def hard_threshold(self) -> int:
        """The hard ceiling in tokens, for the running model."""
        return int(self.window()[0] * float(CFG.CTXSWAP_HARD_FRAC))

    def _model_key(self) -> str:
        """The model of the process answering, not of the stored setting:
        `platform` is the live bridge's, learned from its readings."""
        try:
            from . import models
            return str(models.resolve(
                models.MAIN, platform=self._platform or None))
        except Exception:
            return ""

    def _row(self, reading: Reading) -> dict:
        from . import models

        row = {
            "ts": round(time.time(), 3),
            "turn": self.turn_index,
            "kind": reading.kind,
            "ctx": reading.tokens,
            # Beside "ctx", never replacing it — that column is what every
            # threshold in this system was calibrated against. This is the
            # turn's largest single api call, the figure `should_swap` now
            # tests instead.
            "ctx_max": reading.max_tokens,
            "read": reading.cache_read,
            "wrote": reading.cache_creation,
            "in": reading.input_tokens,
            "out": reading.output_tokens,
            "model": self._model_key(),
            "swaps": self.swaps,
            "since_swap": self._turns_since_swap,
            "threshold": self.threshold,
        }
        if reading.ttft is not None:
            row["ttft"] = round(reading.ttft, 3)
        median = self._median()
        if median is not None:
            row["median_ttft"] = round(median, 3)
        for key, value in (reading.timing or {}).items():
            if isinstance(value, (int, float)) and key != "ended_at":
                row[key] = round(float(value), 3)
        return row

    # -- reading it back ------------------------------------------------------

    def _median(self) -> float | None:
        if len(self._ttfts) < max(2, int(CFG.CTXSWAP_WINDOW) // 2):
            return None
        return statistics.median(self._ttfts)

    @property
    def median_ttft(self) -> float | None:
        with self._lock:
            return self._median()

    @property
    def turns_since_swap(self) -> int:
        with self._lock:
            return self._turns_since_swap

    def summary(self) -> str:
        """One line for the status/debug surfaces."""
        with self._lock:
            median = self._median()
        # Shown against the threshold because it is what `should_swap` now
        # tests; the cumulative figure rides along in parens since it is the
        # number the rest of the log still calibrates against.
        tok = f"{self.max_tokens // 1000}k" if self.max_tokens else "?"
        cum = f"{self.tokens // 1000}k" if self.tokens else "?"
        med = f"{median:.1f}s" if median is not None else "—"
        return (f"ctx {tok}/{self.threshold // 1000}k (cum {cum}) · "
                f"median ttft {med} · {self.swaps} swap"
                f"{'' if self.swaps == 1 else 's'}")

    def note_swap(self) -> str:
        """A swap just happened. Count it and clear the window.
        No calibration follows — the threshold is fixed (measured :
        TTFT uncorrelated with context size). The window is still cleared:
        TTFTs measured against the old context say nothing about the new one,
        and this is also where `summary()`'s median resets for the
        conversation that is now running.
        """
        with self._lock:
            self.swaps += 1
            self._turns_since_swap = 0
            self._ttfts.clear()
            self._lat.clear()
            self.tokens = 0
            self.max_tokens = 0
        return ""

    # -- the trigger ----------------------------------------------------------

    def _latency(self) -> tuple[float | None, float | None]:
        """(recent median, learned baseline), None where not yet knowable.

        Recent = the last CTXSWAP_LAT_WINDOW usable turns since the last
        swap. Baseline = the model's own warm-up median, if it is the model
        running now. Caller holds the lock.
        """
        n = max(1, int(CFG.CTXSWAP_LAT_WINDOW))
        recent = statistics.median(self._lat) if len(self._lat) >= n else None
        base = self._base if self._base_key == self._model_key() else None
        return recent, base

    def assess(self) -> dict:
        """The trigger's verdict and the numbers behind it.

        Keys: due, why, band ("off" | "gated" | "none" | "below-soft" |
        "soft" | "hard"), max_tokens, since_swap, ttft_median, ttft_baseline.
        """
        facts = {"due": False, "why": "off", "band": "off",
                 "window": 0, "window_source": "", "fraction": None,
                 "max_tokens": 0, "since_swap": 0,
                 "ttft_median": None, "ttft_baseline": None}
        if not CFG.CTXSWAP:
            return facts
        with self._lock:
            median, base = self._latency()
            mt = self.max_tokens
            facts.update(max_tokens=mt, since_swap=self._turns_since_swap,
                         ttft_median=None if median is None else round(median, 3),
                         ttft_baseline=None if base is None else round(base, 3))
        window, source = self.window()
        soft = int(window * float(CFG.CTXSWAP_SOFT_FRAC))
        hard = max(soft, int(window * float(CFG.CTXSWAP_HARD_FRAC)))
        facts.update(window=window, window_source=source,
                     fraction=round(mt / window, 4))
        if facts["since_swap"] < CFG.CTXSWAP_MIN_TURNS:
            facts.update(band="gated", why=f"only {facts['since_swap']} turns "
                                           f"since the last swap")
        elif not mt:
            facts.update(band="none", why="no usage reported")
        elif mt >= hard:
            facts.update(due=True, band="hard", why=(
                f"hard band: {mt} tokens (largest call) at or past the "
                f"{hard} ceiling ({CFG.CTXSWAP_HARD_FRAC:.0%} of {window}) — swapping regardless of latency"))
        elif mt < soft:
            facts.update(band="below-soft",
                         why=f"{mt}/{soft} tokens (largest call, soft floor "
                             f"{CFG.CTXSWAP_SOFT_FRAC:.0%} of {window})")
        else:
            nums = (f"{mt} tokens (largest call, {mt / window:.0%} of "
                    f"{window}), median ttft "
                    f"{_fmt(median)} vs baseline {_fmt(base)}")
            if median is None or base is None:
                facts.update(band="soft", why=f"soft band: {nums} — "
                                              f"baseline or window not yet learned, latency cannot fire")
            elif median > base * float(CFG.CTXSWAP_LAT_FACTOR):
                facts.update(due=True, band="soft", why=(
                    f"soft band: {nums} — degraded past "
                    f"{CFG.CTXSWAP_LAT_FACTOR}x the model's own baseline"))
            else:
                facts.update(band="soft", why=f"soft band: {nums} — latency "
                                              f"holding, not swapping")
        return facts

    def should_swap(self) -> tuple[bool, str]:
        """Is it time to swap — a two-band rule on size, gated by latency.

        * Below the SOFT floor (`CTXSWAP_SOFT_FRAC`, 20% of the running model's
          context window): never.
        * Soft floor up to the HARD ceiling (`CTXSWAP_HARD_FRAC`, 70% of the
          window):
          only if latency has degraded. Degraded is never one slow turn and
          never a number of seconds: the median TTFT of the last
          `CTXSWAP_LAT_WINDOW` (5) usable turns must exceed `CTXSWAP_LAT_FACTOR`
          (1.5x) the baseline the running model set for itself — the median
          of its first `CTXSWAP_LAT_WARMUP` (10) usable turns, after skipping
          `CTXSWAP_LAT_SKIP` (2) following a start/swap (a swap discards the
          cache, so those pay a rebuild). Until that baseline is learned the
          latency band cannot fire; only the ceiling can. The baseline is
          kept across swaps for the same model and relearned when the model
          changes. Zero-usage/aborted turns and turns with no TTFT are not
          counted.
        * At or above the hard ceiling: swap regardless of latency.

        Bands are fractions, never token counts: windows run 100k–1M across
        engines (`models.Adapter.context_windows`). A model with no declared
        window is sized against the smallest declared one and a notice names
        it — never silently against a big window.

        Why both. As measured, TTFT is uncorrelated with context
        size (r = −0.10 over 37k–164k tokens; the largest context of that
        session, 163,530 tokens at 99.7% cache hit, was the fastest turn,
        2.36 s), so the old latency trigger — an absolute median against a
        calibrated bar — fired on cache state, not size, and was removed.
        What that finding does not cover is a conversation that has become
        slow *relative to itself*, so latency is back, but only as a
        veto-by-default inside the band where size alone is no reason, and
        only against the conversation's own baseline. The ceiling is for
        what latency cannot see: every turn re-reads the whole prefix, so
        cost per turn and the model's window keep growing while TTFT stays
        flat. Latency covers degradation; the ceiling covers cost and window.
        Tests `self.max_tokens` — the turn's largest SINGLE api call — not
        `self.tokens`, which sums every call a turn made and reads several
        times the size of any window the model held (173 turns, one session:
        62 tripped on the sum, 3 on the largest window).

        A minimum number of turns since the last swap is required — two in
        quick succession is all write and no saving. If the adapter reports
        no usage, there is nothing to size by and it never swaps.
        """
        a = self.assess()
        return a["due"], a["why"]

    def swap_facts(self) -> dict:
        """The structured fields a `swap_start` event carries."""
        a = self.assess()
        return {k: a[k] for k in ("max_tokens", "since_swap", "band",
                                  "ttft_median", "ttft_baseline", "window",
                                  "window_source", "fraction")}

    # -- events ---------------------------------------------------------------

    def event(self, name: str, **fields) -> None:
        """A row that is not a turn — a swap starting, finishing, abandoned.

        Same file as the turn rows on purpose: the question worth answering
        later is "what did the wait do either side of a swap", and that is one
        join if they share a file and a timestamp, and two if they don't.
        """
        row = {"ts": round(time.time(), 3), "event": name,
               "turn": self.turn_index, "swaps": self.swaps,
               "threshold": self.threshold, "ctx": self.tokens}
        for key, value in fields.items():
            row[key] = round(value, 3) if isinstance(value, float) else value
        _write(row, self._log_path)


def _store_path() -> str:
    from .storage import paths
    return str(paths.context_windows_json())


def _store_load() -> dict[str, int]:
    try:
        with open(_store_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return {str(k): int(v) for k, v in data.items()
                if isinstance(v, (int, float)) and v > 0}
    except Exception:
        return {}


def stored_window(model: str) -> int | None:
    """The window on file for a model: what the engine last reported, else
    the registry's declared value, else None. Known from the first turn,
    with no call. Never asked of the model itself."""
    from . import models
    return _store_load().get(model) or models.context_window(model)


def store_reported_window(model: str, window: int) -> tuple[int | None, bool]:
    """Compare what the engine reported with what is on file; write it if
    different or new. Returns (old, changed). The store is a best-effort
    cache — a write that fails is not a fault."""
    old = stored_window(model)
    if old == window:
        return old, False
    try:
        from .state.disk import write_json_atomic
        data = _store_load()
        data[model] = int(window)
        write_json_atomic(_store_path(), data, sort_keys=True)
    except Exception:
        pass
    return old, True


def reported_window(model_usage: dict, running: str) -> int:
    """The context window the engine reported for the running model, 0 if it
    reported none. `modelUsage` can also hold sub-agents' models, so prefer
    the entry whose key names the running alias ("opus" in
    "claude-opus-5-5"), else the entry that did the most work."""
    best, best_used = 0, -1
    for name, row in (model_usage or {}).items():
        if not isinstance(row, dict):
            continue
        window = row.get("contextWindow")
        if not isinstance(window, (int, float)) or window <= 0:
            continue
        if running and running in str(name):
            return int(window)
        used = sum(row.get(k, 0) or 0 for k in (
            "inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens"))
        if used > best_used:
            best, best_used = int(window), used
    return best


def _fmt(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.2f}s"


# -- the file ------------------------------------------------------------------

_write_lock = threading.Lock()


def _default_path() -> str:
    """A test drives real turns, and they are real events — but they are not
    the user's session, and mixing them into the file the threshold gets picked from
    is how a log stops being trusted. Same rule as `drops.py`: anything
    launched out of `scripts/` writes beside the real log.
    """
    path = os.path.expanduser(CFG.CTX_LOG_PATH)
    if os.environ.get("VORI_CTX_LOG_PATH"):
        return path
    import sys
    try:
        argv0 = os.path.abspath(sys.argv[0] or "")
    except Exception:
        return path
    if os.path.basename(os.path.dirname(argv0)) != "scripts":
        return path
    root, ext = os.path.splitext(path)
    return f"{root}.scripts{ext}"


def _write(row: dict, path: str | None) -> None:
    if not CFG.CTX_LOG or CFG.INCOGNITO:
        return
    try:
        path = os.path.expanduser(path) if path else _default_path()
        with _write_lock:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass                    # a log that can't be written is not a fault
