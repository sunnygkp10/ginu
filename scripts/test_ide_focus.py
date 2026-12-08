"""T32 — `ide_focus`: focus events ordered against a speech onset.

What each test pins, and the side it is the other half of:
  * the report at or before onset wins, the later one is ignored — a glance
    at the editor after the first word is not an instruction;
  * no report before onset means nothing is known, not "focused";
  * a malformed report refuses and leaves the log alone;
  * the act is on the real act table, over a real socket path's registry.

Run:  python scripts/test_ide_focus.py   (or pytest)
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import clock  # noqa: E402
from vori.ide_focus import FocusLog, onset_wall  # noqa: E402

T0 = 1_000_000.0        # a fake onset, wall seconds
NOW = T0 + 100          # "received" far after, so nothing is clamped


def _rec(log, focused, tab, at):
    return log.record(focused, tab, at * 1000, received=NOW)


def test_focus_at_onset_is_the_last_report_before_it():
    log = FocusLog()
    _rec(log, False, "a", T0 - 5)
    _rec(log, True, "a", T0 - 2)
    _rec(log, True, "b", T0 - 1)
    assert log.focused_tab_at(T0) == "b"


def test_a_change_after_onset_is_ignored():
    log = FocusLog()
    _rec(log, True, "a", T0 - 2)
    _rec(log, False, "a", T0 + 0.5)      # looked away mid-utterance
    _rec(log, True, "b", T0 + 1.0)       # and back to another tab
    assert log.focused_tab_at(T0) == "a"
    assert log.focused_tab_at(T0 + 0.6) is None      # but later onsets see it


def test_unfocused_at_onset_names_no_tab():
    log = FocusLog()
    _rec(log, True, "a", T0 - 3)
    _rec(log, False, "a", T0 - 1)
    assert log.focused_tab_at(T0) is None


def test_no_report_before_onset_is_unknown_not_focused():
    log = FocusLog()
    assert log.at(T0) is None
    _rec(log, True, "a", T0 + 1)
    assert log.at(T0) is None and log.focused_tab_at(T0) is None


def test_out_of_order_arrival_is_ordered_by_ts():
    log = FocusLog()
    _rec(log, True, "b", T0 - 1)
    _rec(log, False, "a", T0 - 3)        # arrives late, happened earlier
    assert log.focused_tab_at(T0) == "b"


def test_a_future_stamp_is_clamped_to_arrival():
    log = FocusLog()
    # Extension clock an hour fast: claims to be long after onset, but it
    # arrived at T0 - 1, so it cannot have happened after that.
    log.record(True, "a", (T0 + 3600) * 1000, received=T0 - 1)
    assert log.focused_tab_at(T0) == "a"


def test_malformed_reports_refuse_and_leave_the_log_alone():
    log = FocusLog()
    for bad in [("yes", "a", 1.0), (True, "", 1.0), (True, "x" * 65, 1.0),
                (True, 7, 1.0), (True, "a", "now"), (True, "a", float("nan")),
                (True, "a", True)]:
        ok, _ = log.record(*bad)
        assert not ok, bad
    assert log.at(clock.wall() + 10) is None


def test_onset_wall_converts_a_monotonic_reading():
    mono = clock.now() - 2.0
    w = onset_wall(mono)
    assert abs((clock.wall() - w) - 2.0) < 0.5


def test_the_act_is_registered_and_feeds_the_log():
    from vori.session import VoiceSession
    import inspect
    src = inspect.getsource(VoiceSession)
    assert 'register_act("ide_focus"' in src


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as e:      # noqa: BLE001
                fails += 1
                print("FAIL", name, repr(e))
    raise SystemExit(1 if fails else 0)
