#!/usr/bin/env python3
""""did the user hear it?" was never recorded.
`TaskRecord.reported_at` was only ever reset, so the unpause digest used the
pause start (`updated_at >= since`) as its stand-in for "new to the user". A task
that failed four minutes BEFORE the pause was therefore dropped from the
digest and never heard.
  1. A task that failed 4 minutes before the pause is named by the digest.
  2. News delivered in a turn the user could hear stamps `reported_at` on the
     record: the via_model branch of `_deliver_outbound`, and the fold. A
     silent (paused) turn does not.
  3. A task the user has already heard is not repeated by the next digest, and the
     digest itself stamps what it tells them.

Run:  python scripts/test_reportedat.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from dataclasses import asdict
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_tmp = tempfile.mkdtemp(prefix="vori-reportedat-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import outbound, pause, tasks                  # noqa: E402
from vori.config import CFG                              # noqa: E402
from vori.session import VoiceSession                    # noqa: E402

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.DIAGNOSTICS = False

_ok: list[bool] = []


def check(name, got, want=True):
    ok = got == want
    _ok.append(ok)
    print(("  ok  " if ok else "FAIL  ") + name)
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def session():
    pause.clear()
    s = VoiceSession(no_ears=True)
    s.mouth = SimpleNamespace(
        is_speaking=False, muted=False, first_audio_at=None,
        delivery_fault=lambda: "", silent_for=float("inf"),
        has_salvage=False, cut_remaining=None, output_level=0.0,
        playback_position=None, say=lambda t: None,
        stop=lambda salvage=False: None, duck=lambda: None,
        unduck=lambda: None, stop_bed=lambda: None, play_audio=lambda a: None,
        resume=lambda: None, drop_salvage=lambda: None,
        mark_turn_start=lambda: None)
    s.sent = []
    s._send_turn = lambda text, *a, **k: s.sent.append((text, k))
    s._log = lambda *a, **k: None
    s._start_resume_delivery = lambda since, **k: None
    store = tasks.TaskStore(root=tempfile.mkdtemp(dir=_tmp))
    s._pool = SimpleNamespace(store=store, get=lambda label: None)
    return s, store


def save(store, label, status, age):
    """A terminal record whose last write was `age` seconds ago."""
    rec = tasks.TaskRecord(label=label, status=status, pid=1,
                           spawned_at=1.0, summary=f"{label} summary")
    store.save(rec)
    rec = store.load(label)
    rec.updated_at = time.time() - age
    with open(os.path.join(store.root, f"{label}.json"), "w") as f:
        json.dump(asdict(rec), f)
    return store.load(label)


print("\n1. a failure from just before the pause is in the unpause digest")
sess, store = session()
save(store, "appbuild", tasks.FAILED, age=240)
sess._set_paused(True, "test")
since = sess._pause_started_at
sess._set_paused(False, "test")
msg = sess._resume_digest(since, lead="you just unpaused")
check("the digest names appbuild", msg is not None and "'appbuild'" in msg)
check("the digest stamps what it told the user",
      store.load("appbuild").reported_at > 0)
sess._set_paused(True, "test")
since2 = sess._pause_started_at
sess._set_paused(False, "test")
again = sess._resume_digest(since2, lead="you just unpaused")
check("the next digest does not repeat it",
      again is None or "'appbuild'" not in again)

print("\n2. delivery stamps reported_at, but only in a turn the user could hear")
sess, store = session()
for label in ("heard", "silent", "folded"):
    save(store, label, tasks.FINISHED, age=30)


def push(label):
    sess._outbound.push(
        f"the '{label}' task finished", source=outbound.TASK, priority=10,
        tag=label, via_model=True, ttl=0.0, ref="finished")
    return sess._outbound.take_folded()[0]


sess._deliver_outbound(push("heard"))
check("a spoken via_model delivery stamps the record",
      store.load("heard").reported_at > 0)
sess._deliver_outbound(push("silent"), silent=True)
check("a silent (paused) delivery does not",
      store.load("silent").reported_at, 0.0)
sess._outbound.push(
    "the 'folded' task finished", source=outbound.TASK, priority=10,
    tag="folded", via_model=True, ttl=0.0, ref="finished")
text = sess._fold_pending_outbound()
check("the fold carried it", "folded" in text)
check("the fold stamps the record", store.load("folded").reported_at > 0)

print()
sys.exit(0 if all(_ok) else 1)
