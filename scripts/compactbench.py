#!/usr/bin/env python3
"""Numbers, not vibes, for whatever vori does with a growing conversation.

Drives the REAL `ctxswap.SwapController` and the REAL `context.ContextMeter`
against two REAL `claude` processes — nothing here reimplements or edits the
swap mechanism, it only calls the same methods `scripts/test_ctxswap.py`
already calls directly (`_begin`, `_try_swap`) and the same contract methods
the real `VoiceSession` provides (`swap_gap`, `swap_yield`,
`swap_build_bridge`, `swap_install`). This is the offline test's fakes,
swapped for the real subprocess.

Three families of number, all from `scripts/compactbench_fixture.py`:

  TOKENS    — context size per turn (cache_read + cache_creation +
              input_tokens), so the reset at the swap boundary is visible.
  LATENCY   — wall-clock per turn, split into time-to-first-token and total,
              so a claimed "roughly 3s by turn 30, all of it history" shape
              can be read off real numbers rather than taken on trust.
  CONTINUITY — three planted facts (a number, a filename, a decision and its
              reason), probed for after the swap. Scored CORRECT / WRONG /
              MISSING — a confident wrong answer is a worse failure than an
              honest gap, so they are never collapsed into one bucket.

Tool use is disabled on both processes (`--disallowedTools "*"`), which means
the "go and check the transcript" escape hatch `docs`/`prompts.py` describes
is not exercised here — continuity is measured on the seed's fidelity alone,
which is the stricter of the two questions and the one this suite exists to
answer. The transcript path handed to the replacement is real but unread.

    python scripts/compactbench.py                        # baseline, swap path
    python scripts/compactbench.py --filler 26             # a longer run
    python scripts/compactbench.py --model opus             # pricier, closer
                                                              # to production
    python scripts/compactbench.py --json out.json          # for diffing
    python scripts/compactbench.py --strategy compaction    # the seam; fails
                                                              # loudly until
                                                              # that task
                                                              # reports a flag

Costs real API money — every turn is a live call. Default model is `sonnet`:
representative of a real thinking model, far cheaper than the `opus` vori
actually runs the main conversation on. Pass `--model opus` for a like-for-
like run once cost is not the concern.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import clock, context, ctxswap, prompts  # noqa: E402
from vori.cli_bridge import ClaudeBridge  # noqa: E402
from vori.config import CFG  # noqa: E402

import compactbench_fixture as fixture  # noqa: E402

GREEN, RED, YELLOW, DIM, BOLD, OFF = (
    "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[1m", "\033[0m")

VERDICT_COLOR = {fixture.CORRECT: GREEN, fixture.WRONG: RED,
                 fixture.MISSING: YELLOW}


# -- the strategy seam ---------------------------------------------------------
#
# The compaction task reports a config flag name that turns the new path on.
# Nothing to point at yet, so "compaction" fails loudly rather than silently
# benchmarking the swap path under a new label. Wire the flag name in here —
# and nowhere else — the moment it lands.
COMPACTION_FLAG = None   # e.g. "COMPACTION" once the other task names it


def resolve_strategy(name: str) -> None:
    if name == "swap":
        return
    if name == "compaction":
        if COMPACTION_FLAG is None or not hasattr(CFG, COMPACTION_FLAG):
            raise SystemExit(
                "strategy 'compaction' has no config flag wired up yet — "
                "set COMPACTION_FLAG at the top of this file to the name "
                "the compaction task reports, once it exists. Run with "
                "--strategy swap in the meantime.")
        setattr(CFG, COMPACTION_FLAG, True)
        return
    raise SystemExit(f"unknown strategy {name!r}")


# -- the session shim ----------------------------------------------------------
#
# Exactly the methods ctxswap.SwapController is allowed to call, plus the
# handful of attributes they read — the same contract scripts/test_ctxswap.py
# documents on its FakeSession, wired to real ClaudeBridge processes instead
# of fakes.


def _default_bridge_factory(model: str, system_prompt: str) -> ClaudeBridge:
    return ClaudeBridge(on_text=lambda t: None, model=model,
                        disallow_tools=True, system_prompt=system_prompt)


def _default_summariser_factory() -> ClaudeBridge:
    # The summary role's model, as the real session builds it — the note is
    # no longer written by the process being replaced (ctxswap).
    return ClaudeBridge(on_text=lambda t: None, model="haiku",
                        disallow_tools=True,
                        system_prompt=prompts.SUMMARISER_SYSTEM)


class LiveSession:
    """The surface `ctxswap.SwapController` is allowed to reach for. Real
    `ClaudeBridge` processes by default; `bridge_factory` is the one seam
    that lets `scripts/test_compactbench.py` drive this exact class with a
    `FakeBridge` instead, with no live model and no network.

    It is not only methods: the controller also reads `_session_id` when it
    files the handover note into session history, so this stand-in carries
    one too. It is prefixed, because a bench run is not a session and a row
    that escapes into real history must be obviously identifiable as ours."""

    def __init__(self, bridge, model: str, system_prompt: str,
                 transcript_path: str, meter: context.ContextMeter,
                 bridge_factory=_default_bridge_factory,
                 summariser_factory=_default_summariser_factory):
        self.bridge = bridge
        self._model = model
        self._system_prompt = system_prompt
        self._bridge_factory = bridge_factory
        self._summariser_factory = summariser_factory
        self.meter = meter
        self._busy = threading.Lock()
        self._shutdown = threading.Event()
        self._warming = False
        self._transcript_path = transcript_path
        self._session_started_at = clock.wall()
        self._session_id = "compactbench-" + datetime.now().strftime(
            "%Y%m%d-%H%M%S")
        self.logged: list[str] = []
        self.built: list = []

    def _log(self, line: str) -> None:
        self.logged.append(line)

    def swap_gap(self):
        return True, ""

    def swap_yield(self) -> bool:
        return False

    def swap_build_summariser(self):
        return self._summariser_factory()

    def swap_build_bridge(self):
        b = self._bridge_factory(self._model, self._system_prompt)
        self.built.append(b)
        return b

    def swap_install(self, bridge) -> None:
        self._log("replacement installed")


# -- driving one turn -----------------------------------------------------------


@dataclass
class TurnRecord:
    index: int
    phase: str            # "plant" | "filler" | "probe"
    prompt: str
    reply: str
    ctx_tokens: int
    cache_read: int
    cache_creation: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    ttft: float
    total: float


def send_turn(meter: context.ContextMeter, bridge: ClaudeBridge, index: int,
             phase: str, text: str, timeout: float = 120.0) -> TurnRecord:
    first_token_at: dict = {}

    def on_text(t: str) -> None:
        first_token_at.setdefault("at", clock.now())

    bridge.on_text = on_text
    sent_at = clock.now()
    turn = bridge.send(text)
    result = bridge.wait_for_turn(timeout=timeout, turn=turn)
    done_at = clock.now()
    if result is None or result.is_error:
        raise RuntimeError(
            f"turn {index} ({phase}) did not come back cleanly: {result}")
    ttft = first_token_at.get("at", done_at) - sent_at
    total = done_at - sent_at
    meter.record(context.Reading(
        tokens=result.context_tokens,
        max_tokens=result.max_call_tokens or result.context_tokens,
        cache_read=result.cache_read,
        cache_creation=result.cache_creation,
        input_tokens=result.input_tokens, output_tokens=result.output_tokens,
        ttft=ttft, kind=context.USER))
    return TurnRecord(index=index, phase=phase, prompt=text,
                      reply=result.full_text.strip(),
                      ctx_tokens=result.context_tokens,
                      cache_read=result.cache_read,
                      cache_creation=result.cache_creation,
                      input_tokens=result.input_tokens,
                      output_tokens=result.output_tokens,
                      cost_usd=result.cost_usd, ttft=ttft, total=total)


# -- the run --------------------------------------------------------------------


BENCH_SYSTEM_PROMPT = (
    "You are a plain conversational assistant inside compactbench, a "
    "measurement harness for vori's context-management mechanism. Reply in "
    "one or two short plain sentences — no markdown, no lists, no code "
    "blocks. This is a text conversation; just answer directly.\n"
    + prompts.CONTINUITY
)


def run(args: argparse.Namespace, bridge_factory=_default_bridge_factory,
       quiet: bool = False,
       summariser_factory=_default_summariser_factory) -> dict:
    out = (lambda *a, **k: None) if quiet else print
    resolve_strategy(args.strategy)

    meter = context.ContextMeter(log_path=args.ctx_log)
    old_bridge = bridge_factory(args.model, BENCH_SYSTEM_PROMPT)
    old_bridge.start()
    session = LiveSession(bridge=old_bridge, model=args.model,
                          system_prompt=BENCH_SYSTEM_PROMPT,
                          transcript_path=args.transcript_path, meter=meter,
                          bridge_factory=bridge_factory,
                          summariser_factory=summariser_factory)
    controller = ctxswap.SwapController(session)

    records: list[TurnRecord] = []
    idx = 0

    def do(phase: str, text: str) -> TurnRecord:
        nonlocal idx
        idx += 1
        rec = send_turn(meter, session.bridge, idx, phase, text)
        controller.note_turn(text, rec.reply)
        records.append(rec)
        return rec

    out(f"{BOLD}compactbench{OFF} — strategy={args.strategy} "
          f"model={args.model}\n")

    out(f"{BOLD}1. planting {len(fixture.FACTS)} facts{OFF}")
    for fact in fixture.FACTS:
        rec = do("plant", fact.plant)
        out(f"   turn {rec.index:>2}  {fact.key:<10} ctx={rec.ctx_tokens:>6} "
              f"ttft={rec.ttft:.2f}s")

    filler_turns = fixture.filler(args.filler)
    out(f"\n{BOLD}2. {len(filler_turns)} filler turns, unrelated topic{OFF}")
    for text in filler_turns:
        rec = do("filler", text)
        out(f"   turn {rec.index:>2}  filler     ctx={rec.ctx_tokens:>6} "
              f"ttft={rec.ttft:.2f}s")

    out(f"\n{BOLD}3. forcing the swap (the real /swap path — arms it, the "
          f"controller decides the rest){OFF}")
    swap_t0 = clock.now()
    controller.request(f"compactbench ({args.strategy})")
    controller._begin(controller._forced or "compactbench")
    if controller.state != ctxswap.READY:
        raise RuntimeError(
            f"swap did not reach READY (state={controller.state}) — the "
            f"handover or the replacement build failed; nothing to score")
    seed_took = clock.now() - swap_t0
    swapped = controller._try_swap()
    if not swapped:
        raise RuntimeError("swap reached READY but _try_swap did not commit")
    swap_took = clock.now() - swap_t0
    out(f"   handover + build: {seed_took:.2f}s · full swap: "
          f"{swap_took:.2f}s")

    out(f"\n{BOLD}4. probing the {len(fixture.FACTS)} planted facts on the "
          f"replacement{OFF}")
    probe_recs: dict[str, TurnRecord] = {}
    for fact in fixture.FACTS:
        rec = do("probe", fact.probe)
        probe_recs[fact.key] = rec
        verdict = fixture.score(fact, rec.reply)
        color = VERDICT_COLOR[verdict]
        out(f"   {fact.key:<10} {color}{verdict:<8}{OFF} "
              f"— {rec.reply[:80]!r}")

    old_bridge_dead = threading.Event()

    def _cleanup():
        try:
            for b in session.built:
                if b is not session.bridge:
                    b.stop()
            session.bridge.stop()
        finally:
            old_bridge_dead.set()

    threading.Thread(target=_cleanup, daemon=True).start()
    old_bridge_dead.wait(timeout=10)

    return {
        "strategy": args.strategy,
        "model": args.model,
        "records": records,
        "swap": {"seed_and_build_s": seed_took, "full_swap_s": swap_took},
        "facts": [
            {"key": f.key, "kind": f.kind, "probe": f.probe,
             "required": f.required, "reply": probe_recs[f.key].reply,
             "verdict": fixture.score(f, probe_recs[f.key].reply)}
            for f in fixture.FACTS
        ],
        "swap_turn_index": len(fixture.FACTS) + len(filler_turns),
    }


# -- the report -----------------------------------------------------------------


def render(result: dict) -> str:
    lines = []
    lines.append(f"\n{BOLD}== TOKENS & LATENCY per turn =={OFF}")
    lines.append(f"{'turn':>4}  {'phase':<7} {'ctx tok':>8} {'ttft':>7} "
                 f"{'total':>7} {'cost $':>8}")
    boundary = result["swap_turn_index"]
    for rec in result["records"]:
        lines.append(f"{rec.index:>4}  {rec.phase:<7} {rec.ctx_tokens:>8} "
                     f"{rec.ttft:>6.2f}s {rec.total:>6.2f}s "
                     f"{rec.cost_usd:>8.4f}")
        if rec.index == boundary:
            lines.append(f"{DIM}     {'—' * 8}  swap boundary  {'—' * 8}{OFF}")

    pre = [r for r in result["records"] if r.index <= boundary]
    post = [r for r in result["records"] if r.index > boundary]
    total_cost = sum(r.cost_usd for r in result["records"])
    lines.append(f"\n{BOLD}== summary =={OFF}")
    lines.append(f"turns: {len(result['records'])} · swap at turn {boundary} "
                 f"· total cost ${total_cost:.4f}")
    if pre:
        lines.append(f"pre-swap  ctx tok: {pre[0].ctx_tokens} → "
                     f"{pre[-1].ctx_tokens} · ttft: {pre[0].ttft:.2f}s → "
                     f"{pre[-1].ttft:.2f}s")
    if post:
        lines.append(f"post-swap ctx tok: {post[0].ctx_tokens} → "
                     f"{post[-1].ctx_tokens} · ttft: {post[0].ttft:.2f}s → "
                     f"{post[-1].ttft:.2f}s")
    lines.append(f"handover + build: {result['swap']['seed_and_build_s']:.2f}s "
                 f"· full swap (incl. catch-up): "
                 f"{result['swap']['full_swap_s']:.2f}s")
    if len(pre) >= 30:
        lines.append(f"turn 1–10 median ttft: "
                     f"{_median(t.ttft for t in pre[:10]):.2f}s · "
                     f"turn 21–30 median ttft: "
                     f"{_median(t.ttft for t in pre[20:30]):.2f}s "
                     f"(the 'roughly 3s by turn 30' claim)")
    else:
        lines.append(f"{DIM}not enough pre-swap turns ({len(pre)}) to "
                     f"evaluate the turn-30 latency claim — rerun with "
                     f"--filler {30 - 3} or more{OFF}")

    lines.append(f"\n{BOLD}== CONTINUITY =={OFF}")
    for f in result["facts"]:
        color = VERDICT_COLOR[f["verdict"]]
        lines.append(f"{f['kind']:<10} {color}{f['verdict']:<8}{OFF} "
                     f"expected={f['required']}")
        lines.append(f"  {DIM}probe: {f['probe']}{OFF}")
        lines.append(f"  reply: {f['reply'][:120]!r}")
    correct = sum(1 for f in result["facts"] if f["verdict"] == fixture.CORRECT)
    lines.append(f"\ncontinuity score: {correct}/{len(result['facts'])} facts "
                 f"survived the swap")
    return "\n".join(lines)


def _median(values) -> float:
    values = sorted(values)
    n = len(values)
    if n == 0:
        return float("nan")
    mid = n // 2
    return values[mid] if n % 2 else (values[mid - 1] + values[mid]) / 2


def _to_jsonable(result: dict) -> dict:
    out = dict(result)
    out["records"] = [vars(r) for r in result["records"]]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--strategy", choices=("swap", "compaction"),
                    default="swap")
    ap.add_argument("--model", default="sonnet",
                    help="haiku/sonnet/opus/fable — default sonnet, cheap "
                         "and representative; pass opus for a like-for-like "
                         "run against the production MAIN role")
    ap.add_argument("--filler", type=int, default=20,
                    help="filler turns before the swap is forced (default "
                         "20 → 23 pre-swap turns with the 3 planted facts)")
    ap.add_argument("--json", dest="json_out", default=None)
    ap.add_argument("--ctx-log", dest="ctx_log",
                    default="/tmp/compactbench-ctx-log.jsonl")
    ap.add_argument("--transcript-path", dest="transcript_path",
                    default="/tmp/compactbench/session.md")
    args = ap.parse_args()

    result = run(args)
    print(render(result))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(_to_jsonable(result),
                                                   indent=1))
        print(f"\nwrote {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
