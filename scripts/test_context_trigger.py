#!/usr/bin/env python3
"""should_swap must fire on the size of a window, not the depth of a turn.
Bug: `Turn.context_tokens`
(`cli_bridge.py:98-110`) is `cache_read + cache_creation + input_tokens` off
the end-of-turn `result` event, and that figure is the CLI's own cumulative
total across every internal API call the turn made — one turn that made 8
tool-use round trips can read as several times the size of any prompt the
model actually held. Measured over 173 real turns: 62 tripped the 160k
threshold on that summed figure; only 3 had a single window anywhere near
it. So compaction was being demanded on a third of all turns that did not
need it, and every one of those discarded the prompt cache for nothing.

The fix adds a second figure, accumulated as the turn's `assistant` events
stream in rather than read off the `result` at the end (the per-call number
is not observable any other way — `result` only ever carries the total):
`Turn.max_call_tokens`, the largest SINGLE call's prompt. `should_swap` now
tests that instead. The old cumulative figure is kept — in `Turn.
context_tokens`, in `Reading.tokens`, in the log's `"ctx"` column — beside
the new one, never replaced: every existing threshold was calibrated
against it, so it must survive the change.

What is asserted here:

  §1  A CLAUDE turn with eight small `assistant` calls, none individually
      near the threshold, whose SUM crosses it: `max_call_tokens` stays
      small, `context_tokens` (unchanged) reads the big cumulative number.
  §2  A CLAUDE turn with one call AT the threshold: `max_call_tokens` reads
      it correctly, and `context_tokens` still carries the same figure it
      always did — the result event's own handling is untouched.
  §3  Fed through `ContextMeter` the way `session.py` actually feeds it
      (`_note_turn_context`'s real fallback logic): §1's turn does NOT
      trigger a swap; §2's turn DOES. That pair is the whole point of the
      change — a "fix" that flipped the sign or swapped which figure
      `should_swap` reads would fail one half of it.
  §4  The log row for both turns carries "ctx" (unchanged) AND "ctx_max"
      (new), side by side — the row never lost the column it was
      calibrated on.
  §5  CODEX: `thread/tokenUsage/updated` can fire several times a turn, and
      the existing code overwrites `turn.cache_read`/`input_tokens` with
      whichever arrived last — so a call that happens to report LESS than
      an earlier one (Codex's own mid-turn compaction, a smaller follow-up
      tool call) would previously have been read as the size of the window.
      `max_call_tokens` must track the running MAX, not the latest write,
      while the existing overwrite-on-each-event fields are left exactly as
      they were.

Red-proof: reverting `should_swap` to test `self.tokens` instead of
`self.max_tokens` fails §3's first half (the eight-small-calls turn would
trigger) while leaving §1, §2, §4 and §5 green — proof this suite is
actually pinned to the trigger's signal and not just to the bookkeeping
around it.

Run: .venv/bin/python scripts/test_context_trigger.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("VORI_CTX_LOG", "0")

from vori import clock, context                    # noqa: E402
from vori.cli_bridge import ClaudeBridge, Turn      # noqa: E402
from vori.codex_bridge import CodexBridge           # noqa: E402
from vori.config import CFG                         # noqa: E402
from vori.session import VoiceSession               # noqa: E402

GREEN, RED, DIM, BOLD, OFF = (
    "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m")


def ok(msg: str) -> None:
    print(f"  {GREEN}✓{OFF} {msg}")


def bad(fails: list, msg: str) -> None:
    fails.append(msg)
    print(f"  {RED}✗{OFF} {msg}")


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        ok(good)
    else:
        bad(fails, wrong)
    return cond


# -- a real ClaudeBridge, subprocess replaced and nothing else -----------------


class FakeStdin:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, s: str) -> None:
        self.lines.append(s.strip())

    def flush(self) -> None:
        pass


def claude_bridge() -> ClaudeBridge:
    b = ClaudeBridge(on_text=lambda t: None)
    b.proc = SimpleNamespace(stdin=FakeStdin(), poll=lambda: None)
    return b


def assistant_event(*, cache_read: int = 0, cache_creation: int = 0,
                    input_tokens: int = 0, output_tokens: int = 0) -> dict:
    """One `assistant` stream event — one real API call, its own usage block."""
    return {
        "type": "assistant",
        "message": {
            "content": [],
            "usage": {
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_creation,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            },
        },
    }


def result_event(*, cache_read: int = 0, cache_creation: int = 0,
                 input_tokens: int = 0, output_tokens: int = 0) -> dict:
    """The end-of-turn event — carries the CLI's own cumulative total, which
    is exactly the figure `context_tokens` must keep reading unchanged."""
    return {
        "type": "result", "subtype": "success", "is_error": False,
        "total_cost_usd": 0.0, "duration_api_ms": 1,
        "usage": {"cache_read_input_tokens": cache_read,
                  "cache_creation_input_tokens": cache_creation,
                  "input_tokens": input_tokens, "output_tokens": output_tokens},
    }


def _soft() -> int:
    from vori import context
    return context.ContextMeter(log_path=os.devnull).threshold


def test_claude_eight_small_calls(fails: list) -> Turn:
    print(f"\n{BOLD}1. claude — eight small calls sum past the threshold, "
          f"none of them near it{OFF}")
    threshold = _soft()
    per_call = threshold // 8 + 1_000     # small on its own...

    b = claude_bridge()
    turn = b.send("go")
    for _ in range(8):
        b._handle(assistant_event(cache_read=per_call))
    cumulative = per_call * 8
    b._handle(result_event(cache_read=cumulative))

    check(fails, turn.context_tokens == cumulative and cumulative > threshold,
          f"...the cumulative figure crosses the threshold "
          f"({cumulative} > {threshold}) — untouched, and still what makes "
          f"the OLD trigger fire wrongly",
          f"test setup is wrong: cumulative {turn.context_tokens} did not "
          f"cross {threshold}")
    check(fails, turn.max_call_tokens == per_call and per_call < threshold,
          f"...but no single call came anywhere near it (largest call "
          f"{turn.max_call_tokens} of {threshold})",
          f"max_call_tokens read {turn.max_call_tokens}, expected the size "
          f"of one call ({per_call})")
    return turn


def test_claude_one_big_call(fails: list) -> Turn:
    print(f"\n{BOLD}2. claude — one call, on its own, at the threshold{OFF}")
    threshold = _soft()

    b = claude_bridge()
    turn = b.send("go")
    b._handle(assistant_event(cache_read=threshold))
    b._handle(result_event(cache_read=threshold))

    check(fails, turn.context_tokens == threshold,
          "...context_tokens (the cumulative figure) is untouched by this "
          "change — still exactly what the result event reported",
          f"context_tokens read {turn.context_tokens}, expected {threshold}")
    check(fails, turn.max_call_tokens == threshold,
          f"...and max_call_tokens reads the same call correctly "
          f"({turn.max_call_tokens})",
          f"a single {threshold}-token call was recorded as "
          f"{turn.max_call_tokens}")
    return turn


def test_should_swap_and_the_log(fails: list, small_calls_turn: Turn,
                                 big_call_turn: Turn) -> None:
    print(f"\n{BOLD}3-4. should_swap tests the window; the log keeps both "
          f"numbers{OFF}")

    class TurnStub:
        _first_text_at = None
        _ctxswap = None

        def __init__(self, path: str) -> None:
            self.meter = context.ContextMeter(log_path=path)
            self.ui = type("U", (), {"event": staticmethod(
                lambda *a, **k: None)})()

    was_ctxswap = CFG.CTXSWAP
    CFG.CTXSWAP = True
    was_log = CFG.CTX_LOG
    CFG.CTX_LOG = True
    try:
        # -- §1's turn, driven through the real hook, CTXSWAP_MIN_TURNS times
        path = os.path.join(tempfile.mkdtemp(prefix="vori-ctxtrigger-test-"),
                            "log.jsonl")
        stub = TurnStub(path)
        for _ in range(CFG.CTXSWAP_MIN_TURNS):
            VoiceSession._note_turn_context(
                stub, small_calls_turn, clock.now(), "payload", {}, True)
        due, why = stub.meter.should_swap()
        check(fails, not due,
              f"eight small calls summing past the threshold do NOT trigger "
              f"a swap ({why})",
              f"eight calls that never individually approached the "
              f"threshold still triggered a swap ({why}) — the trigger is "
              f"measuring turn depth again")

        rows = [json.loads(line) for line in open(path)]
        row = rows[-1]
        check(fails, row["ctx"] == small_calls_turn.context_tokens,
              "...and the log row still carries the cumulative figure under "
              "\"ctx\", unreplaced",
              f"\"ctx\" read {row.get('ctx')}, expected "
              f"{small_calls_turn.context_tokens}")
        check(fails, row["ctx_max"] == small_calls_turn.max_call_tokens,
              "...beside the new largest-single-call figure under "
              "\"ctx_max\"",
              f"\"ctx_max\" read {row.get('ctx_max')}, expected "
              f"{small_calls_turn.max_call_tokens}")

        # -- §2's turn, on a fresh meter
        path2 = os.path.join(tempfile.mkdtemp(prefix="vori-ctxtrigger-test-"),
                             "log.jsonl")
        stub2 = TurnStub(path2)
        for _ in range(CFG.CTXSWAP_MIN_TURNS):
            VoiceSession._note_turn_context(
                stub2, big_call_turn, clock.now(), "payload", {}, True)
        due2, why2 = stub2.meter.should_swap()
        check(fails, not due2 and "soft band" in why2
              and "largest call" in why2,
              f"one call at the soft floor is measured as the largest call "
              f"and, with no latency degradation, waits ({why2})",
              f"a single call at the soft floor misjudged ({due2}, {why2})")
        stub2.meter.max_tokens = stub2.meter.hard_threshold
        due3, why3 = stub2.meter.should_swap()
        check(fails, due3 and "largest call" in why3,
              f"one call at the hard ceiling DOES trigger a swap ({why3})",
              f"a single call at the hard ceiling failed to trigger ({why3})")
    finally:
        CFG.CTXSWAP = was_ctxswap
        CFG.CTX_LOG = was_log


# -- codex: the running max survives a smaller later call ----------------------


def codex_bridge() -> CodexBridge:
    b = CodexBridge.__new__(CodexBridge)
    b._lock = threading.Lock()
    b._turn_done = threading.Event()      # cleared: a turn is in flight
    b.session_id = "thread-1"
    b._turn_id = "turn-1"
    b._current = Turn(text_blocks=[], tool_calls=[])
    return b


def token_usage_event(*, cached: int, fresh: int, output: int = 0) -> dict:
    breakdown = {"cachedInputTokens": cached, "inputTokens": cached + fresh,
                "outputTokens": output}
    return {
        "method": "thread/tokenUsage/updated",
        "params": {"threadId": "thread-1", "turnId": "turn-1",
                  "tokenUsage": {"last": breakdown, "total": breakdown}},
    }


def test_codex_running_max(fails: list) -> None:
    print(f"\n{BOLD}5. codex — a later, smaller call cannot hide an earlier "
          f"peak{OFF}")

    b = codex_bridge()
    turn = b._current
    b._handle(token_usage_event(cached=140_000, fresh=10_000))   # peak: 150k
    b._handle(token_usage_event(cached=20_000, fresh=5_000))     # smaller

    check(fails, turn.max_call_tokens == 150_000,
          f"max_call_tokens keeps the earlier peak (150000), not the "
          f"last-written 25000 ({turn.max_call_tokens})",
          f"max_call_tokens read {turn.max_call_tokens} — a smaller later "
          f"call overwrote the peak instead of losing to it")
    check(fails, (turn.cache_read, turn.input_tokens) == (20_000, 5_000),
          "...while the existing fields still overwrite on every event, "
          "exactly as before — nothing about them changed",
          f"cache_read/input_tokens read "
          f"{(turn.cache_read, turn.input_tokens)}, expected the LAST "
          f"event's numbers (20000, 5000)")


def main() -> int:
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="test-ctxtrigger-")
    fails: list = []
    small = test_claude_eight_small_calls(fails)
    big = test_claude_one_big_call(fails)
    test_should_swap_and_the_log(fails, small, big)
    test_codex_running_max(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the trigger measures the window, not the turn{OFF}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
