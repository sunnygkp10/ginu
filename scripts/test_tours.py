#!/usr/bin/env python3
"""Guided tours, the server half (vori/tours.py).
Refusal side first — a tour is NEVER enforced:
  - the brain's door cannot start a tour no turn of the user's asked for, and
    nothing restarts or resumes one after it ended
  - a report racing an end, or from an old run, never speaks
  - ending works at ANY moment: the card's Finish and the user's "end the tour"
    stop the mouth dead mid-sentence and drop every queued tour line
    (real `Mouth.stop` over real queues), interrupt the reply in flight,
    and leave nothing to resume
  - the first-run offer is made once a session at most, never after they have
    seen or declined it, never while a tour runs

Then the driving (decision 3, amended): each rendered step speaks its lead
verbatim and tells the brain step N of M and the next surface; ONE nudge
into a silence after vori's question, then it waits; advancing needs a yes
or next. `tours.seen` round-trips through the vault's settings file.

Run:  python scripts/test_tours.py
"""
from __future__ import annotations

import pathlib
import queue
import sys
import tempfile
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class Fx:
    """Every effect the engine has, recorded in order."""

    def __init__(self, grounded: bool = True):
        self.events: list[tuple] = []
        self.slots: list[dict] = []
        self.grounded = grounded
        self.store = {"seen": {}, "first_run_declined": False}

    def engine(self, **kw):
        from vori import tours

        def write(update):
            block = {"seen": dict(self.store["seen"]),
                     "first_run_declined": self.store["first_run_declined"]}
            update(block)
            self.events.append(("write", dict(block["seen"])))
            self.store = block
            return {"seen": dict(block["seen"]),
                    "first_run_declined": bool(block.get("first_run_declined"))}

        return tours.Tours(
            publish=lambda s: self.slots.append(s),
            speak=lambda t: self.events.append(("speak", t)),
            cut=lambda r, d: self.events.append(("cut", r, d)),
            tell=lambda t: self.events.append(("tell", t)),
            note=lambda t: self.events.append(("note", t)),
            grounded=lambda: self.grounded,
            version="0.3.0",
            settings_read=lambda: dict(self.store),
            settings_write=write, **kw)

    def kinds(self):
        return [e[0] for e in self.events]

    def of(self, kind):
        return [e for e in self.events if e[0] == kind]


def report(t, step=0, total=3, lead="What it is.", nxt="Tasks", **kw):
    a = t.active
    return t.report({"nonce": (a or {}).get("nonce", "gone"), "step": step,
                     "total": total, "title": kw.get("title", "Home"),
                     "lead": lead, "next_title": nxt,
                     "info": kw.get("info", ""), "ask": kw.get("ask", "questions"),
                     **({"titles": kw["titles"]} if "titles" in kw else {})})


def test_never_enforced() -> None:
    from vori import tours
    print("never enforced — the refusal side")

    fx = Fx(grounded=False)
    t = fx.engine()
    out = t.command("first-run", door=tours.ASSISTANT)
    check("the brain cannot start a tour no turn of the user's asked for",
          t.active is None and "not started" in out, out)
    check("…and nothing was published, spoken or moved",
          not fx.slots and not fx.events)

    fx.grounded = True
    t.command("first-run", door=tours.ASSISTANT)
    check("on a turn of the user's, the brain's start runs", t.active is not None)
    t.command("end", door=tours.PERSON)
    check("ended", t.active is None)
    fx.grounded = False
    out = t.command("first-run", door=tours.ASSISTANT)
    check("after an end, the brain cannot restart it on its own initiative",
          t.active is None, out)
    for verb in ("next", "back", "skip", "goto 2", "status"):
        t.command(verb, door=tours.ASSISTANT)
    check("no other verb brings an ended tour back", t.active is None)
    check("report after end never speaks",
          report(t)[0] is False and not fx.of("speak"))

    t2 = Fx().engine()
    t2.command("first-run")
    old = t2.active["nonce"]
    t2.command("first-run")          # the user asked again: a NEW run
    ok, why = t2.report({"nonce": old, "step": 0, "total": 3, "title": "Home",
                         "lead": "x", "next_title": "y"})
    check("a report from an older run of the same tour is refused", not ok, why)

    fx = Fx()
    t = fx.engine()
    t.command("first-run", door=tours.PERSON)
    check("the person's door (card, command bar) is never held to grounding",
          t.active is not None)


