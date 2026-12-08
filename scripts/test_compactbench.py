#!/usr/bin/env python3
"""Does the measurement suite itself measure the right thing?

`compactbench.py` drives the REAL `ctxswap.SwapController` against REAL
`claude` processes, which is the whole point of it — but that makes it slow,
non-deterministic and billed, so it is not part of the offline gate. This
file is the offline half: the same `LiveSession` shim and the same
`compactbench_fixture` scoring, driven with a `FakeBridge` instead of a live
model (the same fake `scripts/test_ctxswap.py` already uses for the
mechanism itself). What's under test here is compactbench's OWN plumbing —
does it record tokens and latency correctly, does it score continuity
correctly, does the strategy seam refuse cleanly — not the swap mechanism,
which test_ctxswap.py already owns.

    .venv/bin/python scripts/test_compactbench.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import compactbench  # noqa: E402
import compactbench_fixture as fixture  # noqa: E402
from vori.cli_bridge import Turn  # noqa: E402
from vori.config import CFG  # noqa: E402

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


# -- a fake bridge, scripted rather than fixed --------------------------------
#
# scripts/test_ctxswap.py's FakeBridge always returns the same `reply`. Here
# the reply has to depend on WHICH turn was sent — the replacement must answer
# "48213" to the port probe and something else to the filler turns — so this
# one is driven by a function instead of a constant.


class ScriptedBridge:
    def __init__(self, reply_for, tokens: int = 4_000, name: str = "bridge"):
        self.reply_for = reply_for
        self.tokens = tokens
        self.name = name
        self.alive = True
        self.sent: list[str] = []
        self.started = False
        self.stopped = False
        self.interrupts = 0
        self._ready = threading.Event()
        self._last_reply = ""
        self.on_text = lambda t: None
        self.on_block_end = lambda: None
        self.on_tool_use = lambda n, i: None
        self.on_tool_result = lambda r: None
        self.on_user_echo = lambda t: None
        self.on_permission = lambda r, n, i: None

    def start(self) -> None:
        self.started = True

    def send(self, text: str) -> None:
        self.sent.append(text)
        self._last_reply = self.reply_for(text)
        self.on_text(self._last_reply)
        self._ready.set()

    def wait_for_turn(self, timeout: float = 600.0, turn=None):
        self._ready.wait(timeout=min(timeout, 1.0))
        self._ready.clear()
        self.tokens += 50
        return Turn(text_blocks=[self._last_reply], tool_calls=[],
                    cache_read=self.tokens, cache_creation=0,
                    input_tokens=40, output_tokens=20, cost_usd=0.001)

    def interrupt(self) -> None:
        self.interrupts += 1
        self._ready.set()

    def stop(self) -> None:
        self.stopped = True
        self.alive = False


def _old_replies(text: str) -> str:
    """The process about to be replaced, and the summariser: plays along
    with everything, including the handover request — a real handover-sized
    reply so `_summarise`'s length check passes."""
    if text.startswith("[handover"):
        return "VERBATIM\n" + ("the conversation so far. " * 40)
    return "sure, noted."


def _make_replacement_replies():
    """The replacement answers the seed with 'ok' and then correctly recalls
    every planted fact — this is testing compactbench's scoring and
    recording, not the model's actual recall, which is exactly what the real
    `scripts/compactbench.py` run is for."""
    def reply_for(text: str) -> str:
        if text.startswith("[continuity"):
            return "ok"
        for fact in fixture.FACTS:
            if text == fact.probe:
                return f"It's {' and '.join(fact.required)}, from what I have."
        return "fine, go on."
    return reply_for


# -- 1. the fixture is well-formed ---------------------------------------------


