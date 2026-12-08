#!/usr/bin/env python3
"""The per-microphone matcher, row by row (per-mic plan T5, §4.3).

Synthetic unit vectors at exact cosines — no encoder. The bug this fixes:
the same voice at 0.62 on a mic its print was not recorded on, refused by
the single strict 0.70 line. Under `judge` it is accepted on the fallback
line, a stranger at 0.40 still is not, a mic with its own print uses only
that print, an unkeyed machine stays strict, and the pre-Whisper line is
never stricter than the post-Whisper one.

Run:  .venv/bin/python scripts/test_owner_matcher.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes as F  # noqa: E402

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402

check = F.check
A, B = F.unit(1), F.unit(2)


def store(*prints) -> owner.OwnerPrints:
    p = owner.OwnerPrints(os.path.join(F.scratch_dir(), "owner.json"))
    for key, vec, loo in prints:
        p.install(vec, n=5, loo_median=loo, key=key, label=key)
    return p


print("\n\033[1m1. the reported failure: the same voice on another mic\033[0m")
two = store(("mic-a", A, 0.95), ("mic-b", B, 0.95))
cross = F.vec_at(A, 0.62, seed=1)
single = store((owner.UNKNOWN_KEY, A, 0.95))
check("today's single strict rule refuses 0.62 (the bug)",
      single.verify(cross)[0], False)
v = two.judge(cross, "mic-c")
check("a mic with no print: 0.62 accepted under fallback", v.accepted)
check("...judged by the print it is closest to, in fallback mode",
      (v.print_key, v.mode), ("mic-a", owner.MODE_FALLBACK))
check("...held to 0.55 (0.70 - 0.15)", round(v.threshold, 4), 0.55)
check("...the score reported is the real one", round(v.score, 4), 0.62)
v = single.judge(cross, "mic-c")
check("a migrated v1 print works as a fallback on any keyed mic",
      (v.accepted, v.print_key, v.mode), (True, "unknown", owner.MODE_FALLBACK))

stranger = F.vec_at(A, 0.40, seed=2)
check("a stranger at 0.40: refused under fallback", two.judge(stranger, "mic-c").accepted,
      False)
check("...and under the old strict rule", single.verify(stranger)[0], False)

print("\n\033[1m2. a mic with its own print uses only that print\033[0m")
own = F.vec_at(A, 0.94, seed=3)
v = two.judge(own, "mic-a")
check("own mic at 0.94: accepted, mode own",
      (v.accepted, v.mode, v.print_key), (True, owner.MODE_OWN, "mic-a"))
decoy = F.vec_at(B, 0.95, seed=4)       # matches B, ~0 against A
v = two.judge(decoy, "mic-a")
check("a voice matching the OTHER mic's print is refused on this mic",
      (v.accepted, v.print_key), (False, "mic-a"))
check("own mic at 0.62 is refused: no fallback where a print exists",
      two.judge(cross, "mic-a").accepted, False)

print("\n\033[1m3. legacy, unreadable and nothing at all\033[0m")
legacy = owner.OwnerPrints(os.path.join(F.scratch_dir(), "owner.json"))
legacy._entries = {"mic-a": owner.PrintEntry("mic-a", "A", None, guided=False,
                                              raw_embedding=A.tolist())}
v = legacy.judge(own, "mic-a")
check("legacy only: never a candidate — abstains (accepts)",
      (v.accepted, v.mode), (True, owner.MODE_ABSTAIN))
mixed = store(("mic-b", B, 0.95))
mixed._entries["mic-a"] = owner.PrintEntry("mic-a", "A", None, guided=False,
                                           raw_embedding=A.tolist())
v = mixed.judge(own, "mic-a")
check("a legacy print on this mic is not 'its own print': fallback to the others",
      (v.mode, v.print_key, v.accepted), (owner.MODE_FALLBACK, "mic-b", False))
v = store().judge(own, "mic-a")
check("no prints: abstain", (v.accepted, v.mode), (True, owner.MODE_ABSTAIN))

print("\n\033[1m4. a machine that can't tell mics apart stays strict\033[0m")
v = single.judge(cross, None)
check("unkeyed + unknown print: 0.62 refused at the strict 0.70",
      (v.accepted, v.mode, round(v.threshold, 2)),
      (False, owner.MODE_UNKEYED, 0.70))
v = two.judge(cross, None)
check("unkeyed, no unknown print: best of all, still strict",
      (v.accepted, v.print_key, v.mode), (False, "mic-a", owner.MODE_UNKEYED))
check("unkeyed: the owner at 0.94 is accepted", two.judge(own, None).accepted)

print("\n\033[1m5. lines: the floor, and pre-Whisper never stricter\033[0m")
loose = store(("mic-a", A, 0.70))       # own line 0.55
v = loose.judge(F.vec_at(A, 0.49, seed=5), "mic-c")
check("loose print: fallback line held at the 0.50 floor",
      (round(v.threshold, 2), v.accepted), (0.50, False))
check("...0.51 passes it", loose.judge(F.vec_at(A, 0.51, seed=6), "mic-c").accepted)
v = two.judge(own, "mic-a", pre_asr=True)
check("pre-ASR own line: min(OWNER_GATE_THRESHOLD, own)",
      round(v.threshold, 2), min(CFG.OWNER_GATE_THRESHOLD, 0.70))
v = two.judge(cross, "mic-c", pre_asr=True)
check("pre-ASR fallback line: max(floor, 0.60 - 0.15)", round(v.threshold, 2), 0.50)

violations = []
saved = (CFG.OWNER_FALLBACK_MARGIN, CFG.OWNER_GATE_THRESHOLD)
try:
    for margin in (0.05, 0.10, 0.15, 0.25):
        for gate in (0.50, 0.60, 0.70):
            CFG.OWNER_FALLBACK_MARGIN, CFG.OWNER_GATE_THRESHOLD = margin, gate
            for loo in (0.62, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 1.0):
                p = store(("mic-a", A, loo))
                for mic in ("mic-a", "mic-c", None):
                    post = p.judge(own, mic).threshold
                    pre = p.judge(own, mic, pre_asr=True).threshold
                    if pre > post + 1e-9:
                        violations.append((margin, gate, loo, mic, pre, post))
finally:
    CFG.OWNER_FALLBACK_MARGIN, CFG.OWNER_GATE_THRESHOLD = saved
check("pre-ASR line never above post-ASR, over a grid of loo, margin, gate, mic",
      violations, [])

sys.exit(F.finish("owner matcher"))
