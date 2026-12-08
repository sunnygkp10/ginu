#!/usr/bin/env python3
"""The launch sequence: stages that animate honestly, verdicts that read
gracefully, and a probe that is a signature sound without ceasing to be a
measurement.

The failure this guards: a startup that narrates
itself in implementation terms and then goes silent for a 26-second model
load looks like a technical glitch, and a probe chime that varies between
launches would move the AEC self-check's own goalposts.

Run:  .venv/bin/python scripts/test_stage.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from prompt_toolkit.output import DummyOutput

from vori import coupling, ui

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def iface() -> ui.Interface:
    # DummyOutput marks the harness path: `stage()` must refuse to animate,
    # because a spinner writing raw \r at a captured stream is exactly the
    # kind of dishonest animation the animate-guard exists to stop.
    return ui.Interface(on_line=lambda t: None, output=DummyOutput())


print("\n  launch sequence\n")

# -- a stage under the harness is two plain lines, nothing moving ------------
i = iface()
st = i.stage("testing the speakers")
check("the harness gets the plain path, not the spinner", st._animate, False)
check("opening a stage prints its label", any(
    "testing the speakers" in t for _, t in i.lines), True)
check("...no spinner thread exists to leak", hasattr(st, "_thread"), False)

st.done()
verdict = i.lines[-1][1]
check("a clean finish closes with the ✔ verdict", "✔" in verdict, True)
check("...naming the stage it closes", "testing the speakers" in verdict, True)

# -- done() is idempotent, and __exit__ never overrules an explicit verdict --
i = iface()
with i.stage("warming up the voice") as st:
    st.fail("switching to earphones mode")
check("an explicit fail inside the block survives the context exit",
      sum(1 for _, t in i.lines if "✗" in t), 1)
check("...and no ✔ line contradicts it afterwards",
      any("✔" in t for _, t in i.lines), False)

i = iface()
with i.stage("sharpening the ears"):
    pass
check("a clean block exit rules ✔ on its own", "✔" in i.lines[-1][1], True)

# -- an exception becomes a graceful ✗, and still propagates -----------------
i = iface()
raised = False
try:
    with i.stage("waking claude"):
        raise RuntimeError("boom")
except RuntimeError:
    raised = True
check("an exception inside a stage still propagates", raised, True)
check("...but the screen shows a graceful ✗, not a stopped spinner",
      any("✗" in t and "waking claude" in t for _, t in i.lines), True)
# "that didn't go to plan"
# used to be the whole line, so whatever broke a boot stage never reached
# the one line the screen actually showed — audit finding §1 #4. The
# verdict now carries `type(exc).__name__: exc`, the same shape
# `ears.py:644`'s user-facing failure lines already use.
check("...and the exception text reaches the verdict line, named",
      any("RuntimeError: boom" in t for _, t in i.lines), True)

# -- the slow suffix, driven by the clock, and note() overriding it ----------
i = iface()
st = i.stage("testing the speakers")
check("a fresh stage has no suffix", st._suffix(), "")
st._t0 -= ui.Stage._SLOW_AFTER + 1
check("a slow stage admits it out loud",
      "taking a little longer" in st._suffix(), True)
st.note("retrying the launch")
check("a caller's note wins over the generic slow line",
      st._suffix(), " — retrying the launch")

# elapsed time appears on the verdict only once it's the interesting fact
st.done()
check("a slow stage's verdict carries its elapsed seconds",
      any(c.isdigit() for c in i.lines[-1][1]), True)
i = iface()
st = i.stage("quick one")
st.done()
check("a fast stage's verdict stays clean — no time suffix",
      any(c.isdigit() for c in i.lines[-1][1]), False)

# -- the animate-guard: every reason to hold still, checked one at a time ----
i = ui.Interface(on_line=lambda t: None)      # no injected output
i._session = object()                          # ...but a live prompt session
check("a stage never animates once the prompt session owns the screen",
      i.stage("late stage")._animate, False)

_term = os.environ.get("TERM")
os.environ["TERM"] = "dumb"
try:
    j = ui.Interface(on_line=lambda t: None)
    check("a dumb terminal gets the plain path",
          j.stage("plain stage")._animate, False)
finally:
    os.environ["TERM"] = _term if _term is not None else "xterm"

# -- the signature probe: designed, deterministic, still a measurement -------
a = coupling._probe_signal(0.5, 24_000)
b = coupling._probe_signal(0.5, 24_000)
check("the probe is deterministic — same signal every launch",
      bool(np.array_equal(a, b)), True)
check("the probe is the length it was asked for", len(a), 12_000)
check("it stays well below speaking level (peak 0.25)",
      round(float(np.max(np.abs(a))), 2) <= 0.25, True)

# The noise bed must survive the chime: subtract the best-fit projection of
# the deterministic signal onto pure tones and there is still broadband
# energy left. Cheap proxy: the signal is not perfectly periodic — its
# autocorrelation away from zero stays clearly under 1.
ac = np.correlate(a, a, mode="full")
mid = len(ac) // 2
side = float(np.max(np.abs(ac[mid + 200: mid + 2000]))) / float(ac[mid])
check("the noise bed survives — the probe is nowhere near a pure tone",
      side < 0.9, True)

# The swell: the envelope rises from silence and returns to it, so it is
# heard as a chime, not a click.
edge = int(0.02 * 24_000)
check("the probe swells in from near-silence",
      float(np.max(np.abs(a[:edge]))) < 0.1, True)
check("...and fades back out at the end",
      float(np.max(np.abs(a[-edge:]))) < 0.1, True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
