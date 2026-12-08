#!/usr/bin/env python3
"""Does the end-of-turn floor track how the user is actually talking, right now?
There is no good fixed value for end-of-turn silence. How long someone pauses
mid-thought is a property of their state in the moment — thinking hard stretches
the gaps, reeling off something known compresses them, tired stretches them,
energetic shrinks them — so the floor is measured from the user's own speech over a
rolling window rather than picked. `vori/rhythm.py` is the estimate; this is the
proof it moves in the right direction, at a usable speed, and cannot be talked
into moving the wrong way.
The last part is the one worth the file. An estimate that learns from every
utterance would learn hardest from the ones produced while it was cutting the user
off — and speech produced while being interrupted is fast, flat and compressed,
because they are racing to finish before it happens again. Feed that back as the user's
baseline and the floor shortens, which cuts them off sooner, which compresses them
further. It is a positive feedback loop that converges precisely on the
complaint. So contaminated samples are excluded, and the cut-off case is
inverted rather than merely dropped.

    .venv/bin/python scripts/test_rhythm.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.rhythm import Rhythm, Sample  # noqa: E402

# Two ways of talking, as pause distributions. Both sit comfortably inside
# RHYTHM_MIN/MAX_FLOOR_MS so the movement under test is the estimate's and not
# the clamp's.
SLOW = [200.0, 300.0, 400.0, 600.0, 700.0, 900.0]     # thinking it through
FAST = [80.0, 90.0, 110.0, 150.0, 160.0, 250.0]       # rattling along


def utterance(gaps: list[float], voiced_ms: float = 2000.0,
              total_ms: float = 3000.0) -> Sample:
    return Sample(gaps_ms=list(gaps), voiced_ms=voiced_ms, total_ms=total_ms)


def feed(r: Rhythm, gaps: list[float], n: int) -> float:
    """n clean utterances of the same shape. Returns the resulting floor."""
    for _ in range(n):
        r.accept(r.offer(utterance(gaps)))
    return r.floor_ms


def fresh() -> Rhythm:
    # No prior file: this measures the live estimate, not the disk.
    return Rhythm(prior_path="")


def main() -> int:
    CFG.RHYTHM = True
    fails: list[str] = []
    cold = float(CFG.END_OF_TURN_SILENCE_MS)

    print(f"\nwindow {CFG.RHYTHM_WINDOW} utterances · adapt {CFG.RHYTHM_ADAPT} · "
          f"p{CFG.RHYTHM_PERCENTILE} x{CFG.RHYTHM_HEADROOM} headroom · "
          f"clamp {CFG.RHYTHM_MIN_FLOOR_MS}–{CFG.RHYTHM_MAX_FLOOR_MS}ms · "
          f"cut-off x{CFG.RHYTHM_CUTOFF_STRETCH}")
    print(f"cold start {cold:.0f}ms   slow p90 {SLOW[-1]:.0f}ms   "
          f"fast p90 {FAST[-1]:.0f}ms")

    # -- 1. long pauses stretch the floor ------------------------------------
    print("\n\033[1m1. the user starts pausing — the floor stretches\033[0m")
    r = fresh()
    slow_floor = feed(r, SLOW, 6)
    print(f"   {cold:.0f}ms → {slow_floor:.0f}ms after 6 slow utterances")
    if slow_floor <= cold:
        fails.append(f"long pauses did not stretch the floor "
                     f"({cold:.0f} → {slow_floor:.0f}ms)")
    else:
        print(f"  \033[32m✓\033[0m +{slow_floor - cold:.0f}ms — it waits longer "
              "because the user is taking longer")

    # -- 2. fast clipped speech shrinks it ------------------------------------
    print("\n\033[1m2. the user picks up the pace — the floor shrinks\033[0m")
    fast_floor = feed(r, FAST, 6)
    print(f"   {slow_floor:.0f}ms → {fast_floor:.0f}ms after 6 fast utterances")
    if fast_floor >= slow_floor:
        fails.append(f"fast speech did not shrink the floor "
                     f"({slow_floor:.0f} → {fast_floor:.0f}ms)")
    else:
        print(f"  \033[32m✓\033[0m −{slow_floor - fast_floor:.0f}ms — snappier, "
              "because the user is being snappier")

    # -- 3. and it comes back --------------------------------------------------
    print("\n\033[1m3. the energy drops again — it recovers\033[0m")
    print("   (this is why the window is rolling and within-session: a lifetime")
    print("    average would have smeared 1 and 2 into one number that fits")
    print("    neither, which is exactly the fixed value being replaced)")
    back = feed(r, SLOW, 6)
    print(f"   {fast_floor:.0f}ms → {back:.0f}ms")
    if back <= fast_floor:
        fails.append(f"the floor did not recover when the pauses returned "
                     f"({fast_floor:.0f} → {back:.0f}ms)")
    else:
        print(f"  \033[32m✓\033[0m +{back - fast_floor:.0f}ms, back near "
              f"{slow_floor:.0f}ms")

    # -- 4. THE ONE THAT MATTERS ----------------------------------------------
    print("\n\033[1m4. a run of cut-offs must NOT shorten the floor\033[0m")
    print("   (when it cuts the user off the user speaks defensively — faster, fewer")
    print("    pauses, compressing to get the words out. Learn from that and")
    print("    the floor shortens, which cuts the user off sooner, which compresses")
    print("    the user further. The loop converges on the complaint.)")
    r2 = fresh()
    settled = feed(r2, SLOW, 6)
    print(f"   settled at {settled:.0f}ms on clean speech")

    before = r2.floor_ms
    for _ in range(3):
        # Exactly the poisoned shape: we cut the user off, and the speech that
        # follows is their compressed, defensive rhythm. If `penalise` merely
        # dropped the sample this would be flat; if it accepted it, this would
        # fall off a cliff.
        token = r2.offer(utterance(FAST))
        r2.penalise(token)
    after = r2.floor_ms
    print(f"   {before:.0f}ms → {after:.0f}ms after 3 cut-offs")
    if after < before:
        fails.append(
            f"three cut-offs SHORTENED the floor ({before:.0f} → {after:.0f}ms)"
            " — the estimate is training on its own failure, which is the"
            " runaway this whole mechanism exists to prevent")
    elif after == before:
        fails.append(f"cut-offs left the floor unchanged ({after:.0f}ms) — "
                     "dropping the sample is not enough; being told we are "
                     "talking over the user is evidence the floor is too short")
    else:
        print(f"  \033[32m✓\033[0m +{after - before:.0f}ms — it treats being "
              "told 'you cut me off' as the measurement it is")

    # ...and it is not a ratchet. Once the floor is long enough to stop cutting
    # the user off, clean samples resume and pull it back down.
    print("\n   …and it relaxes again once the cutting-off stops")
    relaxed = feed(r2, FAST, 8)
    print(f"   {after:.0f}ms → {relaxed:.0f}ms after 8 clean fast utterances")
    if relaxed >= after:
        fails.append("the floor never came back down after the cut-offs — a "
                     "one-way ratchet ends with every turn waiting the maximum")
    else:
        print("  \033[32m✓\033[0m not a ratchet")

    # -- 5. barge-ins never enter the estimate at all -------------------------
    print("\n\033[1m5. barge-ins are refused at the source\033[0m")
    print("   ('when people interrupt, they interrupt faster' — interrupting")
    print("    speech is urgent and clipped by nature and is not the user's")
    print("    conversational rhythm)")
    ears = Ears(on_utterance=lambda *a, **k: None)
    clean_token = ears._offer_rhythm([10, 20], 60, 90, was_barge=False)
    barge_token = ears._offer_rhythm([10, 20], 60, 90, was_barge=True)
    print(f"   clean utterance → token {clean_token}, "
          f"barge-in → token {barge_token}")
    if barge_token != 0:
        fails.append("a barge-in was offered to the rhythm estimate — the ears "
                     "are the only layer that still knows it was one")
    elif clean_token == 0:
        fails.append("a clean utterance was refused as well — the filter is "
                     "not discriminating, it is just off")
    else:
        print("  \033[32m✓\033[0m only the clean one was offered")

    # -- 6. rejected samples are inert ----------------------------------------
    print("\n\033[1m6. echo, strangers and noise move nothing\033[0m")
    r3 = fresh()
    base = feed(r3, SLOW, 6)
    for _ in range(5):
        r3.reject(r3.offer(utterance(FAST)))
    if r3.floor_ms != base:
        fails.append(f"rejected samples moved the floor "
                     f"({base:.0f} → {r3.floor_ms:.0f}ms)")
    else:
        print(f"  \033[32m✓\033[0m five rejected samples, floor still "
              f"{base:.0f}ms")

    # -- 7. the window really is rolling --------------------------------------
    print("\n\033[1m7. the window forgets\033[0m")
    r4 = fresh()
    feed(r4, SLOW, CFG.RHYTHM_WINDOW)
    feed(r4, FAST, CFG.RHYTHM_WINDOW)
    inside = [g for s in r4._window for g in s.gaps_ms]
    if any(g in SLOW and g not in FAST for g in inside):
        fails.append(f"slow-era gaps survived {CFG.RHYTHM_WINDOW} newer "
                     "utterances — the window is not rolling")
    else:
        print(f"  \033[32m✓\033[0m nothing older than {CFG.RHYTHM_WINDOW} "
              f"utterances remains ({len(inside)} gaps held)")

    # -- 8. the prior is a cold start, not the estimate ------------------------
    print("\n\033[1m8. the cross-session prior is left behind quickly\033[0m")
    print("   (it exists to make the first minute sane, and nothing more — a")
    print("    stored lifetime average is the smearing this replaces)")
    r5 = fresh()
    trail = [feed(r5, SLOW, 1) for _ in range(4)]
    print("   " + " → ".join(f"{v:.0f}" for v in [cold, *trail]) + "ms")
    target = trail[-1]
    if abs(target - cold) < abs(target - trail[0]):
        fails.append("after four utterances the floor is still closer to the "
                     "cold-start prior than to the user's measured rhythm")
    else:
        print("  \033[32m✓\033[0m four real utterances outweigh the prior")

    print(f"\n\033[1msummary\033[0m  {Rhythm(prior_path='').describe()}")
    if fails:
        print()
        for f in fails:
            print(f"  \033[31m✗\033[0m {f}")
        return 1
    print("  \033[1mthe floor follows the user, and cannot be taught to chase "
          "its own mistakes\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
