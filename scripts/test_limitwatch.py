#!/usr/bin/env python3
"""limitwatch: parsed-time path, probe path, re-hit backoff, restart
persistence, and the engines' real output shapes (scripts/fixtures/limits).

Run: python scripts/test_limitwatch.py   (or pytest)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from vori import limitwatch as lw   # noqa: E402

FIX = os.path.join(ROOT, "scripts", "fixtures", "limits")
DENVER = ZoneInfo("America/Denver")
NOW = datetime(2026, 10, 11, 23, 56, tzinfo=DENVER).timestamp()
RESET_AT = datetime(2026, 10, 12, 16, 15, tzinfo=DENVER).timestamp()
MSG = "You've hit your session limit · resets 4:15pm (America/Denver)"


class Rig:
    def __init__(self, path=None, probe=None):
        self.path = path or os.path.join(tempfile.mkdtemp(), "limitwatch.json")
        self.t = NOW
        self.fired = []
        self.probes = []
        self.answer = probe if probe is not None else lw.ProbeResult(None, None, "n/a")
        self.w = self.make()

    def make(self):
        def probe(platform):
            self.probes.append(platform)
            return self.answer
        return lw.LimitWatcher(self.path, clock=lambda: self.t, probe=probe,
                               on_reset=lambda p, pause, why: self.fired.append((p, list(pause.labels), pause.main)),
                               log=lambda m: None)


def test_parsed_time_waits_then_resumes():
    r = Rig()
    pause = r.w.note_hit("claude", MSG, label="auth", main=True)
    assert pause.wake_at == RESET_AT + lw.MARGIN_S, pause.wake_at
    assert pause.source == lw.PARSED
    r.t = RESET_AT - 60
    assert r.w.tick() == [] and r.fired == [] and r.probes == []
    r.t = RESET_AT + lw.MARGIN_S + 1
    assert r.w.tick() == ["claude"]
    assert r.fired == [("claude", ["auth"], True)], r.fired
    assert "claude" not in r.w.pauses


def test_parsed_time_is_verified_by_probe_when_it_can_say():
    r = Rig(probe=lw.ProbeResult(False, None, "still limited"))
    r.w.note_hit("claude", MSG, label="a")
    r.t = RESET_AT + lw.MARGIN_S + 1
    assert r.w.tick() == [] and r.fired == []     # the clock was wrong; do not resume blind
    assert r.w.pauses["claude"].source == lw.PROBING


def test_probe_path_when_no_time_stated():
    r = Rig(probe=lw.ProbeResult(False, None, "limited"))
    p = r.w.note_hit("gemini", "quota exhausted", label="docs")
    assert p.source == lw.PROBING and p.wake_at == NOW + lw.PROBE_EVERY_S
    r.t = p.wake_at
    assert r.w.tick() == [] and r.probes == ["gemini"]
    first = r.w.pauses["gemini"].wake_at
    assert first > r.t + lw.PROBE_EVERY_S          # grows, does not hammer
    assert first - r.t <= lw.PROBE_CAP_S
    r.answer = lw.ProbeResult(True, None, "ok")
    r.t = first
    assert r.w.tick() == ["gemini"] and r.fired[0][:2] == ("gemini", ["docs"])


def test_probe_that_learns_the_reset_reschedules_to_it():
    r = Rig(probe=lw.ProbeResult(False, NOW + 7200, "codex says 2h"))
    r.w.note_hit("codex", "usage limit")
    r.t = NOW + lw.PROBE_EVERY_S
    r.w.tick()
    p = r.w.pauses["codex"]
    assert p.source == lw.STRUCTURED and p.wake_at == NOW + 7200 + lw.MARGIN_S


def test_probing_is_capped():
    r = Rig(probe=lw.ProbeResult(None, None, "unknown"))
    r.w.note_hit("gemini", "quota")
    for _ in range(lw.MAX_PROBES + 2):
        r.t = r.w.pauses["gemini"].wake_at if "gemini" in r.w.pauses else r.t
        r.w.tick()
    assert r.fired and len(r.probes) == lw.MAX_PROBES


def test_probe_that_raises_degrades_to_probing():
    r = Rig()
    r.w._probe = lambda p: (_ for _ in ()).throw(RuntimeError("no binary"))
    r.w.note_hit("gemini", "quota")
    r.t += lw.PROBE_EVERY_S
    assert r.w.tick() == []
    assert r.w.pauses["gemini"].attempts == 1


def test_rehit_backs_off_instead_of_retrying():
    r = Rig()
    r.w.note_hit("claude", MSG, label="a")
    r.t = RESET_AT + lw.MARGIN_S + 1
    assert r.w.tick() == ["claude"]
    r.t += 20                                          # the resumed task dies at once
    p = r.w.note_hit("claude", "usage limit", label="a")
    assert p.rehits == 1 and p.source == lw.BACKOFF
    first_wait = p.wake_at - r.t
    assert first_wait >= lw.PROBE_EVERY_S * 2
    r.t += 5
    assert r.w.tick() == []                            # not retried at the old time
    r.answer = lw.ProbeResult(True)
    r.t = p.wake_at
    assert r.w.tick() == ["claude"]
    r.t += 20
    q = r.w.note_hit("claude", "usage limit", label="a")   # and again
    assert q.rehits == 2 and (q.wake_at - r.t) > first_wait


def test_a_hit_long_after_a_resume_is_not_a_rehit():
    r = Rig()
    r.w.note_hit("gemini", "quota", label="a")
    r.t += lw.PROBE_EVERY_S; r.answer = lw.ProbeResult(True); r.w.tick()
    r.t += lw.REHIT_WINDOW_S + 5
    assert r.w.note_hit("gemini", "quota", label="a").rehits == 0


def test_pending_wake_survives_a_restart():
    r = Rig()
    r.w.note_hit("claude", MSG, label="auth", main=True)
    r.w.note_hit("codex", "usage limit", label="site")
    r2 = Rig(path=r.path)
    r2.t = RESET_AT + lw.MARGIN_S + 1                 # app was closed past the reset
    assert set(r2.w.pauses) == {"claude", "codex"}
    assert r2.w.pauses["claude"].labels == ["auth"] and r2.w.pauses["claude"].main
    assert r2.w.tick() == ["claude"]                    # codex (probe path) is not due yet
    assert r2.fired == [("claude", ["auth"], True)]


def test_rehit_memory_survives_a_restart():
    r = Rig()
    r.w.note_hit("claude", MSG, label="a")
    r.t = RESET_AT + lw.MARGIN_S + 1
    r.w.tick()
    r2 = Rig(path=r.path); r2.t = r.t + 15
    assert r2.w.note_hit("claude", MSG, label="a").rehits == 1


def test_engines_are_independent():
    r = Rig()
    r.w.note_hit("claude", MSG, label="a")
    r.w.note_hit("gemini", "quota", label="b")
    r.t = RESET_AT + lw.MARGIN_S + 1
    r.w.tick()
    assert [f[0] for f in r.fired] == ["claude"] and "gemini" in r.w.pauses


def test_corrupt_state_file_starts_clean():
    path = os.path.join(tempfile.mkdtemp(), "x.json")
    open(path, "w").write("{not json")
    assert Rig(path=path).w.pauses == {}


# -- parsing --------------------------------------------------------------------

def test_parse_reset_forms():
    assert lw.parse_reset(MSG, NOW) == RESET_AT
    assert lw.parse_reset("resets in 2 hours 15 minutes", NOW) == NOW + 8100
    assert lw.parse_reset("Your quota will reset after 1h20m30s", NOW) == NOW + 4830
    assert lw.parse_reset("resets 3pm (America/Denver)", NOW) == datetime(2026, 10, 12, 15, 0, tzinfo=DENVER).timestamp()
    assert lw.parse_reset("usage limit reached", NOW) is None
    assert lw.parse_reset("resets 99:99", NOW) is None
    assert lw.parse_reset("", NOW) is None


def _fx(name):
    return open(os.path.join(FIX, name), encoding="utf-8").read()


def test_claude_event_fixture():
    ev = json.loads(_fx("claude_rate_limit_event_allowed.json"))
    assert lw.reset_from_claude_event(ev["rate_limit_info"]) is None      # allowed: no pause time
    limited = dict(ev["rate_limit_info"], status="rejected")
    assert lw.reset_from_claude_event(limited) == 1768060800
    res = lw.parse_claude_probe(_fx("claude_rate_limit_event_allowed.json")
                                + json.dumps({"type": "result", "is_error": False}))
    assert res.clear is True
    res = lw.parse_claude_probe(json.dumps(dict(ev, rate_limit_info=limited)))
    assert res.clear is False and res.reset_at == 1768060800
    prose = lw.parse_claude_probe(json.dumps({"type": "result", "is_error": True, "result": _fx("claude_limit_result_prose.txt")}))
    assert prose.clear is False and prose.reset_at


def test_codex_fixture():
    ok = json.loads(_fx("codex_account_rate_limits_ok.json"))["result"]
    assert lw.parse_codex_rate_limits(ok).clear is True
    bad = json.loads(json.dumps(ok))
    bad["ordinaryUsageAllowed"] = False
    bad["rateLimits"]["rateLimitReachedType"] = "rate_limit_reached"
    bad["rateLimits"]["primary"]["usedPercent"] = 100
    res = lw.parse_codex_rate_limits(bad)
    assert res.clear is False and res.reset_at == 1768600000


def test_gemini_fixture():
    assert lw.parse_gemini_probe(_fx("gemini_agy_result_success.json")).clear is True
    assert lw.parse_gemini_probe("garbage").clear is None


if __name__ == "__main__":
    bad = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print("  ok  ", name)
            except Exception as e:
                bad += 1; print("  FAIL", name, repr(e))
    sys.exit(1 if bad else 0)