def test_ending_cuts_speech_first() -> None:
    from vori import tours
    print("ending, at any moment")

    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    report(t)
    fx.events.clear()
    out = t.command("end")
    k = fx.kinds()
    check("Finish cuts the speech", ("cut", "end", tours.PERSON) in fx.events, k)
    check("…before the settings write (the speech stops first)",
          k.index("cut") < k.index("write"), k)
    check("…marks first-run seen at this version",
          fx.store["seen"].get("first-run") == "0.3.0", fx.store)
    check("…publishes the tour inactive", fx.slots[-1].get("active") is False)
    check("…leaves the brain a silent note, not a spoken ack",
          fx.of("note") and not fx.of("tell"), k)
    check("…says how to replay it", "show me around" in out, out)
    n = len(fx.events)
    t.command("end")
    check("ending twice is harmless and does nothing", len(fx.events) == n)

    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    report(t)
    fx.events.clear()
    t.command("end", door=tours.ASSISTANT)
    check("the brain's own `tour end` cuts on the assistant's door",
          ("cut", "end", tours.ASSISTANT) in fx.events, fx.events)
    check("…and gets no note (it knows)", not fx.of("note"))

    for words in ("end the tour", "stop the tour", "Finish the tour please",
                  "can we stop this tour", "okay, exit the tour"):
        fx = Fx()
        t = fx.engine()
        t.command("first-run")
        acted = t.heard(words)
        check(f"the user's words {words!r} end it and cut the speech",
              acted == "end" and t.active is None
              and any(e[0] == "cut" for e in fx.events), str(fx.events))

    for words in ("skip this part", "skip this step", "let's skip that one"):
        fx = Fx()
        t = fx.engine()
        t.command("first-run")
        report(t, step=0, total=3)
        acted = t.heard(words)
        check(f"{words!r} skips one step, not the tour",
              acted == "skip" and t.active is not None and t.active["step"] == 1
              and ("cut", "skip", tours.PERSON) in fx.events, str(fx.events))

    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    for words in ("stop", "what's this tour about", "the tour is nice",
                  "stop talking", "next", "tell me about tasks"):
        check(f"{words!r} is not a local tour control — the brain decides",
              t.heard(words) is None and t.active is not None)
    check("words outside a tour are never tour controls",
          Fx().engine().heard("end the tour") is None)