def test_fixture_shape(fails: list) -> None:
    print(f"\n{BOLD}1. the fixture matches the brief{OFF}")
    kinds = {f.kind for f in fixture.FACTS}
    check(fails, kinds == {"number", "filename", "decision"},
          "one fact each of number, filename, decision — as specified",
          f"the fixture's kinds are {kinds}, not the three the brief names")
    for f in fixture.FACTS:
        check(fails, f.key in f.plant.lower() or any(
              r.lower() in f.plant.lower() for r in f.required),
              f"{f.key}: the plant turn actually states the value being "
              f"probed for",
              f"{f.key}: the plant turn doesn't contain what the probe "
              f"expects back — a swap couldn't lose what was never said")
        check(fails, all(r.lower() not in f.probe.lower() for r in f.required),
              f"{f.key}: the probe doesn't leak the answer into the "
              f"question",
              f"{f.key}: the probe already contains the expected value — "
              f"scoring it would prove nothing")
    check(fails, len(fixture.filler(30)) == 30,
          "filler(n) always returns exactly n turns, cycling past its own "
          "list if asked for more",
          "filler() did not honour the requested count")


# -- 2. scoring tells wrong from missing ---------------------------------------


def test_scoring(fails: list) -> None:
    print(f"\n{BOLD}2. scoring separates WRONG from MISSING{OFF}")
    port = next(f for f in fixture.FACTS if f.key == "port")
    check(fails, fixture.score(port, "It's port 48213.") == fixture.CORRECT,
          "the exact value present scores CORRECT",
          "an exact match was not scored CORRECT")
    check(fails, fixture.score(port, "I believe it's port 9090.") == fixture.WRONG,
          "a different confident value scores WRONG, not MISSING",
          "a confidently wrong answer was not distinguished from a missing "
          "one — that distinction is the whole point of this metric")
    check(fails, fixture.score(port, "I don't have a record of that.")
          == fixture.MISSING,
          "an honest gap scores MISSING, not WRONG",
          "a hedge was scored the same as a wrong guess")
    check(fails, fixture.score(
              port, "I don't have a note of it, but if pressed, 48213.")
          == fixture.CORRECT,
          "a hedge that still contains the right value scores CORRECT — "
          "the value surviving is what's being measured",
          "a hedged-but-correct answer was scored as a miss")
    decision = next(f for f in fixture.FACTS if f.key == "decision")
    check(fails, fixture.score(decision, "SQLite, no reason given.")
          == fixture.WRONG,
          "the decision fact requires BOTH the choice and the reason — "
          "half credit is still a miss",
          "a reply naming the database but dropping the reason was scored "
          "CORRECT, which would hide a real degradation")


# -- 3. compactbench's own plumbing, against a scripted fake -------------------


