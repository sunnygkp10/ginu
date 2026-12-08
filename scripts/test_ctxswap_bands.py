#!/usr/bin/env python
"""The two-band swap trigger.

Below the soft floor never; soft..hard only when this conversation's own
latency has degraded (median of last N vs baseline, factor AND margin);
at/above hard always. Spikes, the post-swap rebuild turns, zero-usage turns
and missing TTFTs must not move the verdict.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import context  # noqa: E402
from vori.config import CFG  # noqa: E402

import tempfile  # noqa: E402

os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="test-ctxbands-")
from vori import models  # noqa: E402

WINDOW = 1_000_000                    # the default model, declared
SOFT = int(WINDOW * CFG.CTXSWAP_SOFT_FRAC)
HARD = int(WINDOW * CFG.CTXSWAP_HARD_FRAC)
MID = (SOFT + HARD) // 2


def meter(mt: int, ttfts: list, skip_first: bool = True):
    """Turns at `mt` tokens. First two are rebuild turns unless skip_first
    is False (then they are ordinary)."""
    m = context.ContextMeter(log_path=os.devnull)
    m._model_key = lambda: "opus"
    m._base_key = "opus"
    for t in ttfts:
        m.record(context.Reading(tokens=mt, max_tokens=mt, ttft=t))
    return m


W = int(CFG.CTXSWAP_LAT_WARMUP)
# 2 rebuild turns, then the warm-up that sets the baseline at 1.0s
STEADY = [9.0, 9.0] + [1.0] * W
FAILS: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILS.append(msg)


def main() -> int:
    CFG.CTXSWAP = True
    m = meter(SOFT - 1, STEADY + [9.0] * 5)
    due, why = m.should_swap()
    check(not due and m.assess()["band"] == "below-soft", f"below soft never swaps ({why})")

    m = meter(MID, STEADY + [3.0] * 5)
    due, why = m.should_swap()
    a = m.assess()
    check(due and a["band"] == "soft" and a["ttft_median"] == 3.0
          and a["ttft_baseline"] == 1.0 and str(MID) in why and "3.00s" in why
          and "1.00s" in why, f"soft band + degraded latency swaps ({why})")

    m = meter(MID, STEADY + [1.4] * 5)
    check(not m.should_swap()[0], "under the ratio waits")

    m = meter(MID, STEADY + [1.0, 1.0, 30.0, 1.0, 1.0])
    check(not m.should_swap()[0], "one 30s spike does not fire")

    # uniformly slow model: 9s baseline, 9s steady — never fires, ever
    m = meter(MID, [20.0, 20.0] + [9.0] * (W + 30))
    a = m.assess()
    check(not a["due"] and a["ttft_baseline"] == 9.0,
          "a uniformly slow model (9s baseline, 9s steady) never fires")

    # a slow model degrading relative to itself does fire
    m = meter(MID, [20.0, 20.0] + [9.0] * W + [15.0] * 5)
    check(m.should_swap()[0], "slow model 9s -> 15s fires (ratio, not seconds)")

    # baseline unlearned: latency band cannot fire however slow
    m = meter(MID, [9.0, 9.0] + [1.0] * (W - 6) + [50.0] * 5)
    due, why = m.should_swap()
    check(not due and "not yet learned" in why, f"baseline unlearned: cannot fire ({why})")

    # hard ceiling: regardless, even with no baseline
    m = meter(HARD, [1.0] * 8)
    due, why = m.should_swap()
    check(due and m.assess()["band"] == "hard" and str(HARD) in why,
          f"hard ceiling swaps regardless of latency ({why})")

    # swap carries the baseline: only the 2 skip turns + window needed
    m = meter(MID, STEADY + [3.0] * 5)
    m.note_swap()
    check(m._lat == [] and m.assess()["ttft_baseline"] == 1.0,
          "note_swap clears the window but keeps the model's baseline")
    for t in [20.0, 20.0] + [3.0] * 5:
        m.record(context.Reading(tokens=MID, max_tokens=MID, ttft=t))
    for _ in range(int(CFG.CTXSWAP_MIN_TURNS)):
        m.record(context.Reading(tokens=MID, max_tokens=MID, ttft=3.0))
    a = m.assess()
    check(a["due"] and a["ttft_baseline"] == 1.0,
          "after a swap, latency can fire again without a fresh warm-up; "
          "rebuild turns stayed out")

    # model change: baseline dropped, relearned from the new model
    m = meter(MID, STEADY + [1.0] * 5)
    key = ["opus"]
    m._model_key = lambda: key[0]
    m._base_key = "opus"
    key[0] = "sonnet"
    m.record(context.Reading(tokens=MID, max_tokens=MID, ttft=8.0))
    check(m._base is None and m.assess()["ttft_baseline"] is None,
          "model change drops the old baseline")
    for _ in range(int(CFG.CTXSWAP_MIN_TURNS) + W + 5):
        m.record(context.Reading(tokens=MID, max_tokens=MID, ttft=8.0))
    a = m.assess()
    check(a["ttft_baseline"] == 8.0 and not a["due"],
          "...and relearns at the new model's pace (8s steady never fires)")

    # window-relative bands. 1M model at 160k: below the 20% floor, never.
    m = meter(160_000, STEADY + [9.0] * 5)
    a = m.assess()
    check(not a["due"] and a["band"] == "below-soft" and a["window"] == WINDOW
          and a["window_source"] == "declared",
          "1M-window model at 160k (16%) is under the floor: no swap even "
          "with degraded latency")
    m = meter(210_000, STEADY + [1.0] * 5)
    check(not m.should_swap()[0] and m.assess()["band"] == "soft",
          "1M-window model past the floor needs latency degradation")

    # 200k-window model (haiku) forced at 140k = 70%
    m = meter(140_000, STEADY)
    m._model_key = lambda: "haiku"
    m._base_key = "haiku"
    m._base = 1.0
    a = m.assess()
    check(a["due"] and a["band"] == "hard" and a["window"] == 200_000
          and a["fraction"] == 0.7,
          f"200k-window model at 140k is forced regardless of latency ({a['why']})")
    m = meter(139_999, STEADY)
    m._model_key = lambda: "haiku"
    check(m.assess()["band"] == "soft" and not m.assess()["due"],
          "...and 139,999 is not")

    # unknown model: smallest declared window, with a visible notice
    m = meter(0, [])
    m._model_key = lambda: "mystery-9"
    notices = []
    from vori import ui
    real = ui.event
    ui.event = lambda *a, **k: notices.append(a)
    try:
        m.max_tokens = 100_000
        m._turns_since_swap = 20
        a = m.assess()
        m.assess()
    finally:
        ui.event = real
    small = models.min_context_window()
    check(a["window"] == small and a["window_source"] == "fallback"
          and a["band"] == "hard" and len(notices) == 1
          and "mystery-9" in notices[0][1],
          f"unknown model falls back to the smallest declared window "
          f"({small}) with one notice naming it")

    # runtime-reported window beats the table, is tied to its model, and
    # survives a swap
    m = meter(50_000, STEADY)
    m.record(context.Reading(tokens=50_000, max_tokens=50_000, ttft=1.0,
                             context_window=200_000))
    a = m.assess()
    check(a["window"] == 200_000 and a["window_source"] == "reported"
          and a["band"] == "soft",
          "a reported window outranks the declared one")
    m.note_swap()
    check(m.assess()["window_source"] == "reported", "reported window survives a swap")
    m._model_key = lambda: "sonnet"
    check(m.assess()["window_source"] == "declared",
          "...and the in-memory report is dropped when the model changes")
    # the persisted per-model store
    import json as _json
    path = context._store_path()
    if os.path.exists(path):
        os.remove(path)               # earlier checks reported other models
    check(context.stored_window("haiku") == 200_000,
          "before any report, the window is known from the declared seed")
    m = context.ContextMeter(log_path=os.devnull)
    m._model_key = lambda: "haiku"
    notices = []
    m._notify = lambda msg: notices.append(msg)
    m.record(context.Reading(tokens=1000, max_tokens=1000, ttft=1.0,
                             context_window=200_000))
    check(not os.path.exists(path) and not notices,
          "a report equal to the stored value writes and says nothing")
    m.record(context.Reading(tokens=1000, max_tokens=1000, ttft=1.0,
                             context_window=500_000))
    check(_json.load(open(path)) == {"haiku": 500_000}
          and len(notices) == 1 and "200000 → 500000" in notices[0]
          and context.stored_window("haiku") == 500_000,
          f"a mismatch updates the store and logs old → new ({notices})")
    m2 = context.ContextMeter(log_path=os.devnull)
    m2._model_key = lambda: "haiku"
    check(m2.assess()["window"] == 500_000 and m2.assess()["window_source"] == "stored",
          "a fresh meter uses the stored value from turn one")
    m2._model_key = lambda: "brand-new"
    m2._notify = lambda msg: notices.append(msg)
    m2.record(context.Reading(tokens=1000, max_tokens=1000, ttft=1.0,
                              context_window=333_000))
    check(_json.load(open(path)).get("brand-new") == 333_000
          and "unknown → 333000" in notices[-1],
          "a new model is added to the store")
    os.remove(path)
    mu = {"claude-haiku-4-5": {"contextWindow": 200_000, "inputTokens": 9},
          "claude-opus-5-5": {"contextWindow": 1_000_000, "inputTokens": 1}}
    check(context.reported_window(mu, "opus") == 1_000_000
          and context.reported_window(mu, "") == 200_000
          and context.reported_window({}, "opus") == 0,
          "reported_window picks the running model's entry, else the busiest")

    # missing ttft + zero-usage turns are not counted
    m = meter(MID, STEADY)
    n = len(m._lat)
    for _ in range(6):
        m.record(context.Reading(tokens=MID, max_tokens=MID, ttft=None))
    for _ in range(6):
        m.record(context.Reading(tokens=0, max_tokens=0, ttft=40.0))
    check(m._lat == STEADY[2:][-len(m._lat):] and not m.should_swap()[0],
          "no-ttft and zero-usage turns neither count nor fire")

    m = meter(HARD, [1.0] * 3)
    check("since the last swap" in m.should_swap()[1] and not m.should_swap()[0],
          "min-turns gate still holds at the ceiling")
    m = meter(0, [1.0] * 10)
    check("no usage reported" in m.should_swap()[1], "no-usage refusal holds")

    f = meter(MID, STEADY + [3.0] * 5).swap_facts()
    check({"max_tokens", "since_swap", "band", "ttft_median", "ttft_baseline",
                    "window", "window_source", "fraction"} == set(f)
          and f["since_swap"] == len(STEADY) + 5, f"swap_facts fields ({f})")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