def test_driving() -> None:
    from vori import tours
    print("vori drives (decision 3, amended)")

    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    ok, _ = report(t, step=0, total=3, lead="Talk with vori here.",
                   nxt="Agents", info="**Full** panel text")
    check("a rendered step is narrated", ok)
    check("the lead is spoken verbatim", fx.of("speak") == [("speak", "Talk with vori here.")])
    tell = fx.of("tell")[0][1]
    check("the brain is told step N of M", "Step 1 of 3" in tell, tell)
    check("…the verbatim lead, not to reword it",
          "Talk with vori here." in tell and "do not repeat or reword" in tell)
    check("…to ask a real question, then offer the next surface",
          "any questions" in tell and "Agents" in tell, tell)
    check("…never to advance by itself, only on yes or next",
          "Do not move on by yourself" in tell and "command tour next" in tell)
    check("…the end and skip verbs", "command tour end" in tell
          and "command tour skip" in tell)
    check("…and the full panel text as context only",
          "Full** panel text" in tell and "never read it out" in tell)
    check("…in the order: spoken first, then told",
          fx.kinds()[-2:] == ["speak", "tell"], fx.kinds())

    ok, why = report(t, step=0, total=3, lead="Talk with vori here.")
    check("the same step reported twice (a reload) is not said twice",
          len(fx.of("speak")) == 1, why)
    report(t, step=1, total=3, lead="Agents lead.", nxt="Tasks", title="Agents")
    report(t, step=0, total=3, lead="Talk with vori here.", nxt="Agents")
    check("Back to an earlier step says it again", len(fx.of("speak")) == 3)

    report(t, step=2, total=3, lead="Last.", nxt="", title="Updates")
    check("the last step offers to finish, and names the replay",
          "last stop" in fx.of("tell")[-1][1] and "show me around" in fx.of("tell")[-1][1])

    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    report(t, step=0, total=2, ask="continue")
    check("ask: continue skips the questions invitation",
          "any questions" not in fx.of("tell")[0][1])

    print("status names the step now showing, not the one just left")
    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    titles = ["Voice", "Tasks", "Projects", "Updates"]
    report(t, step=0, total=4, title="Voice", nxt="Tasks", titles=titles)
    out = t.command("next", door=tours.ASSISTANT)
    check("`tour next` prints the new step and the one after it",
          out == "tour first-run: step 2 of 4, Tasks; next is Projects", out)
    out = t.command("next", door=tours.ASSISTANT)
    check("…at every step", out == "tour first-run: step 3 of 4, Projects; next is Updates", out)
    out = t.command("next", door=tours.ASSISTANT)
    check("…and the last step says so",
          out == "tour first-run: step 4 of 4, Updates; last step", out)
    out = t.command("back", door=tours.ASSISTANT)
    check("…going back too", "step 3 of 4, Projects; next is Updates" in out, out)
    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    report(t, step=0, total=4, title="Voice", nxt="Tasks")
    out = t.command("next", door=tours.ASSISTANT)
    check("without a step list it names no stale step",
          "Voice" not in out and "step 2 of 4" in out, out)

    print("one nudge, then wait")
    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    check("no nudge before vori has asked anything", not t.should_nudge(99, 6))
    report(t)
    check("no nudge before the gap", not t.should_nudge(3, 6))
    check("one nudge into the silence", t.should_nudge(7, 6))
    check("…saying keep going, and not to advance",
          "keep going" in fx.of("tell")[-1][1] and "Do not advance" in fx.of("tell")[-1][1])
    check("never a second nudge on the same step", not t.should_nudge(60, 6))
    check("the tour holds every ordinary nudge while it runs", t.holds_silence())
    report(t, step=1, total=3, lead="Second.", nxt="Third")
    check("a new step earns its own one nudge", t.should_nudge(7, 6))
    report(t, step=2, total=3, lead="Third.", nxt="")
    t.heard("hmm what does that mean")
    check("any turn of the user's answers the question — no nudge after it",
          not t.should_nudge(60, 6))

    print("advancing")
    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    report(t, step=0, total=2)
    before = len(fx.slots)
    t.command("next", door=tours.ASSISTANT)
    check("the brain's `tour next` (after the user's yes) moves the slot",
          t.active["step"] == 1 and fx.slots[-1]["step"] == 1
          and len(fx.slots) == before + 1)
    check("…and does not cut its own speech", not fx.of("cut"))
    fx.events.clear()
    t.command("next", door=tours.ASSISTANT)
    check("next past the last step completes the tour and marks it seen",
          t.active is None and fx.store["seen"].get("first-run") == "0.3.0")
    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    report(t, step=0, total=3)
    t.command("skip 1", door=tours.PERSON)
    check("the card's Skip cuts the speech and moves to its step",
          t.active["step"] == 1 and ("cut", "skip", tours.PERSON) in fx.events)
    check("…leaving the brain a note about it", fx.of("note"))
    t.command("goto 0", door=tours.PERSON)
    check("the card's Back/Next cut the old step's speech too",
          ("cut", "goto", tours.PERSON) in fx.events)
    t.command("end completed")
    check("Done on the last step completes rather than abandons",
          "finished the guided tour" in fx.of("note")[-1][1], fx.of("note"))
    check("status with no tour says so", t.command("status") == "no tour running")
    fx = Fx()
    t = fx.engine()
    t.command("whats-new")
    t.command("end empty")
    check("an empty what's-new is said plainly, once, as a turn (the user asked)",
          len(fx.of("tell")) == 1 and "nothing to show" in fx.of("tell")[0][1]
          and not fx.of("note"), str(fx.events))
    check("…and marks what's-new seen",
          fx.store["seen"].get("whats-new") == "0.3.0")


def test_offer() -> None:
    from vori import tours
    print("the first-run offer (decision 4)")
    fx = Fx()
    t = fx.engine()
    check("not before the longer pause", not t.should_offer(10, 45))
    check("once, after it", t.should_offer(50, 45))
    check("…as an offer that waits for a yes",
          "Offer it ONCE" in fx.of("tell")[0][1]
          and "never start it without the user's yes" in fx.of("tell")[0][1])
    check("never twice in a session, however long the silence",
          not t.should_offer(500, 45))

    fx = Fx()
    fx.store["seen"]["first-run"] = "0.2.0"
    check("never once the user has seen it", not fx.engine().should_offer(500, 45))
    check("…and the card is not offered either",
          fx.engine().slot()["offer"] is False)

    fx = Fx()
    t = fx.engine()
    t.command("decline")
    check("declining is remembered in settings",
          fx.store["first_run_declined"] is True)
    check("…no spoken offer after a decline", not t.should_offer(500, 45))
    check("…and no card", t.slot()["offer"] is False)

    fx = Fx()
    t = fx.engine()
    t.command("first-run")
    check("never offered while a tour runs", not t.should_offer(500, 45))


