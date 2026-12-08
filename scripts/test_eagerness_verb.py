#!/usr/bin/env python3
"""The `eagerness` verb, end to end, through a real session over a real
unix socket — not by calling `Session._eagerness_verb` directly, and not by
asserting `CFG.SMART_TURN_EAGERNESS` changed.

The gap this closes: a user asking for more patience mid-session could only get
it from the settings screen, or a restart. This test proves both halves of the
fix
over the socket the assistant actually uses (`vori.taskctl`):

  1. `set` takes effect on the NEXT turn decision with no restart —
     verified by calling `floor.commit_threshold`, the exact function
     `ears._prosody_gate` calls for every real pause and logs into
     `~/.vori/turn-log.jsonl`'s `eagerness` field (vori/ears.py:1266,
     vori/floor.py:170) — not by reading the config value back.
  2. a concrete pause probability that would have ENDED the turn before
     the change now HOLDS IT OPEN after "more patient", and vice versa
     for "more eager" — the actual behaviour the user asked for, not a proxy
     for it.

Run:  .venv/bin/python scripts/test_eagerness_verb.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    from vori import eagerness as eag
    from vori import floor
    from vori.config import CFG
    from vori.session import VoiceSession as Session
    from vori import taskctl, workers

    workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "test.sock")
    sess = Session.__new__(Session)
    sess._verb_server = workers.VerbServer(None, on_eagerness=sess._eagerness_verb)
    sess._verb_server.start()

    def call(**payload):
        return taskctl.request({"verb": "eagerness", **payload},
                               path=workers.SOCKET_PATH)

    try:
        check("on_eagerness is wired onto the real socket",
              sess._verb_server.on_eagerness is not None)

        print("\n  read, over the socket")
        baseline = eag.clamp(float(CFG.SMART_TURN_EAGERNESS))
        CFG.SMART_TURN_EAGERNESS = baseline  # start from a known, clamped value
        r = call(action="get")
        check("get acks ok", r.get("ok") is True, str(r))
        check("get reports the live CFG value",
              r.get("value") == baseline, str(r))

        print("\n  the real decision function, before any change")
        bar_before = floor.commit_threshold(floor_met=True, recent_veto=False)
        check("commit_threshold starts at the live baseline",
              bar_before == baseline, f"{bar_before} vs {baseline}")
        # A probability squarely between "baseline" and "baseline + one step"
        # — decisive at the old bar, whichever way "more patient" moves it.
        p = eag.clamp(baseline + eag.STEP / 2)
        commits_before = p >= bar_before
        check("this pause commits at the baseline bar (sanity, not the point)",
              commits_before is True, f"p={p} bar={bar_before}")

        print("\n  set 'more patient' over the socket — the actual failure mode")
        r = call(action="set", value="be more patient")
        check("set acks ok", r.get("ok") is True, str(r))
        check("value moved UP (patient waits longer, per config.py's own note "
              "on why the name reads backwards)",
              r.get("value", 0) > baseline, str(r))
        check("the reply names the direction so the assistant can say it back",
              "patient" in r.get("direction", ""), str(r))
        new_value = r["value"]

        print("\n  live with no restart: the NEXT turn decision uses it")
        bar_after = floor.commit_threshold(floor_met=True, recent_veto=False)
        check("commit_threshold already reflects the set — same process, "
              "no restart, nothing cached at boot",
              bar_after == new_value, f"{bar_after} vs {new_value}")
        commits_after = p >= bar_after
        check("the SAME pause that used to end the turn now HOLDS IT OPEN — "
              "this is the cut-off the user asked to stop, reproduced and fixed",
              commits_before and not commits_after,
              f"before={commits_before} after={commits_after} p={p} "
              f"bar_before={bar_before} bar_after={bar_after}")

        print("\n  read again — the set stuck (no adaptation loop overwrites it)")
        r = call(action="get")
        check("get reflects the set", r.get("value") == new_value, str(r))
        check("get reports it as manual, never silently auto-adjusted",
              "no automatic adjustment" in r.get("mode", ""), str(r))

        print("\n  'more eager' moves it back down, past the reply's own value")
        r = call(action="set", value="much more eager")
        check("set acks ok", r.get("ok") is True, str(r))
        check("value moved DOWN", r.get("value", 1) < new_value, str(r))
        check("direction says eager", "eager" in r.get("direction", ""), str(r))

        print("\n  an explicit number still works")
        r = call(action="set", value="0.9")
        check("explicit 0.9 sets exactly", r.get("value") == 0.9, str(r))

        print("\n  nonsense is refused over the socket too, not guessed")
        r = call(action="set", value="purple elephant")
        check("unparseable phrase refuses", r.get("ok") is False, str(r))
        r2 = call(action="get")
        check("...and the value is unchanged by the refusal",
              r2.get("value") == 0.9, str(r2))

        print("\n  the CLI argument parsing (vori.taskctl.main), same pattern "
              "as scripts/test_attention.py's spawn-flags check")
        captured: list[dict] = []
        real_request = taskctl.request
        taskctl.request = lambda payload, **kw: (captured.append(payload)
                                                 or {"ok": True})
        try:
            taskctl.main(["eagerness"])
            check("bare `eagerness` reads", captured[-1] ==
                  {"verb": "eagerness", "action": "get"}, str(captured[-1]))
            taskctl.main(["eagerness", "get"])
            check("`eagerness get` is the same as bare", captured[-1] ==
                  {"verb": "eagerness", "action": "get"}, str(captured[-1]))
            taskctl.main(["eagerness", "set", "more", "patient"])
            check("`eagerness set more patient` joins the multi-word phrase",
                  captured[-1] ==
                  {"verb": "eagerness", "action": "set", "value": "more patient"},
                  str(captured[-1]))
            taskctl.main(["eagerness", "set", "0.9"])
            check("`eagerness set 0.9` carries the literal", captured[-1] ==
                  {"verb": "eagerness", "action": "set", "value": "0.9"},
                  str(captured[-1]))
            rc = taskctl.main(["eagerness", "set"])
            check("`eagerness set` with no value is a usage error, not a crash",
                  rc == 2, str(rc))
        finally:
            taskctl.request = real_request
    finally:
        sess._verb_server.stop()

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