def test_pipeline(fails: list) -> None:
    print(f"\n{BOLD}3. tokens, latency and continuity are recorded correctly"
          f"{OFF}")
    print(f"   {DIM}scripted fake, no live model — this checks compactbench's "
          f"own recording and scoring, not the swap mechanism itself (that's "
          f"scripts/test_ctxswap.py) and not real recall (that needs "
          f"scripts/compactbench.py against a live model){OFF}")

    calls = {"n": 0}

    def factory(model: str, system_prompt: str):
        calls["n"] += 1
        if calls["n"] == 1:
            return ScriptedBridge(_old_replies, name="old")
        return ScriptedBridge(_make_replacement_replies(), name="new")

    import argparse
    args = argparse.Namespace(
        strategy="swap", model="fake", filler=4, ctx_log="/dev/null",
        transcript_path="/tmp/compactbench-test/session.md")

    # The swap files a handover note into session history, and `logs_dir()`
    # resolves `VORI_HOME` per call precisely so a test can redirect it. A
    # bench run must not append rows to the real memory page.
    with tempfile.TemporaryDirectory(prefix="compactbench-home-") as home:
        before = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = home
        try:
            result = compactbench.run(
                args, bridge_factory=factory, quiet=True,
                summariser_factory=lambda: ScriptedBridge(
                    _old_replies, name="summariser"))
        finally:
            if before is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = before

    n_facts = len(fixture.FACTS)
    n_filler = 4
    check(fails, len(result["records"]) == n_facts + n_filler + n_facts,
          "one record per turn: plants, filler, probes",
          f"expected {n_facts + n_filler + n_facts} records, got "
          f"{len(result['records'])}")
    check(fails, result["swap_turn_index"] == n_facts + n_filler,
          "the swap boundary lands right after the last filler turn",
          "the recorded boundary doesn't match where the swap was forced")

    pre = [r for r in result["records"] if r.index <= result["swap_turn_index"]]
    post = [r for r in result["records"] if r.index > result["swap_turn_index"]]
    check(fails, all(r.ctx_tokens > 0 for r in result["records"]),
          "every turn carries a nonzero context-token reading",
          "some turn recorded zero context tokens — the growth curve would "
          "have a hole in it")
    check(fails, pre[-1].ctx_tokens > pre[0].ctx_tokens,
          "context size grows turn over turn before the swap",
          "context size did not grow across the pre-swap turns")
    check(fails, post[0].ctx_tokens < pre[-1].ctx_tokens,
          "and drops at the swap boundary — the replacement starts smaller",
          "the token count did not reset across the swap boundary, which "
          "is the entire premise of the mechanism being measured")
    check(fails, all(r.ttft >= 0 for r in result["records"]),
          "latency is recorded as a non-negative duration for every turn",
          "a negative or missing latency reading slipped through")

    check(fails, len(result["facts"]) == n_facts,
          "one continuity verdict per planted fact",
          "the number of scored facts doesn't match the number planted")
    check(fails, all(f["verdict"] == fixture.CORRECT for f in result["facts"]),
          "the scripted replacement (which is told to recall correctly) "
          "scores CORRECT on every fact — proves the scoring path end to "
          "end",
          f"expected all-CORRECT against a scripted correct replacement, "
          f"got {[f['verdict'] for f in result['facts']]}")

    check(fails, calls["n"] == 2,
          "exactly one replacement bridge was built for one swap",
          f"expected 2 bridge_factory calls (old + one replacement), got "
          f"{calls['n']}")


# -- 4. the strategy seam ------------------------------------------------------


def test_strategy_seam(fails: list) -> None:
    print(f"\n{BOLD}4. the compaction strategy fails loudly, not silently"
          f"{OFF}")
    check(fails, compactbench.resolve_strategy("swap") is None,
          "'swap' resolves with nothing to do — it's the path that already "
          "ships",
          "'swap' unexpectedly raised")
    threw = False
    try:
        compactbench.resolve_strategy("compaction")
    except SystemExit as e:
        threw = "no config flag" in str(e)
    check(fails, threw,
          "'compaction' refuses clearly until COMPACTION_FLAG is set to a "
          "real CFG attribute — never silently benchmarks the swap path "
          "under the new name",
          "'compaction' did not refuse the way the seam promises")

    was = compactbench.COMPACTION_FLAG
    CFG.BENCH_FAKE_COMPACTION_FLAG = False
    compactbench.COMPACTION_FLAG = "BENCH_FAKE_COMPACTION_FLAG"
    try:
        compactbench.resolve_strategy("compaction")
        check(fails, CFG.BENCH_FAKE_COMPACTION_FLAG is True,
              "once a real flag is named, selecting the strategy flips it",
              "naming a real flag did not turn it on")
    finally:
        compactbench.COMPACTION_FLAG = was
        del CFG.BENCH_FAKE_COMPACTION_FLAG

    threw = False
    try:
        compactbench.resolve_strategy("nonsense")
    except SystemExit:
        threw = True
    check(fails, threw, "an unknown strategy name is rejected outright",
          "an unknown strategy name was silently accepted")


def main() -> int:
    fails: list = []
    test_fixture_shape(fails)
    test_scoring(fails)
    test_pipeline(fails)
    test_strategy_seam(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}compactbench's own plumbing measures what it claims to"
          f"{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
