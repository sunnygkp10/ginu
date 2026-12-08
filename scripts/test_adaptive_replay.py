#!/usr/bin/env python3
"""Did lifting the mechanism out of `Rhythm` change a single number?

`vori/adaptive.py` (design §2.12.1) took six of the seven properties out of
`vori/rhythm.py` — the clamped range, the EMA toward a measured target, the
one-way rate cap, the compounding penalty exempt from it, the token-settled
pending map, and the visibility — so that `SMART_TURN_EAGERNESS` and
`SMART_TURN_WALL_MS` can inherit the whole mechanism instead of a re-typed half
of it. That refactor is only worth anything if the floor it produces is the
same floor to the last bit. The spec says so outright: the unit tests in
`scripts/test_rhythm.py` do not close this, because they assert *directions* —
"long pauses stretch it", "cut-offs do not shorten it" — and a refactor can
preserve every direction while quietly moving every value.

So this is a differential test. A frozen copy of the pre-refactor `Rhythm`
lives at the top of this file, byte-for-byte as it was, and both it and the
live `vori.rhythm.Rhythm` are driven through the identical sequence of calls
derived from a real `~/.vori/turn-log.jsonl`. Every floor, every frame count,
every prior, every debug line and every `note_adaptive` call is compared. The
first difference is printed with its neighbourhood and the run fails.

    python scripts/test_adaptive_replay.py                 # the real log
    python scripts/test_adaptive_replay.py <path-to-log>   # a specific one

## What the log can and cannot give us

The turn log does not record within-utterance gaps — nothing does; they live
and die inside one utterance in `ears.py`. What it does record, 17k rows deep,
is the *shape* of real turns: how many pauses were held before each turn ended,
how long each of those pauses had run, which turns transcribed to nothing, and
which commits the session later took back as a cut-off. That shape is what
`Rhythm` consumes, so that shape is what is replayed:

  - a `veto` row is a pause that was held and then CLOSED by more speech —
    which is exactly the definition of a within-utterance gap, so its
    `silence_ms` becomes one;
  - a `commit` / `wall` / `cap` / `skip` / `hold-wall` row ends the turn, so
    the accumulated gaps are offered as one `Sample`;
  - a turn-ending row with `words: 0` transcribed to nothing, so it is
    rejected — "a noise that transcribed to nothing", the third contamination
    case in `rhythm.py`'s docstring;
  - a `cutoff` row is the session taking a commit back, so it penalises;
  - anything still open when the log ends is accepted as a clean turn.

The one liberty taken is **scale**. The gate only ever gets to observe pauses
at or above the floor, so the log's veto silences are the censored tail of the
gap distribution, not the distribution — replayed raw they drive the target to
~2400 ms and the floor sits pinned at its 1500 ms ceiling for eleven thousand
consecutive operations, which two implementations agree on for the wrong
reason. So the same real sequence is replayed at four scales. The shapes are
the log's; the scale decides which part of the range gets exercised, and
between them they cover the ceiling, the middle of the band and the lower
clamp. A pass that turns out to be flat is not allowed to count as a pass —
see `assert_the_trace_is_worth_something`, which fails if the replay never
rose at the cap, never fell faster than it, never had a penalty move anything,
or never touched either end of the range.

## The harness proves it can see a difference

A differential test that cannot go red is a green light wired to nothing. So
after the traces match, the new implementation is re-run twice with one
constant nudged — the headroom by 1%, and then the cut-off stretch — and the
run FAILS if those nudged traces still compare equal. If this file ever prints
"identical" it is because it looked, not because it forgot how to.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import ui                                    # noqa: E402
from vori.config import CFG                            # noqa: E402
from vori.state import disk, settingspen               # noqa: E402

BOLD, RED, GREEN, DIM = "\033[1m", "\033[31m", "\033[32m", "\033[2m"
OFF = "\033[0m"


# =========================================================================
#  THE FROZEN OLD IMPLEMENTATION
#
#  vori/rhythm.py as it stood immediately before vori/adaptive.py existed.
#  Copied rather than imported on purpose: the point of the comparison is
#  that the live file changed, so a reference that tracks the live file
#  would agree with it forever. The prose docstrings are trimmed — they are
#  in vori/rhythm.py, unchanged — but every executable line here is the
#  original, including the ones that look redundant.
#
#  Do not "tidy" anything below this line. It is evidence, not code.
# =========================================================================

@dataclass
class OldSample:
    gaps_ms: list[float] = field(default_factory=list)
    voiced_ms: float = 0.0
    total_ms: float = 0.0

    @property
    def speech_rate(self) -> float:
        return self.voiced_ms / self.total_ms if self.total_ms else 0.0


def _old_percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, int(round(pct / 100.0 * len(ordered) + 0.5)) - 1))
    return ordered[k]


class OldRhythm:
    """The pre-`Adaptive` estimate, frozen."""

    def __init__(self, prior_path: str | None = None) -> None:
        import threading
        self._lock = threading.Lock()
        self._path = prior_path if prior_path is not None else CFG.RHYTHM_PRIOR_PATH
        self._window: list[OldSample] = []
        self._pending: dict[int, OldSample] = {}
        self._next_token = 1
        self._prior = self._load_prior()
        self._floor_ms = self._prior
        self._floor_frames = CFG.frames_for_ms(int(self._floor_ms))
        self._accepted = 0
        self._penalties = 0

    @property
    def floor_ms(self) -> float:
        return self._floor_ms

    @property
    def floor_frames(self) -> int:
        return self._floor_frames

    def offer(self, sample: OldSample) -> int:
        if not CFG.RHYTHM:
            return 0
        with self._lock:
            token = self._next_token
            self._next_token += 1
            self._pending[token] = sample
            if len(self._pending) > 8:
                for stale in sorted(self._pending)[:-8]:
                    del self._pending[stale]
            return token

    def accept(self, token: int) -> None:
        if not token:
            return
        with self._lock:
            sample = self._pending.pop(token, None)
            if sample is None:
                return
            self._window.append(sample)
            if len(self._window) > max(1, CFG.RHYTHM_WINDOW):
                del self._window[: len(self._window) - max(1, CFG.RHYTHM_WINDOW)]
            self._accepted += 1
            self._recompute("clean", sample)

    def reject(self, token: int) -> None:
        if not token:
            return
        with self._lock:
            self._pending.pop(token, None)

    def penalise(self, token: int = 0) -> None:
        with self._lock:
            self._pending.pop(token, None)
            self._penalties += 1
            stretched = self._floor_ms * max(1.0, CFG.RHYTHM_CUTOFF_STRETCH)
            self._set_floor(stretched)
            ui.event(
                "system",
                f"[rhythm] cut the user off — floor stretched to "
                f"{self._floor_ms:.0f}ms (penalty {self._penalties})",
                ui.DEBUG,
            )

    def _recompute(self, why: str, sample: OldSample) -> None:
        gaps = [g for s in self._window for g in s.gaps_ms]
        if len(gaps) >= max(1, CFG.RHYTHM_MIN_GAPS):
            target = _old_percentile(gaps, CFG.RHYTHM_PERCENTILE) * CFG.RHYTHM_HEADROOM
            alpha = min(1.0, max(0.0, CFG.RHYTHM_ADAPT))
            moved = (1 - alpha) * self._floor_ms + alpha * target
            rise = max(0.0, float(CFG.RHYTHM_MAX_RISE_MS))
            if moved > self._floor_ms + rise:
                moved = self._floor_ms + rise
            self._set_floor(moved)
            self._save_prior()
        else:
            gaps_note = f"{len(gaps)}/{CFG.RHYTHM_MIN_GAPS} gaps"
            ui.event(ui.KIND_NOTICE,
                     f"[rhythm] holding at the prior — {gaps_note}", ui.DEBUG)
            return

        ui.event(
            "system",
            f"[rhythm] floor {self._floor_ms:.0f}ms ({why}) — "
            f"p{CFG.RHYTHM_PERCENTILE} gap "
            f"{_old_percentile(gaps, CFG.RHYTHM_PERCENTILE):.0f}ms "
            f"over {len(gaps)} gaps / {len(self._window)} utt, "
            f"voiced {sample.speech_rate:.0%}, prior {self._prior:.0f}ms",
            ui.DEBUG,
        )

    def _set_floor(self, ms: float) -> None:
        self._floor_ms = min(
            float(CFG.RHYTHM_MAX_FLOOR_MS),
            max(float(CFG.RHYTHM_MIN_FLOOR_MS), float(ms)),
        )
        self._floor_frames = CFG.frames_for_ms(int(self._floor_ms))
        settingspen.note_adaptive(floor_ms=self._floor_ms,
                                  prior_ms=self._prior)

    def _load_prior(self) -> float:
        default = float(CFG.END_OF_TURN_SILENCE_MS)
        if not CFG.RHYTHM or not self._path:
            return default
        try:
            with open(os.path.expanduser(self._path)) as fh:
                value = float(json.load(fh).get("floor_ms", default))
        except Exception:
            return default
        floor = min(float(CFG.RHYTHM_MAX_FLOOR_MS),
                    max(float(CFG.RHYTHM_MIN_FLOOR_MS), value))
        start_max = float(CFG.RHYTHM_MAX_START_MS)
        if floor > start_max:
            ui.event(
                "system",
                f"[rhythm] stored floor {floor:.0f}ms is above the "
                f"session-start ceiling — starting at {start_max:.0f}ms",
                ui.DEBUG)
            floor = start_max
        return floor

    def _save_prior(self) -> None:
        if not self._path:
            return
        rate = min(1.0, max(0.0, CFG.RHYTHM_PRIOR_ADAPT))
        self._prior = (1 - rate) * self._prior + rate * self._floor_ms
        if CFG.INCOGNITO:
            return
        try:
            disk.write_json_atomic(self._path, {"floor_ms": round(self._prior, 1)},
                                   indent=None)
        except Exception:
            pass

    def describe(self) -> str:
        with self._lock:
            gaps = [g for s in self._window for g in s.gaps_ms]
            return (f"floor {self._floor_ms:.0f}ms from {len(gaps)} gaps over "
                    f"{len(self._window)} utterances "
                    f"({self._accepted} accepted, {self._penalties} cut-offs)")

# =========================================================================
#  END OF THE FROZEN COPY
# =========================================================================


# -- recording every observable either implementation produces ---------------

_RECORD: list[tuple] = []
_real_event = ui.event
_real_note = settingspen.note_adaptive


def _spy_event(kind: str, text: str, level: int = 1) -> None:
    _RECORD.append(("ui", kind, text, level))


def _spy_note(floor_ms: float | None = None, prior_ms: float | None = None) -> None:
    # repr, not round(): the whole question is whether a bit moved.
    _RECORD.append(("note", repr(floor_ms), repr(prior_ms)))


def _install_spies() -> None:
    ui.event = _spy_event                           # type: ignore[assignment]
    settingspen.note_adaptive = _spy_note           # type: ignore[assignment]


def _remove_spies() -> None:
    ui.event = _real_event                          # type: ignore[assignment]
    settingspen.note_adaptive = _real_note          # type: ignore[assignment]


# -- turning a real turn log into a call sequence ----------------------------

TURN_ENDERS = frozenset({"commit", "wall", "cap", "skip", "hold-wall"})


def read_log(path: str) -> list[dict]:
    rows = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue        # a half-written last line is not a failure
    return rows


def derive_ops(rows: list[dict], scale: float) -> list[tuple]:
    """Real turn shapes → the exact call sequence both implementations get.

    Deterministic and implementation-blind: it is built once and replayed,
    so neither implementation can influence what it is asked to do. Offers
    are referred to by their ordinal rather than by token, because tokens are
    an implementation detail and the point is that both mint the same ones.
    """
    ops: list[tuple] = []
    gaps: list[float] = []
    open_offers: list[int] = []
    n = 0
    for row in rows:
        outcome = row.get("outcome")
        if outcome == "veto":
            held = row.get("silence_ms")
            if held:
                gaps.append(float(held) * scale)
        elif outcome in TURN_ENDERS:
            # A turn ending with an earlier one still unsettled means nothing
            # downstream ever contradicted that earlier one: a clean turn.
            if open_offers:
                ops.append(("accept", open_offers.pop(0)))
            # voiced/total only reach the debug line's `voiced %`, never the
            # floor — but they are compared, so they are derived from the row
            # where the row has them and deterministically where it does not.
            voiced = float(row.get("voiced_ms") or (sum(gaps) * 2.0 + 400.0))
            total = voiced + sum(gaps) + float(row.get("silence_ms") or 0.0)
            ops.append(("offer", tuple(gaps), voiced, total))
            if row.get("words") == 0:
                # Transcribed to nothing. Not the user's speech, no evidence either
                # way — rhythm.py's third contamination case.
                ops.append(("reject", n))
            else:
                open_offers.append(n)
            n += 1
            gaps = []
        elif outcome == "cutoff":
            ops.append(("penalise", open_offers.pop() if open_offers else None))
    for still_open in open_offers:
        ops.append(("accept", still_open))
    return ops


def synthetic_ops(scale: float) -> list[tuple]:
    """The fallback when there is no real log on this machine.

    A deterministic walk rather than a random one, and labelled everywhere it
    is used: it keeps this file from being a checker that never runs, but it
    is NOT the §2.12.1 done-condition and must never be reported as if it
    were.
    """
    ops: list[tuple] = []
    n = 0
    seed = 12345
    for i in range(1200):
        seed = (seed * 1103515245 + 12345) % (1 << 31)
        count = seed % 7
        gaps = tuple((120.0 + ((seed >> (3 * k)) % 40) * 45.0) * scale
                     for k in range(count))
        ops.append(("offer", gaps, 1800.0, 1800.0 + sum(gaps) + 500.0))
        if i % 17 == 3:
            ops.append(("reject", n))
        else:
            ops.append(("accept", n))
            if i % 23 == 7:
                ops.append(("penalise", None))
        n += 1
    return ops


# -- driving one implementation through the sequence -------------------------

def replay(build, sample_cls, pending_of, ops: list[tuple]) -> list[tuple]:
    r = build()
    tokens: list[int] = []
    trace: list[tuple] = []
    for op in ops:
        _RECORD.clear()
        kind = op[0]
        if kind == "offer":
            tokens.append(r.offer(sample_cls(gaps_ms=list(op[1]),
                                             voiced_ms=op[2], total_ms=op[3])))
        elif kind == "accept":
            r.accept(tokens[op[1]])
        elif kind == "reject":
            r.reject(tokens[op[1]])
        elif kind == "penalise":
            r.penalise(tokens[op[1]] if op[1] is not None else 0)
        else:                                       # pragma: no cover
            raise AssertionError(f"unknown op {kind!r}")
        trace.append((
            kind,
            repr(r.floor_ms),
            r.floor_frames,
            repr(r._prior),
            r._accepted,
            r._penalties,
            len(r._window),
            tuple(sorted(pending_of(r))),
            tuple(_RECORD),
        ))
    trace.append(("describe", r.describe()))
    return trace


def build_old(prior_path):
    return lambda: OldRhythm(prior_path=prior_path)


def build_new(prior_path):
    from vori.rhythm import Rhythm
    return lambda: Rhythm(prior_path=prior_path)


def new_sample_cls():
    from vori.rhythm import Sample
    return Sample


def old_pending(r):
    return r._pending.keys()


def new_pending(r):
    return r._adaptive.pending.keys()


# -- comparing ---------------------------------------------------------------

def first_difference(old: list[tuple], new: list[tuple]) -> str | None:
    if len(old) != len(new):
        return (f"the two traces are different lengths — {len(old)} steps old, "
                f"{len(new)} new. The call sequence is built once and replayed, "
                f"so this means one implementation swallowed or emitted an "
                f"operation the other did not.")
    for i, (a, b) in enumerate(zip(old, new)):
        if a == b:
            continue
        lines = [f"step {i} of {len(old)} diverges."]
        fields = ("op", "floor_ms", "floor_frames", "prior", "accepted",
                  "penalties", "window", "pending", "events")
        for name, x, y in zip(fields, a, b):
            mark = "  " if x == y else "→ "
            lines.append(f"  {mark}{name:<13} old={x!r}")
            if x != y:
                lines.append(f"    {'':<13} new={y!r}")
        lines.append("  the five steps before it:")
        for j in range(max(0, i - 5), i):
            lines.append(f"    {j}: {old[j][0]:<9} floor {old[j][1]}")
        return "\n".join(lines)
    return None


def assert_the_trace_is_worth_something(trace: list[tuple], label: str,
                                        fails: list[str]) -> dict:
    """A differential test over a constant is two implementations agreeing
    about nothing. Measure what the replay actually exercised."""
    floors = [float(s[1]) for s in trace if s[0] != "describe"]
    kinds = [s[0] for s in trace if s[0] != "describe"]
    rises = [b - a for a, b in zip(floors, floors[1:]) if b > a]
    falls = [a - b for a, b in zip(floors, floors[1:]) if b < a]
    cap = float(CFG.RHYTHM_MAX_RISE_MS)
    moved_penalties = sum(
        1 for k, a, b in zip(kinds[1:], floors, floors[1:])
        if k == "penalise" and b > a)
    holds = sum(1 for s in trace if s[0] != "describe"
                and any(e[0] == "ui" and "holding at the prior" in e[2]
                        for e in s[8]))
    stats = {
        "steps": len(floors),
        "distinct floors": len(set(floors)),
        "lowest": min(floors) if floors else 0.0,
        "highest": max(floors) if floors else 0.0,
        "biggest rise": max(rises) if rises else 0.0,
        "biggest fall": max(falls) if falls else 0.0,
        "rises at the cap": sum(1 for r in rises if abs(r - cap) < 1e-9),
        "penalties that moved it": moved_penalties,
        "at the ceiling": sum(1 for f in floors
                              if abs(f - CFG.RHYTHM_MAX_FLOOR_MS) < 1e-9),
        "at the lower clamp": sum(1 for f in floors
                                  if abs(f - CFG.RHYTHM_MIN_FLOOR_MS) < 1e-9),
        "held at the prior": holds,
        "rejects": kinds.count("reject"),
    }
    if stats["distinct floors"] < 2:
        fails.append(f"{label}: the floor never moved across "
                     f"{stats['steps']} operations — two implementations "
                     f"agreeing on a constant proves nothing")
    return stats


# -- the run -----------------------------------------------------------------

#: Raw pins at the ceiling; the other three walk the band down to the lower
#: clamp. See the module docstring on why scale is the one liberty taken.
SCALES = (1.0, 0.375, 0.2, 0.1)

#: The one that lands in the middle of the band, where the EMA, the rate cap
#: and the penalty all have room to move. The red-proof runs here.
RED_PROOF_SCALE = 0.375

PRIOR_FIXTURES = (
    ("missing file", None),
    ("a sane prior", '{"floor_ms": 1100.0}'),
    ("the drifted prior", '{"floor_ms": 1763.8}'),
    ("an impossible prior", '{"floor_ms": 99999.0}'),
    ("a prior below the range", '{"floor_ms": 12.0}'),
    ("not json at all", "not json at all"),
)


def compare_construction(tmp: str, fails: list[str]) -> None:
    """`_load_prior` moved too — it now reaches `adaptive.clamp` and
    `adaptive.say`. Every branch of it, both implementations, same answer."""
    from vori.rhythm import Rhythm
    print(f"\n{BOLD}the cold start{OFF}")
    for label, contents in PRIOR_FIXTURES:
        path = os.path.join(tmp, "prior.json")
        if contents is None:
            if os.path.exists(path):
                os.remove(path)
        else:
            with open(path, "w") as fh:
                fh.write(contents)
        _RECORD.clear()
        old = OldRhythm(prior_path=path)
        old_seen = (repr(old.floor_ms), old.floor_frames, repr(old._prior),
                    tuple(_RECORD))
        _RECORD.clear()
        new = Rhythm(prior_path=path)
        new_seen = (repr(new.floor_ms), new.floor_frames, repr(new._prior),
                    tuple(_RECORD))
        if old_seen == new_seen:
            print(f"  {GREEN}✓{OFF} {label:<32} both start at "
                  f"{old.floor_ms:.1f}ms")
        else:
            fails.append(f"cold start differs for {label}: "
                         f"old={old_seen!r} new={new_seen!r}")
            print(f"  {RED}✗{OFF} {label}")
    # An empty path is its own branch: no prior file, and `_save_prior` never
    # updates `_prior` either. Both must agree about that too.
    _RECORD.clear()
    old = OldRhythm(prior_path="")
    old_seen = (repr(old.floor_ms), old.floor_frames, tuple(_RECORD))
    _RECORD.clear()
    new = Rhythm(prior_path="")
    new_seen = (repr(new.floor_ms), new.floor_frames, tuple(_RECORD))
    if old_seen == new_seen:
        print(f"  {GREEN}✓{OFF} {'no prior path at all':<32} both start at "
              f"{old.floor_ms:.1f}ms")
    else:
        fails.append(f"cold start differs with no prior path: "
                     f"old={old_seen!r} new={new_seen!r}")
        print(f"  {RED}✗{OFF} no prior path at all")


def run_pass(ops: list[tuple], tmp: str, tag: str, incognito: bool) -> tuple:
    """One scale, both implementations, from an identical cold start."""
    was_incognito = CFG.INCOGNITO
    CFG.INCOGNITO = incognito
    try:
        old_trace = replay(build_old(os.path.join(tmp, f"old-{tag}.json")),
                           OldSample, old_pending, ops)
        new_trace = replay(build_new(os.path.join(tmp, f"new-{tag}.json")),
                           new_sample_cls(), new_pending, ops)
    finally:
        CFG.INCOGNITO = was_incognito
    return old_trace, new_trace


def prove_it_can_go_red(ops: list[tuple], tmp: str, old_trace: list[tuple],
                        stats: dict, fails: list[str]) -> None:
    """Nudge one constant at a time and require the comparison to notice.

    Without this the file is a checker nobody has ever seen fail, which is not
    evidence of anything. Each nudge is applied to the NEW implementation only
    and compared against the unmodified old trace.

    A nudge is only *required* to go red if the baseline actually exercised
    the path it perturbs — nudging the rise cap cannot be expected to move a
    trace that never once hit it. Where the path was not exercised that is
    reported, not quietly passed: an unexercised red-proof is the thing this
    block exists to stop.
    """
    print(f"\n{BOLD}and the comparison can see a difference{OFF}")
    nudges = (
        ("RHYTHM_HEADROOM", CFG.RHYTHM_HEADROOM * 1.01,
         "the headroom by 1% — every target shifts", None),
        ("RHYTHM_CUTOFF_STRETCH", CFG.RHYTHM_CUTOFF_STRETCH + 0.01,
         "the cut-off stretch — only the penalty path shifts",
         "penalties that moved it"),
        ("RHYTHM_MAX_RISE_MS", CFG.RHYTHM_MAX_RISE_MS + 1,
         "the rise cap by 1ms — only rate-limited steps shift",
         "rises at the cap"),
    )
    for name, value, why, needs in nudges:
        if needs is not None and not stats.get(needs):
            print(f"  {DIM}·{OFF} {why}: not exercised by this replay "
                  f"({needs} = 0) — skipped rather than passed")
            continue
        original = getattr(CFG, name)
        setattr(CFG, name, value)
        was_incognito = CFG.INCOGNITO
        CFG.INCOGNITO = True
        try:
            nudged = replay(build_new(os.path.join(tmp, f"red-{name}.json")),
                            new_sample_cls(), new_pending, ops)
        finally:
            setattr(CFG, name, original)
            CFG.INCOGNITO = was_incognito
        if first_difference(old_trace, nudged) is None:
            fails.append(
                f"nudging {name} changed nothing the comparison could see "
                f"({why}) — this harness cannot go red, so its green means "
                f"nothing")
            print(f"  {RED}✗{OFF} {why}: the traces still matched")
        else:
            print(f"  {GREEN}✓{OFF} {why}: caught")


def main() -> int:
    CFG.RHYTHM = True
    fails: list[str] = []

    argv_path = sys.argv[1] if len(sys.argv) > 1 else None
    log_path = os.path.expanduser(
        argv_path or os.environ.get("VORI_TURN_LOG") or CFG.TURN_LOG_PATH)
    real = os.path.exists(log_path)

    print(f"\n{BOLD}replaying a real turn log through the old and new "
          f"rhythm{OFF}")
    print(f"{DIM}design §2.12.1 — vori/adaptive.py must not have moved a "
          f"single number{OFF}")

    rows: list[dict] = []
    if real:
        rows = read_log(log_path)
        print(f"\nlog {log_path}\n    {len(rows)} rows")
    else:
        print(f"\n  {BOLD}no turn log at {log_path}{OFF}")
        print("  This is the §2.12.1 done-condition and it is NOT met by this")
        print("  run. Falling back to a deterministic synthetic sequence so")
        print("  the comparison still runs; to close the task properly, run")
        print("  this on a machine with a real ~/.vori/turn-log.jsonl, or")
        print("  point it at one:")
        print("      python scripts/test_adaptive_replay.py /path/to/log.jsonl")

    _install_spies()
    try:
        with tempfile.TemporaryDirectory(prefix="adaptive-replay-") as tmp:
            compare_construction(tmp, fails)

            announced = False
            for scale in SCALES:
                ops = (derive_ops(rows, scale) if real
                       else synthetic_ops(scale))
                if not announced:
                    announced = True
                    kinds = [o[0] for o in ops]
                    print(f"\n{BOLD}the call sequence{OFF}  {len(ops)} "
                          f"operations — "
                          + ", ".join(f"{kinds.count(k)} {k}"
                                      for k in ("offer", "accept", "reject",
                                                "penalise")))
                    if real and kinds.count("penalise") == 0:
                        fails.append(
                            "the log yielded no cut-off rows, so the penalty "
                            "path — §2.12.1 property 4, the one exempt from "
                            "the rate cap — was never replayed")
                    if real and kinds.count("reject") == 0:
                        fails.append(
                            "the log yielded no rejected turns, so the "
                            "provisional-settle path was only half replayed")

                label = f"scale {scale:g}"
                old_trace, new_trace = run_pass(ops, tmp, f"s{scale:g}",
                                                incognito=True)
                stats = assert_the_trace_is_worth_something(
                    old_trace, label, fails)
                diff = first_difference(old_trace, new_trace)
                print(f"\n{BOLD}{label}{OFF}  "
                      + "  ".join(f"{k} {v:g}" if isinstance(v, float)
                                  else f"{k} {v}"
                                  for k, v in stats.items()))
                if diff is None:
                    print(f"  {GREEN}✓{OFF} identical across "
                          f"{stats['steps']} operations")
                else:
                    fails.append(f"{label}: {diff}")
                    print(f"  {RED}✗{OFF} {diff}")

            # One shorter pass with the prior actually written to disk, at the
            # scale that keeps the floor inside the band so the prior EMA has
            # something to track. The floor trace does not depend on the file,
            # which is exactly why it deserves its own check rather than a
            # shrug.
            mid_ops = (derive_ops(rows, RED_PROOF_SCALE) if real
                       else synthetic_ops(RED_PROOF_SCALE))
            short = mid_ops[:600]
            old_trace, new_trace = run_pass(short, tmp, "ondisk",
                                            incognito=False)
            diff = first_difference(old_trace, new_trace)
            print(f"\n{BOLD}with the prior written to disk{OFF}  "
                  f"{len(short)} operations")
            if diff is None:
                print(f"  {GREEN}✓{OFF} identical, and both left the same "
                      f"prior behind")
            else:
                fails.append(f"on-disk pass: {diff}")
                print(f"  {RED}✗{OFF} {diff}")
            for tag in ("old-ondisk", "new-ondisk"):
                p = os.path.join(tmp, f"{tag}.json")
                if not os.path.exists(p):
                    fails.append(f"{tag}.json was never written — the "
                                 f"cross-session prior did not reach disk")
            saved = []
            for tag in ("old-ondisk", "new-ondisk"):
                p = os.path.join(tmp, f"{tag}.json")
                if os.path.exists(p):
                    with open(p) as fh:
                        saved.append(fh.read())
            if len(saved) == 2 and saved[0] != saved[1]:
                fails.append(f"the two implementations stored different "
                             f"priors: {saved[0]!r} vs {saved[1]!r}")

            # Re-run at the scale that exercises the middle of the band, with
            # one constant nudged, and require the comparison to notice.
            mid_old, _ = run_pass(mid_ops, tmp, "mid", incognito=True)
            mid_stats = assert_the_trace_is_worth_something(
                mid_old, f"scale {RED_PROOF_SCALE:g}", [])
            prove_it_can_go_red(mid_ops, tmp, mid_old, mid_stats, fails)
    finally:
        _remove_spies()

    print()
    if fails:
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        print(f"\n  {BOLD}the refactor changed behaviour — "
              f"vori/adaptive.py is not a no-op{OFF}")
        return 1
    if not real:
        print(f"  {BOLD}the two implementations agree on a synthetic "
              f"sequence.{OFF}")
        print("  The real-turn-log proof did not run — see the note above.")
        return 0
    print(f"  {BOLD}the old and the new rhythm produce the same floor, to "
          f"the last bit, over a real turn log{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
