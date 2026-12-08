#!/usr/bin/env python3
"""Profile ask: the first-run note is a
question for a person. It must not be spent into a landing page or a pause,
and it must arrive in its own bracket, not as a "background task update".

Run:  python scripts/test_profile_ask.py

"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-fold-outbound-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import cli_bridge, outbound, pause, tasklog                       # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.session import VoiceSession                              # noqa: E402

tasklog.PATH = os.path.join(_tmp, "task-log.jsonl")
CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.DIAGNOSTICS = False
CFG.SHOW_TIMING = False
CFG.SHOW_COST = False
CFG.SPOKEN_ACKS = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[], stops=[], ducks=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: self.stops.append(salvage)
        self.duck = lambda: self.ducks.append("duck")
        self.unduck = lambda: self.ducks.append("unduck")
        self.stop_bed = lambda: None
        self.play_audio = lambda a: None
        self.resume = lambda: None
        self.drop_salvage = lambda: None
        self.mark_turn_start = lambda: None


def session() -> VoiceSession:
    pause.clear()
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    sess.mouth.muted = False
    return sess


class Bridge:
    """Records the payload it was actually sent, and ends the turn at once."""
    alive = True

    def __init__(self) -> None:
        self.payloads: list[str] = []

    def send(self, payload: str) -> None:
        self.payloads.append(payload)

    def wait_for_turn(self, timeout=600.0, turn=None):
        return cli_bridge.Turn(text_blocks=["ok"], tool_calls=[])


try:
    print("\n\033[1m1. the seeding note is never spent on the driving door\033[0m")
    q = outbound.OutboundQueue()
    q.push("[first run: ask]", source=outbound.REPORT, priority=8,
           via_model=True, ref="profile_ask", ttl=0.0)
    check("take_driving (landing / paused) refuses it", q.take_driving(), None)
    check("it is still queued", len(q), 1)
    got = q.take_folded()
    check("take_folded (a real user turn) hands it over", len(got), 1)

    print("\n\033[1m2. a user turn carries it in its own bracket\033[0m")
    sess = session()
    bridge = Bridge()
    sess.bridge = bridge
    sess._outbound.push("PROFILE-ASK-TEXT", source=outbound.REPORT, priority=8,
                        via_model=True, ref="profile_ask", ttl=0.0)
    sess._send_turn("hello", from_user=True)
    p = bridge.payloads[0]
    check("the note reached the turn", "PROFILE-ASK-TEXT" in p)
    check("not under the background-update framing",
          "background task update" not in p)
    check("it is bracketed on its own", "[PROFILE-ASK-TEXT]" in p)

    print("\n\033[1m3. a silent delivery drops it instead of spending it\033[0m")
    sess = session()
    bridge = Bridge()
    sess.bridge = bridge
    item = outbound.Item(text="X", source=outbound.REPORT, via_model=True,
                         ref="profile_ask")
    sess._deliver_outbound(item, silent=True)
    check("no turn was sent", bridge.payloads, [])

    print("\n\033[1m4. the profile verb is spelled with the real interpreter\033[0m")
    from vori import permissions, prompts
    spelled = prompts.spell_taskctl(prompts.MODES, "/app/runtime/bin/python3")
    check("the profile line names the bundled interpreter",
          "/app/runtime/bin/python3 -m vori.taskctl profile list" in spelled)
    check("no bare `python -m vori.taskctl` is left",
          "python -m vori.taskctl" not in spelled.replace(
              "/app/runtime/bin/python3 -m vori.taskctl", ""))
    cmd = f"{sys.executable} -m vori.taskctl profile list"
    check("a read-only lane may run it under the running interpreter",
          permissions._is_taskctl(cmd))

    print("\n\033[1m5. the model is shown who the user is, and never a guess\033[0m")
    from vori.prompts import mode_marker
    check("an empty profile reads `user: unnamed`",
          "user: unnamed" in mode_marker("voice", user=""))
    check("a known name rides the marker",
          "user: Wilhelmina" in mode_marker("voice", user="Wilhelmina"))
    check("callers with no profile leave the slot out",
          "user:" not in mode_marker("voice"))
    check("the prefix tells the model not to invent a name",
          "never guess one" in prompts.MODES)
    check("the prefix no longer presupposes a name",
          "Use my name rarely" not in prompts.MODES)
    from vori.state import profile as state_profile, runtime as state_runtime
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_STORE = True
        CFG.STATE_DIR = td
        state_runtime.reset()
        state_profile.reset_for_tests()
        os.environ["USER"] = "loginname"
        check("$USER is not an owner name", CFG.OWNER_NAME, "")
        check("an empty profile has no name", state_profile.known_name(), "")
        state_profile.set_field("name", "Wilhelmina Oakes")
        check("name is used when call_me is absent",
              state_profile.known_name(), "Wilhelmina Oakes")
        state_profile.set_field("call_me", "Mina")
        check("call_me wins", state_profile.known_name(), "Mina")
        from vori import ui
        check("the greeting reads the profile", ui._greeting_name(), "Mina")
        check("a live session's marker value matches",
              sess._known_user_name(), "Mina")

    print("\n\033[1m6. the decision, over a fake clock\033[0m")
    from vori import profile_ask as pa
    D = pa.DAY
    T0 = 1_000_000.0
    quiet = pa.Room(quiet_s=60.0)
    st = pa.State()
    check("an empty profile in a quiet room: ask for the name",
          (pa.decide(st, [], quiet, T0).action, pa.decide(st, [], quiet, T0).field),
          ("ask", "name"))
    for label, room, why in [
        ("not on the landing", pa.Room(quiet_s=60, landing=True), "landing"),
        ("not while paused", pa.Room(quiet_s=60, paused=True), "paused"),
        ("not while reports are paused",
         pa.Room(quiet_s=60, reports_paused=True), "paused"),
        ("not mid-turn", pa.Room(quiet_s=60, turn_active=True), "turn-active"),
        ("not while a worker is awaited",
         pa.Room(quiet_s=60, worker_awaited=True), "worker-running"),
        ("not while a task is blocked on the user",
         pa.Room(quiet_s=60, blocked_on_user=True), "task-blocked"),
        ("not when the tour owns the silence",
         pa.Room(quiet_s=60, tour_in_stretch=True), "tour-offer"),
        ("not twice in one session",
         pa.Room(quiet_s=60, asked_this_session=True), "asked-this-session"),
        ("not before the first run is finished",
         pa.Room(quiet_s=60, invited=False), "not-invited"),
        ("not in a room that is not quiet yet", pa.Room(quiet_s=3), "not-quiet"),
        ("not with the mic closed", pa.Room(quiet_s=60, voice_ready=False),
         "mic-closed"),
    ]:
        v = pa.decide(pa.State(), [], room, T0)
        check(label, (v.action, v.reason), ("suppressed", why))
    check("a complete basics set asks nothing",
          pa.decide(pa.State(), [{"key": k} for k in
                    ("name", "role", "current_work", "timezone")],
                    quiet, T0).reason, "complete")

    print("\n\033[1m7. later, backoff, the cap, decline\033[0m")
    st = pa.State()
    pa.delivered(st, [], "name", T0)
    until = pa.defer(st, T0 + 5)
    check("later sets deferred_until about a day out",
          abs(until - (T0 + 5 + D)) < 1)
    check("quiet until then",
          pa.decide(st, [], quiet, T0 + D - 60).reason, "deferred")
    check("asks again after it",
          pa.decide(st, [], pa.Room(quiet_s=999), T0 + D + 60).action, "ask")
    check("a later is not counted as an ignored ask", st.unanswered, 0)
    # ignored asks: spacing 1, 3, 7 days then stop
    st = pa.State()
    now, gaps = T0, []
    for _ in range(10):
        v = pa.decide(st, [], pa.Room(quiet_s=999), now)
        if v.action != "ask":
            if v.reason == "deferred":
                now = st.deferred_until + 1
                continue
            break
        pa.delivered(st, [], "name", now)
        gaps.append(now)
        now += 60
    spacing = [round((b - a) / D) for a, b in zip(gaps, gaps[1:])]
    check("ignored asks space out 1, 3, 7 days", spacing, [1, 3, 7])
    check("then it stops, leaving it to Settings",
          pa.decide(st, [], pa.Room(quiet_s=999), now + 365 * D).reason,
          "gave-up")
    st = pa.State(asks=pa.MAX_ASKS)
    check("the cap holds", pa.decide(st, [{"key": "name"}], quiet, T0 + 99 * D
          ).reason, "cap")
    st = pa.State()
    pa.decline(st)
    check("declined is permanent",
          pa.decide(st, [], quiet, T0 + 999 * D).reason, "declined")
    pa.rearm(st)
    check("re-arming from Settings asks again",
          pa.decide(st, [], quiet, T0).action, "ask")
    # answered ask: next basics question comes next session, no wait
    st = pa.State()
    pa.delivered(st, [], "name", T0)
    v = pa.decide(st, [{"key": "name"}], pa.Room(quiet_s=999), T0 + 3600)
    check("an answered ask moves on to the basics at once",
          (v.action, v.field), ("ask", "role"))

    print("\n\033[1m8. in a live session: one ask, in a quiet room, in its own bracket\033[0m")
    from vori.state import profile as sp, runtime as sr
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_STORE = True
        CFG.STATE_DIR = td
        sr.reset()
        sp.reset_for_tests()
        if os.path.exists(pa.path()):
            os.remove(pa.path())    # sections 2-3 delivered asks too
        sess = session()
        from vori import ui as _ui
        sess.mouth.muted = True     # speaker off: text mode, no mic needed
        bridge = Bridge()
        sess.bridge = bridge
        sess._landing = True
        sess._last_turn_at = 0.0
        sess._maybe_ask_profile()
        check("nothing is queued on the landing page", len(sess._outbound), 0)
        sess._landing = False
        sess._maybe_ask_profile()
        check("nothing is queued before anyone has spoken (not quiet)",
              len(sess._outbound), 0)
        from vori import clock as _clock
        sess._last_turn_at = _clock.now() - 120
        sess._tour_offer_turn_at = sess._last_turn_at   # the tour offer spoke
        sess._profile_ask_checked_at = 0.0
        sess._maybe_ask_profile()
        check("nothing is queued in the stretch the tour offer spoke in",
              len(sess._outbound), 0)
        sess._tour_offer_turn_at = -1.0
        sess._profile_ask_checked_at = 0.0
        sess._maybe_ask_profile()
        check("the ask claims the stretch, so the tour offer yields",
              sess._profile_ask_turn_at, sess._last_turn_at)
        queued = [i for i in sess._outbound.snapshot() if i.ref == "profile_ask"]
        check("exactly one ask is queued", len(queued), 1)
        sess._profile_ask_checked_at = 0.0
        sess._maybe_ask_profile()
        check("and not a second while it waits", len(sess._outbound), 1)
        check("it asks for the name, and names the real interpreter",
              "what should I call you" in queued[0].text
              and sys.executable in queued[0].text)
        check("queuing is not asking: nothing is recorded yet",
              pa.load().asks, 0)
        sess._deliver_outbound(sess._outbound.take_folded()[0])
        check("delivery reaches the bridge in its own bracket",
              len(bridge.payloads) == 1
              and "background task update" not in bridge.payloads[0])
        check("delivery is what records the ask", pa.load().asks, 1)
        sess._profile_ask_checked_at = 0.0
        sess._maybe_ask_profile()
        check("no second ask in the same session", len(sess._outbound), 0)
        log = [r for r in tasklog.read() if r.get("label") == "profile_ask"]
        ev = [r["event"] for r in log]
        check("the decisions are in the task log, in order",
              "suppressed:landing" in ev and "queued" in ev
              and ev.index("queued") < len(ev) - 1 - ev[::-1].index("delivered"))

    print("\n\033[1m9. the verb: defer, decline, status; Settings; the Finish skip\033[0m")
    from vori import workers
    from vori.state import profile as sp2, runtime as sr2
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_STORE = True
        CFG.STATE_DIR = td
        sr2.reset()
        sp2.reset_for_tests()
        if os.path.exists(pa.path()):
            os.remove(pa.path())
        vs = workers.VerbServer.__new__(workers.VerbServer)
        vs.pool = None
        argv, payload = None, None
        r = vs._dispatch({"verb": "profile", "action": "defer"})
        st = pa.load()
        check("profile defer is accepted and sets deferred_until ~ a day out",
              r["ok"] and abs(st.deferred_until - (_clock.wall() + pa.DAY)) < 60)
        check("the harness is quiet until then",
              pa.decide(st, [], pa.Room(quiet_s=999), _clock.wall()).reason,
              "deferred")
        check("the slice mirror says so (Settings shows Not now)",
              sp2.fields() == [] and
              sr2.get().snapshot("profile")[0].get("ask", {}).get("mode")
              == "later")
        r = vs._dispatch({"verb": "profile", "action": "decline"})
        check("profile decline is permanent",
              r["ok"] and pa.load().declined
              and pa.decide(pa.load(), [], pa.Room(quiet_s=999),
                            _clock.wall() + 999 * pa.DAY).reason == "declined")
        r = vs._dispatch({"verb": "profile", "action": "status"})
        check("profile status reports it", r["ok"] and r["ask"]["declined"])
        r = vs._dispatch({"verb": "profile", "action": "bogus"})
        check("an unknown action refuses", not r["ok"])
        ok, msg, _ = pa.apply("on")
        check("Settings 'on' re-arms it", ok and not pa.load().declined
              and pa.load().deferred_until == 0.0)
finally:
    pause.clear()

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