def test_settings_roundtrip() -> None:
    from vori import tours
    print("tours.seen lives in the vault's settings (decision 6)")
    with tempfile.TemporaryDirectory() as d:
        path = pathlib.Path(d) / "settings" / "settings.yaml"
        path.parent.mkdir(parents=True)
        path.write_text("engine:\n  platform: claude\n", encoding="utf-8")
        orig = tours._settings_path
        tours._settings_path = lambda: path
        try:
            check("missing block reads as nothing seen",
                  tours.read_settings() == {"seen": {}, "first_run_declined": False})
            tours.write_settings(lambda b: b["seen"].__setitem__("first-run", "0.3.0"))
            got = tours.read_settings()
            check("seen round-trips", got["seen"] == {"first-run": "0.3.0"}, str(got))
            text = path.read_text(encoding="utf-8")
            check("…without clobbering the rest of the file",
                  "platform: claude" in text, text)
            path.write_text(": : not yaml [", encoding="utf-8")
            check("an unreadable file never raises",
                  tours.read_settings()["seen"] == {})
        finally:
            tours._settings_path = orig


# -- the session's half: the real mouth, cut mid-sentence ---------------------

def real_mouth():
    """A `Mouth` with its real queues and its real `stop()`, and no audio
    device — every field below is one `say`/`stop` actually touch."""
    from vori.mouth import Mouth
    m = Mouth.__new__(Mouth)
    m._text_q, m._audio_q = queue.Queue(), queue.Queue()
    m._first_text_queued_at = None
    m._bed_on, m._stop, m._speaking = threading.Event(), threading.Event(), threading.Event()
    m._synth_go = threading.Event()
    m._stop_seen = threading.Event()
    m._cut_sentence, m._cut_remaining = None, 0.0
    m._epoch_lock, m._epoch = threading.Lock(), 0
    m._pulse = object()
    m._labels, m._cues, m._marks = {}, {}, {}
    m._head_since, m._salvage, m._quiet_at = None, None, 0.0
    return m


def fake_session():
    from vori import session as sess
    from vori import tours
    s = sess.VoiceSession.__new__(sess.VoiceSession)
    calls: list[str] = []
    s.mouth = real_mouth()
    s.mouth.muted = False          # `mode` reads the speaker: voice
    s._paused = s._landing = False
    s._floor_held = lambda: False
    s._remember_spoken = lambda t: calls.append(f"echo:{t}")
    s._log_turn = lambda who, text, line="", **k: calls.append(f"log:{who}:{text}")
    s._log = lambda m: None
    s._last_audio_at = 0.0
    s._cancel_resume = lambda: calls.append("cancel_resume")
    s._resume_tries = 0
    s._cut_remaining = 0.0
    turn = threading.Event()
    turn.set()
    s._turn_active = turn
    s._interrupted = threading.Event()

    class Bridge:
        def interrupt(self):
            calls.append("bridge.interrupt")
    s.bridge = Bridge()

    class UI:
        def event(self, kind, text, *a, **k):
            calls.append(f"ui:{kind}:{text}")

        def clear_pending(self, note=True):
            calls.append("ui.clear_pending")
    s.ui = UI()
    told: list[str] = []
    s._tour_tell = lambda text: told.append(text)
    s._state_session = None
    s._tour_note = ""
    s._tours = tours.Tours(
        publish=lambda _s: None, speak=s._tour_speak, cut=s._tour_cut,
        tell=lambda text: told.append(text), note=s._tour_queue_note,
        # the same grounding `_wire_tours` gives it
        grounded=lambda: bool(s._turn_from_user), version="0.3.0",
        settings_read=lambda: {"seen": {}, "first_run_declined": False},
        settings_write=lambda u: {"seen": {}, "first_run_declined": False})
    return s, calls, told


