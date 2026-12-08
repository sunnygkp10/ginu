#!/usr/bin/env python3
"""swapstall F10: a stall that leaves a trace.
Keep-warm gives up, and the room sits dead with an owned stream free and
nothing in any log to say anything is wrong. When keep-warm gives up while an
owned
stream is free, that is a suspected stall: write one `stall_suspected` row
to the context log and raise an owned-work nudge. Once per exhaustion — a
real turn re-arms it with the budget — and never when nothing is free.

Run:  python scripts/test_keepwarm_stall.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time as _time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-keepwarm-stall-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import clock, outbound, pause, session as session_mod  # noqa: E402
from vori.config import CFG                                      # noqa: E402
from vori.session import VoiceSession                            # noqa: E402

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.DIAGNOSTICS = False
CFG.KEEPWARM = True
CFG.KEEPWARM_S = 0.02
CFG.KEEPWARM_WAIT_S = 1.0

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class FastTime:
    """`time` with a 5-second sleep that takes 10ms, for the loop only."""

    def __getattr__(self, name):
        return getattr(_time, name)

    @staticmethod
    def sleep(_s):
        _time.sleep(0.01)


session_mod.time = FastTime()

NOW = _time.time()
sdir = os.path.join(os.environ["VORI_HOME"], "vault", "streams")


def write_stream(slug: str) -> None:
    os.makedirs(sdir, exist_ok=True)
    path = os.path.join(sdir, f"{slug}.md")
    with open(path, "w") as f:
        f.write(f"---\nname: Design system\nslug: {slug}\nkind: loose\n"
                f"project: ''\nstate: owned\nowned_at: {NOW - 86400}\n"
                f"parked_at: 0.0\ndone_at: 0.0\ndone_when: ''\n"
                f"touched_at: {NOW - 86400}\n---\n\nDesign system\n")
    os.utime(path, (NOW - 86400, NOW - 86400))


def make_session():
    pause.clear()
    sess = VoiceSession(no_ears=True)
    sess.mouth = SimpleNamespace(is_speaking=False, muted=False,
                                 first_audio_at=None)
    sent = []
    sess.bridge = SimpleNamespace(
        alive=True,
        send=lambda text: sent.append(text) or len(sent),
        wait_for_turn=lambda timeout=None, turn=None: "ok",
        interrupt=lambda: None)
    sess._sent = sent
    sess._last_turn_at = clock.now() - 1000
    sess._last_warm_at = clock.now() - 1000
    rows = []
    sess.meter.event = lambda name, **f: rows.append((name, f))
    sess._rows = rows
    pushed = []
    real = sess._outbound.push

    def spy(*a, **k):
        pushed.append(k.get("tag", ""))
        return real(*a, **k)
    sess._outbound.push = spy
    sess._pushed = pushed
    return sess


def run_keepwarm(sess, seconds):
    t = threading.Thread(target=sess._keepwarm_loop, daemon=True)
    t.start()
    _time.sleep(seconds)
    sess._shutdown.set()
    t.join(timeout=3)


try:
    print("\n\033[1mkeep-warm gives up with an owned stream free\033[0m")
    write_stream("design-system")
    sess = make_session()
    run_keepwarm(sess, 2.0)
    check("keep-warm spent its whole budget", sess._warm_pings,
          CFG.KEEPWARM_MAX)
    stalls = [r for r in sess._rows if r[0] == "stall_suspected"]
    check("exactly one stall_suspected row was written", len(stalls), 1)
    check("an owned-work nudge was queued",
          [t for t in sess._pushed if t.startswith("nightwatch:owned:")],
          ["nightwatch:owned:design-system"])

    print("\n\033[1mnothing free, nothing to suspect\033[0m")
    for f in os.listdir(sdir):
        os.remove(os.path.join(sdir, f))
    sess = make_session()
    run_keepwarm(sess, 2.0)
    check("budget still spent", sess._warm_pings, CFG.KEEPWARM_MAX)
    check("no row and no nudge when the register is empty",
          ([r for r in sess._rows if r[0] == "stall_suspected"],
           sess._pushed), ([], []))
finally:
    pause.clear()

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