def test_session_mid_speech() -> None:
    from vori import tours, ui
    print("the session: Finish mid-sentence, on the real mouth")

    s, calls, _told = fake_session()
    s._tours.command("first-run")
    lead = ("Talk with vori here, with a composer at the bottom for typing. "
            "Type a slash for the command menu.")
    s._tours.report({"nonce": s._tours.active["nonce"], "step": 0, "total": 3,
                     "title": "Home", "lead": lead, "next_title": "Agents"})
    queued = s.mouth._text_q.qsize()
    check("the lead is queued to speak, sentence by sentence", queued == 2, str(queued))
    check("…registered with the echo check", f"echo:{lead}" in calls)
    check("…and written to the transcript as tour narration",
          f"ui:{ui.KIND_TOUR}:{lead}" in calls and f"log:vori:{lead}" in calls)
    # one sentence is mid-flight in the play loop; the rest queued
    s.mouth._speaking.set()
    s.mouth._audio_q.put(b"pcm-of-sentence-one")
    s.mouth._labels[id(b"x")] = "x"

    s._tours.command("end", door=tours.PERSON)       # the card's Finish
    check("Finish empties every queued tour line (real Mouth.stop)",
          s.mouth._text_q.qsize() == 0 and s.mouth._audio_q.qsize() == 0)
    check("…stops playback now", not s.mouth._speaking.is_set())
    check("…keeps nothing to resume the cut line from",
          s.mouth._salvage is None and "cancel_resume" in calls)
    check("…interrupts the reply in flight about the step",
          "bridge.interrupt" in calls and s._interrupted.is_set())
    check("…and voids its unspoken sentences", "ui.clear_pending" in calls)
    check("…the tour is over", s._tours.active is None)
    check("…and the brain's next turn will know, silently",
          "ended the guided tour" in s._tour_note)

    s, calls, _ = fake_session()
    s._tours.command("first-run")
    s._tours.report({"nonce": s._tours.active["nonce"], "step": 0, "total": 3,
                     "title": "Home", "lead": "One. Two. Three.", "next_title": "Agents"})
    check("the user's spoken \"end the tour\" is consumed as a tour control",
          s._handle_tour_words("end the tour") is True)
    check("…and cuts the queued lead the same way",
          s.mouth._text_q.qsize() == 0 and "bridge.interrupt" in calls)
    check("…the user's words still reach the record", "log:user:end the tour" in calls)
    check("ordinary words go on to the brain", s._handle_tour_words("what is a lane") is False)

    s, calls, _ = fake_session()
    s._tours.command("first-run")
    s._tours.report({"nonce": s._tours.active["nonce"], "step": 0, "total": 3,
                     "title": "Home", "lead": "One. Two.", "next_title": "Agents"})
    s._tours.command("end", door=tours.ASSISTANT)
    check("the brain's own `tour end` does not interrupt its own turn",
          "bridge.interrupt" not in calls)
    check("…but leaves nothing to resume", "cancel_resume" in calls)

    s, calls, _ = fake_session()
    s.mouth.muted = True           # speaker off is text mode
    s._tours.command("first-run")
    s._tours.report({"nonce": s._tours.active["nonce"], "step": 0, "total": 3,
                     "title": "Home", "lead": "Text only.", "next_title": "Agents"})
    check("text mode: the transcript row, no audio",
          s.mouth._text_q.qsize() == 0 and f"ui:{ui.KIND_TOUR}:Text only." in calls)


def test_session_quiet_rooms() -> None:
    from vori import session as sess
    print("the session: nothing speaks into a room the user has not entered")
    for flag in ("_landing", "_paused"):
        s, calls, _ = fake_session()
        sent: list[str] = []
        s._send_turn = lambda text, **k: sent.append(text)
        setattr(s, flag, True)
        sess.VoiceSession._tour_tell(s, "[guided tour …]")
        import time
        time.sleep(0.05)
        check(f"{flag}: no brain turn is sent for a tour step", sent == [], str(sent))
        s._tour_speak("A lead.")
        check(f"{flag}: the lead is not spoken, but is in the transcript",
              s.mouth._text_q.qsize() == 0 and any("A lead." in c for c in calls))


def test_session_doors() -> None:
    from vori import commands, tours
    print("the session: one command, two doors")
    s, calls, _ = fake_session()
    s._turn_from_user = False
    s.ui.commands, s.ui._aliases = {}, {}
    s.ui.emitted, s.ui.lines = 0, []
    s.ui.commands["tour"] = lambda arg: s._cmd_tour(arg)
    out = s._command_verb({"action": "run", "name": "tour", "arg": "first-run"})
    check("taskctl command tour first-run on a system turn is refused",
          s._tours.active is None, str(out))
    check("…and the door is back to the person afterwards",
          getattr(s._command_door, "value", tours.PERSON) == tours.PERSON)
    s._turn_from_user = True
    s._command_verb({"action": "run", "name": "tour", "arg": "first-run"})
    check("on the user's turn it starts", s._tours.active is not None)
    check("/tour is in the tier table, harmless", commands.tier_of("tour") == commands.HARMLESS)


def main() -> int:
    test_never_enforced()
    test_ending_cuts_speech_first()
    test_driving()
    test_offer()
    test_settings_roundtrip()
    test_session_mid_speech()
    test_session_quiet_rooms()
    test_session_doors()
    print()
    print("all passed" if not FAILED else f"{FAILED} FAILED")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
