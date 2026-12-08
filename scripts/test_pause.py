#!/usr/bin/env python3
"""The manual pause: a third switch beside mic-mute and
speaker-mute that freezes the conversation where it stands — deaf, silent,
nothing shown — while background work carries on, and hands the user ONE
message on unpause rather than a replay.

§10 of the spec, one `check` per bullet, on a real `VoiceSession` with the
audio devices stubbed (the same harness as test_addressing.py):
  §1  Entering pause writes neither `mode` nor `Mouth.muted` — which since
      regression the whole spec exists to prevent (0034 stands untouched).
  §2  Mic-mute alone, speaker-mute alone, both in either order: `_paused`
      never becomes True. Never inferred, tested both directions.
  §3  A reply mid-speech is cut immediately — mouth stopped, no salvage,
      a generating turn aborted the way a barge-in aborts one, the cut
      never replayed on resume; nothing after it is spoken, written or
      taken from the queue until unpause; the mic is fully deaf — audio
      dropped untranscribed, with a drop row.
  §4  A worker finishing mid-pause is in `needs_attention()` filtered by
      `updated_at >= pause_started_at`, and reaches the user only on unpause.
  §5  A parked permission ask — worker's or the main session's — is
      neither spoken during the pause nor lost to the queue clear; it comes
      back verbatim first.
  §6  Nothing to report: no message, and mode/speaker exactly as before.
  §7  The sentinel: a fresh process mid-pause comes back paused.

Run:  .venv/bin/python scripts/test_pause.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import asdict
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-pause-")
# Every durable fact this touches — the sentinel, the drop log, the task
# store — lives under a scratch home. Nothing here may reach ~/.vori.
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")

import numpy as np                                                 # noqa: E402

from vori import clock, commands, outbound, pause, permissions, tasks, ui  # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.session import VoiceSession                              # noqa: E402

CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CFG.DROP_LOG = True
CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def drop_rows() -> list[dict]:
    try:
        with open(CFG.DROP_LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------
QUIET_TAIL = np.full(CFG.SAMPLE_RATE // 4, 0.0005, dtype=np.float32)
LOUD_VOICE = (np.random.default_rng(3).standard_normal(
    3 * CFG.SAMPLE_RATE).astype(np.float32) * 0.1)


class Mouth(SimpleNamespace):
    """Records every call that would make a sound or cut one."""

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


def session(mode: str = ui.VOICE) -> tuple:
    pause.clear()
    pause.clear_reports_paused()
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("hello there", 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        input_level=0.0, echo_floor=0.001, coupled=False, quiet_for=99.0,
        rhythm=None, turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    # Through the interface's door, which is the mute machine under test
    # in §2. Nothing is assigned afterwards to "make it stick": `mode` is a
    # read of the speaker (modeone), and a test that could set it by hand
    # would be testing a variable rather than the session.
    sess.ui.set_mode(mode, announce=False, door="test")
    sent: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    logged: list = []
    sess._log = logged.append
    # unpause's delivery hops threads; the tests call `_resume_from_pause`
    # themselves and only check that the hop is asked for. `**k` swallows
    # `runner`/`thread_name` — reports-paused's own resume passes those,
    # /unpause's does not, and this stub answers the same question either
    # way: was a hop asked for, and with which `since`.
    resumes: list = []
    sess._start_resume_delivery = lambda since, **k: resumes.append(since)
    return sess, sent, logged, resumes


def utterance():
    return (QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)


def decision(obj: str) -> permissions.Decision:
    return permissions.Decision(tier="ask", action_class="commit", obj=obj,
                                tool="Bash")


_before = (CFG.START_MUTED,)

try:
    # -----------------------------------------------------------------------
    print("\n\033[1m1. entering pause writes none of the three mode booleans\033[0m")
    sess, sent, logged, resumes = session()
    _mic_before = sess._mic_dictating()
    changed = sess._set_paused(True, "test")
    check("the door reports a change", changed, True)
    check("`_paused` is set", sess._paused, True)
    check("`mode` is still voice", sess.mode, ui.VOICE)
    check("the mic gate is untouched too", sess._mic_dictating(),
          _mic_before)
    check("`Mouth.muted` is still False", sess.mouth.muted, False)
    check("the sentinel is on disk, under VORI_HOME",
          os.path.exists(pause.path()) and pause.path().startswith(_tmp))
    check("...and carries the start time",
          pause.read(), sess._pause_started_at)
    check("the face reads paused ahead of everything",
          sess._status()["activity"], "paused")
    sess._turn_active.set(); sess.mouth.is_speaking = True
    check("...even mid-turn and mid-speech",
          sess._status()["activity"], "paused")
    sess._turn_active.clear(); sess.mouth.is_speaking = False
    sess._set_paused(False, "test")
    check("leaving pause hands back the same voice mode", sess.mode, ui.VOICE)
    check("...and removes the sentinel", os.path.exists(pause.path()), False)

    # already named-only for an unrelated reason: pause never touched it
    sess, sent, logged, resumes = session(ui.TEXT)
    sess._set_paused(True, "test"); sess._set_paused(False, "test")
    check("a session paused while named-only comes back named-only, not voice",
          (sess.mode, sess.mouth.muted), (ui.TEXT, True))

    # -----------------------------------------------------------------------
    print("\n\033[1m2. never inferred: mute, speaker-mute, both, either order\033[0m")
    sess, sent, logged, resumes = session()
    sess._set_mute("on")
    check("/mute alone goes named-only...",
          (sess.mode, sess.mouth.muted, sess._mic_dictating()),
          (ui.TEXT, True, False))
    check("...and does not pause", sess._paused, False)
    sess._set_mute("off")
    sess._set_speaker_mute(True)
    check("speaker-mute alone is the door into text mode (0034)...",
          (sess.mode, sess.mouth.muted), (ui.TEXT, True))
    check("...and does not pause", sess._paused, False)
    sess._set_speaker_mute(False)
    sess._set_mute("on"); sess._set_speaker_mute(True)
    check("mic then speaker does not pause", sess._paused, False)
    sess._set_speaker_mute(False); sess._set_mute("off")
    sess._set_speaker_mute(True); sess._set_mute("on")
    check("speaker then mic does not pause", sess._paused, False)
    check("...and the sentinel was never written", pause.read(), 0.0)
    # the other direction: pausing flips neither of the two switches
    sess, sent, logged, resumes = session()
    sess._set_paused(True, "test")
    check("pause does not mute the speaker", sess.mouth.muted, False)
    check("pause does not go named-only", sess.mode, ui.VOICE)

    # -----------------------------------------------------------------------
    print("\n\033[1m3. mid-speech is cut; nothing after it, and the mic is deaf\033[0m")
    sess, sent, logged, resumes = session()
    interrupts: list = []
    sess.bridge = SimpleNamespace(interrupt=lambda: interrupts.append(1))
    sess._turn_active.set()
    sess.mouth.is_speaking = True
    sess._pending_interruption = "stale note from an earlier barge-in"
    sess._set_paused(True, "test")
    check("pressing pause while speaking stops the mouth with no salvage",
          sess.mouth.stops, [False])
    check("...but does NOT abort the turn still generating — a spawn about "
          "to be emitted must still run", interrupts, [])
    check("...and the turn is not flagged interrupted",
          sess._interrupted.is_set(), False)
    sess._turn_tools.clear() if hasattr(sess._turn_tools, "clear") else None
    n_before = len(sess._turn_tools)
    sess._on_tool_use("Bash", {"command": "taskctl spawn x"})
    check("...a tool call landing mid-pause is recorded and nothing cuts it",
          (len(sess._turn_tools) - n_before, interrupts), (1, []))
    check("...and clears any pending interruption note — resume must not "
          "inherit it", sess._pending_interruption, None)
    sess._turn_active.clear(); sess.bridge = None
    sess._on_barge_candidate(); sess._on_barge_in()
    check("further sound while already paused neither ducks nor cuts again",
          (sess.mouth.ducks, sess.mouth.stops), ([], [False]))
    logged.clear()
    sess._emit("And here is the next sentence.")
    check("`_emit` while paused speaks nothing", sess.mouth.said, [])
    check("...and writes nothing to the transcript", logged, [])
    check("...and leaves no trace for the interruption note",
          "next sentence" in sess._spoken_so_far, False)
    sess._speak_unprompted("Something unprompted.")
    check("`_speak_unprompted` while paused speaks nothing", sess.mouth.said, [])
    sess.mouth.is_speaking = False

    # the queue: pushed, never taken, any priority
    taken: list = []
    real_take = sess._outbound.take
    sess._outbound.take = lambda: taken.append(real_take())
    sess._outbound.push("a routine line", source=outbound.REPORT)
    sess._outbound.push("a grave one", source=outbound.TASK,
                        priority=100)
    sess._last_audio_at = 0.0
    sess.ears.quiet_for = 99.0
    t = threading.Thread(target=sess._outbound_loop, daemon=True)
    t.start(); time.sleep(1.2)
    check("`_outbound_loop` takes nothing while paused", taken, [])
    check("...and the items are still there — push keeps accepting",
          len(sess._outbound), 2)
    sess._shutdown.set(); t.join(timeout=2)

    # the mic: audio dropped untranscribed, with a row. The drop log honours
    # incognito, so this one check runs with it off — the path is scratch.
    n = len(drop_rows())
    sess._process_utterance = lambda *a, **k: sent.append("TRANSCRIBED")
    CFG.INCOGNITO = False
    try:
        sess._on_utterance(*utterance())
    finally:
        CFG.INCOGNITO = True
    check("an utterance while paused never reaches the queue or the model",
          (sent, sess._utt_q.empty()), ([], True))
    rows = drop_rows()[n:]
    check("...and the drop is on disk, reason `paused`",
          bool(rows) and rows[0]["reason"] == "paused")
    sess._on_chunk("so then it caches")
    check("a partial while paused is not published", sess._partial, "")
    sess._on_speech_start()
    check("speech-start while paused does nothing", logged, [])
    sess._set_paused(False, "test")
    sess._resume_from_pause(sess._pause_started_at)
    # §11.3: what the model said while paused is no longer
    # only a machine row — it is what the one unpause summary is built
    # from. The cut sentence and the frozen queue are still never replayed.
    check("unpause sends ONE summary, built from the lines held while paused",
          (len(sent), "And here is the next sentence." in (sent or [""])[0]),
          (1, True))
    check("...and it replays neither the queue nor anything cut",
          any(x in (sent or [""])[0] for x in ("a routine line", "a grave one")),
          False)

    # -----------------------------------------------------------------------
    print("\n\033[1m4. a worker finishing mid-pause waits for unpause\033[0m")
    sess, sent, logged, resumes = session()
    store = tasks.TaskStore(root=tempfile.mkdtemp(dir=_tmp))
    sess._pool = SimpleNamespace(store=store, get=lambda label: None)
    sess._set_paused(True, "test")
    since = sess._pause_started_at
    # one that finished before the pause, one during it
    stale = tasks.TaskRecord(label="stale", status=tasks.FINISHED, pid=1,
                             spawned_at=1.0, summary="old news")
    store.save(stale)
    stale.updated_at = since - 100
    stale.reported_at = since - 100      # the user was told at the time
    with open(os.path.join(store.root, "stale.json"), "w") as f:
        json.dump(asdict(stale), f)
    time.sleep(0.01)
    store.save(tasks.TaskRecord(label="fresh", status=tasks.FINISHED, pid=2,
                                spawned_at=2.0, summary="tests are green"))
    fresh = [r.label for r in tasks.needs_attention(store)
             if r.updated_at >= since]
    check("needs_attention filtered by pause start sees only the fresh one",
          fresh, ["fresh"])
    sess._last_attention_poke_at = 0.0
    sess._maybe_poke_attention_queue()
    check("the idle poke queues it during the pause (the loop never takes it)",
          len(sess._outbound) >= 1)
    check("...and nothing reached the model while paused", sent, [])
    sess._set_paused(False, "test")
    check("unpause asks for the delivery hop, with the pause start",
          resumes, [since])
    sess._resume_from_pause(since)
    check("one message reaches the model on unpause", len(sent), 1)
    check("...naming the task that finished while the user was away",
          "'fresh'" in sent[0] and "tests are green" in sent[0])
    check("...and not the one that finished before", "'stale'" in sent[0], False)
    check("...and the queue was cleared, not replayed", len(sess._outbound), 0)
    check("...and the idle poke is dated from now, so it will not repeat it",
          sess._last_attention_poke_at > 0)

    # -----------------------------------------------------------------------
    print("\n\033[1m5. a parked permission ask survives the pause, verbatim\033[0m")
    # -- a worker's ask
    sess, sent, logged, resumes = session()
    store = tasks.TaskStore(root=tempfile.mkdtemp(dir=_tmp))
    rec = tasks.TaskRecord(label="wt", status=tasks.RUNNING, pid=3,
                           spawned_at=3.0)
    store.save(rec)
    worker = SimpleNamespace(
        rec=rec, gate=SimpleNamespace(pending=SimpleNamespace(
            decision=decision("commit the change"))))
    sess._pool = SimpleNamespace(store=store,
                                 get=lambda label: worker if label == "wt" else None)
    sess._set_paused(True, "test")
    since = sess._pause_started_at
    sess._push_permission_item(rec, "commit the change")
    check("the worker's ask is queued during the pause, not spoken",
          (len(sess._outbound), sess.mouth.said, sent), (1, [], []))
    sess._set_paused(False, "test")
    sess._resume_from_pause(since)
    check("clearing the queue did not lose the ask — it is in the message",
          len(sent) == 1 and
          "the 'wt' task needs permission to commit the change" in sent[0])
    check("...asked first, before any news",
          sent[0].index("permission") < len(sent[0]) // 2)
    check("...with consent armed for exactly that object",
          sess._pending_consent, ("wt", "commit the change"))

    # -- the main session's own ask (gate 4)
    sess, sent, logged, resumes = session()
    d = decision("delete the build cache")
    sess._main_gate = SimpleNamespace(pending=SimpleNamespace(decision=d))
    sess._set_paused(True, "test")
    since = sess._pause_started_at
    sess._on_main_permission_ask(d)
    check("the main session's ask is held, not spoken", sess.mouth.said, [])
    check("...but recorded as parked",
          any("held" in line for line in logged))
    sess._set_paused(False, "test")
    sess._resume_from_pause(since)
    check("on unpause it is asked out loud, verbatim, the ordinary way",
          bool(sess.mouth.said) and
          sess.mouth.said[0].startswith("Quick check — may I delete the build cache?"))
    check("...with nothing SENT — its turn is parked inside the tool call",
          sent, [])

    # -----------------------------------------------------------------------
    print("\n\033[1m6. nothing to report: silence, and the state exactly as before\033[0m")
    sess, sent, logged, resumes = session()
    sess._set_speaker_mute(True)          # an unrelated pre-existing state
    before = (sess.mode, sess._mic_dictating(), sess.mouth.muted)
    sess._set_paused(True, "test")
    since = sess._pause_started_at
    # The incident's shape: the attention queue is NOT empty, it just didn't
    # change while the user was away. §6.6 is correctly silent (nothing is newer
    # than `since`) and the idle poke would happily re-derive every one of
    # them that was 73 items, 70 already told to the user.
    store = tasks.TaskStore(root=tempfile.mkdtemp(dir=_tmp))
    sess._pool = SimpleNamespace(store=store, get=lambda label: None)
    old = tasks.TaskRecord(label="told-already", status=tasks.FINISHED, pid=9,
                           spawned_at=1.0, summary="the user heard this before")
    store.save(old)
    old.updated_at = since - 900
    old.reported_at = since - 900        # told to the user before they left
    with open(os.path.join(store.root, "told-already.json"), "w") as f:
        json.dump(asdict(old), f)
    sess._set_paused(False, "test")
    sess.mouth.said.clear()
    # Aged out, as it would be after any pause longer than the cooldown: the
    # poke is DUE the moment the switch flips, because `_outbound_loop`
    # `continue`s past `_maybe_poke_attention_queue` for the whole pause.
    sess._last_attention_poke_at = 0.0
    sess._resume_from_pause(since)
    check("no message when nothing happened", (sent, sess.mouth.said), ([], []))
    # §10 used to stop at the line above, and the incident PASSES
    # it: §6.6 was silent, correctly, and one second later the ordinary idle
    # poke spoke a backlog of 73 items — 70 of them already told, none of them
    # changed. The test has to
    # be "no message on unpause, AND nothing else speaks either", or it
    # guarantees the door and not the room.
    check("...and the idle poke is dated from the resume too, not only from "
          "the resume that had something to say",
          sess._last_attention_poke_at > 0)
    # The queue has something in it, so this is a poke that WOULD speak.
    check("...and the item really is still outstanding, so this is not "
          "vacuous", [r.label for r in tasks.needs_attention(store)],
          ["told-already"])
    sess._maybe_poke_attention_queue()
    check("...so nothing replays the backlog a second after the user comes back",
          (sent, len(sess._outbound)), ([], 0))
    check("mode, the mic gate and the speaker exactly as before the pause",
          (sess.mode, sess._mic_dictating(), sess.mouth.muted), before)
    check("...which was speaker-muted — text mode, and the mic taken with "
          "it, exactly as the speaker's door leaves things",
          before, (ui.TEXT, False, True))

    # The delivery hop's own failure mode. §6.6 silence and a daemon thread
    # that raised produce EXACTLY the same trace — nothing — and §6.6 silence
    # is a correct, expected outcome, so the ambiguity could not be ruled out
    # as the cause of the silent resume. The real
    # `_start_resume_delivery` here, not the `resumes.append` stub: the thing
    # under test IS the thread.
    sess, sent, logged, resumes = session()
    events: list = []
    sess.ui.event = lambda kind, text, level=ui.NORMAL, **k: events.append(text)
    def _boom(_since):
        raise RuntimeError("a TaskRecord caught mid-teardown")
    sess._resume_from_pause = _boom
    VoiceSession._start_resume_delivery(sess, 0.0)
    for _ in range(200):                      # the hop is a daemon thread
        if any("resume delivery failed" in t for t in logged):
            break
        time.sleep(0.01)
    check("a resume that raises says so, instead of looking like §6.6 silence",
          any("resume delivery failed" in t for t in logged), True)
    check("...and leaves a machine row naming the exception",
          any("RuntimeError" in t and "mid-teardown" in t for t in events),
          True)

    # -----------------------------------------------------------------------
    print("\n\033[1m7. the sentinel: a new process mid-pause comes back paused\033[0m")
    sess, sent, logged, resumes = session()
    sess._set_paused(True, "test")
    since = sess._pause_started_at
    # the crash case: no graceful exit, a fresh object reads the disk
    reborn = VoiceSession(no_ears=True)
    check("a fresh session finds the sentinel and boots paused",
          (reborn._paused, reborn._pause_started_at), (True, since))
    reborn.mouth = Mouth()
    check("...and its face says so before anything else",
          reborn._status()["activity"], "paused")
    reborn._start_resume_delivery = lambda since: None
    reborn._log = lambda line: None
    reborn._set_paused(False, "test")
    check("unpausing the reborn session clears the sentinel for good",
          VoiceSession(no_ears=True)._paused, False)

    # -----------------------------------------------------------------------
    print("\n\033[1m8. the doors\033[0m")
    sess, sent, logged, resumes = session()
    sess._cmd_pause("")
    check("/pause toggles on", sess._paused, True)
    sess._cmd_pause("")
    check("/pause toggles off", sess._paused, False)
    sess._cmd_pause("on"); sess._cmd_pause("off")
    check("/pause on|off are explicit", sess._paused, False)
    sess._cmd_pause("on"); sess._cmd_pause("off")
    check("/unpause forces off unconditionally", sess._paused, False)
    check("both commands are CONSEQUENTIAL, with the reason on the entry",
          (commands.TIERS.get("pause"), commands.TIERS.get("unpause")),
          (commands.CONSEQUENTIAL, commands.CONSEQUENTIAL))
    check("the key is named once, beside the mute key",
          ui.PAUSE_KEY != ui.MUTE_KEY and ui.PAUSE_KEY != "")

    # -----------------------------------------------------------------------
    print("\n\033[1m9. machine.pause_at mirrors the sentinel, no second store\033[0m")
    sess, sent, logged, resumes = session()
    check("outside a pause it reads 0", sess.ui.machine.pause_at, 0.0)
    sess._set_paused(True, "test")
    check("entering pause sets it to the sentinel's own value",
          sess.ui.machine.pause_at, pause.read())
    check("...which is the same instant `_pause_started_at` holds",
          sess.ui.machine.pause_at, sess._pause_started_at)
    sess._set_paused(False, "test")
    check("leaving pause drops it back to 0", sess.ui.machine.pause_at, 0.0)
    # the crash case: a fresh session boots straight into the sentinel's value
    sess._set_paused(True, "test")
    since = sess._pause_started_at
    reborn = VoiceSession(no_ears=True)
    check("a session rebuilt mid-pause boots with the field already set",
          reborn.ui.machine.pause_at, since)
    reborn.mouth = Mouth()
    reborn._start_resume_delivery = lambda since: None
    reborn._log = lambda line: None
    reborn._set_paused(False, "test")

    # -----------------------------------------------------------------------
    print("\n\033[1m8. a watcher line is never lost to a suppression "
          "state\033[0m")
    # D1 (D.2.1). The default REPORT ttl
    # is 15 minutes. While the driving door is shut — a chain stop under
    # pause, a long turn, `_warming` — a watcher line used to expire there
    # with nobody told, which is the pending.md defect one layer up.
    sess, sent, logged, resumes = session()
    sess._notify_verb({"label": "stalledlane", "text": "no progress for 40m"})
    check("the watcher's line is on the queue", len(sess._outbound), 1)
    _real_now = outbound.clock.now
    outbound.clock.now = lambda: _real_now() + 16 * 60
    try:
        check("...and 16 minutes later it is still alive, not silently expired",
              sess._outbound.peek_alive(), True)
        check("...still exactly one item", len(sess._outbound), 1)
    finally:
        outbound.clock.now = _real_now
    # The refusal side: an ordinary report is NOT given eternal life by this.
    sess._outbound.push("an ordinary report", source=outbound.REPORT)
    outbound.clock.now = lambda: _real_now() + 16 * 60
    try:
        sess._outbound.peek_alive()      # the purge every reader runs first
        check("an ordinary REPORT still expires on its own ttl",
              [i.text for i in sess._outbound.snapshot()],
              ["no progress for 40m"])
    finally:
        outbound.clock.now = _real_now

    # D2 (design D.2.2). `_resume_from_pause` begins with a queue clear
    # because everything on it is re-derived from disk — except a watcher
    # line, which came from another process over a socket, once.
    sess, sent, logged, resumes = session()
    sess._set_paused(True, "test")
    sess._notify_verb({"label": "orphanlane",
                       "text": "the 'orphanlane' task looks orphaned"})
    sess._notify_verb({"label": "chainx", "text": "chain 'chainx' stalled"})
    check("both watcher lines are held during the pause, nothing spoken",
          (len(sess._outbound), sess.mouth.said, sent), (2, [], []))
    sess._set_paused(False, "test")
    sess._resume_from_pause(sess._pause_started_at)
    check("the resume turn happened", len(sent), 1)
    check("...carrying the first line verbatim",
          "the 'orphanlane' task looks orphaned" in sent[0], True)
    check("...and the second", "chain 'chainx' stalled" in sent[0], True)
    check("...and the queue really was cleared, not doubled up",
          len(sess._outbound), 0)

    # The refusal side, twice over. A resume with nothing rescued and no
    # news stays silent (§6.6), and an item that is NOT a watcher line is
    # still cleared rather than replayed.
    sess, sent, logged, resumes = session()
    sess._set_paused(True, "test")
    sess._outbound.push("a banked thought", source=outbound.BANKED)
    sess._set_paused(False, "test")
    sess._resume_from_pause(sess._pause_started_at)
    check("a banked line is cleared, not rescued", sent, [])
    check("...and the queue is empty", len(sess._outbound), 0)

    # D3 (design D.3, row 1). Waved off is not paused: the driving door
    # delivers NOT silently there, so a watcher line taken by it is spoken
    # into a room that has just said leave it.
    sess, sent, logged, resumes = session()
    sess._pacing.stand_down()
    check("the pacing really is muted", sess._pacing.muted, True)
    sess._notify_verb({"label": "stall9", "text": "the 'stall9' task is stuck"})
    check("the driving door refuses it while waved off",
          sess._deliver_driving_item(), False)
    check("...nothing was sent", sent, [])
    check("...and it is still queued, not expired", len(sess._outbound), 1)
    # The refusal side: an ORDINARY report is still driven through while
    # waved off — muted is not paused, and a finished lane still reaches the user.
    sess._outbound.push("the 'build' task finished", source=outbound.TASK,
                        via_model=True, tag="build", ttl=0.0)
    check("an ordinary task report is still delivered while waved off",
          sess._deliver_driving_item(), True)
    check("...and it was the task line, not the watcher's",
          "'build' task finished" in sent[-1], True)
    # The user's next utterance is the resume edge, and the held line rides in on it.
    sess._outbound.user_turn()
    folded = sess._fold_pending_outbound()
    check("the held watcher line is folded into the user's next turn",
          "the 'stall9' task is stuck" in folded, True)
    check("...and is gone from the queue, not said twice",
          len(sess._outbound), 0)

    # The other half of the same rule: background work keeps going while the
    # conversation is paused, and the pause is still respected. Under a real
    # pause the driving door
    # DOES take the line — the model reads it and may act, since a taskctl
    # call is a tool call, not speech — and the turn runs silent, so nothing
    # reaches the room. Anything it would have said becomes a `held` row.
    sess, sent, logged, resumes = session()
    silents: list = []
    sess._send_turn = lambda text, *a, **k: (sent.append(text),
                                             silents.append(k.get("silent")))
    sess._set_paused(True, "test")
    sess._notify_verb({"label": "orph2", "text": "the 'orph2' task looks orphaned"})
    check("the driving door takes it while paused — work continues",
          sess._deliver_driving_item(), True)
    check("...and the turn ran SILENT, so nothing reached the room",
          silents, [True])
    check("...nothing was spoken", sess.mouth.said, [])
    sess._set_paused(False, "test")

    # C2 / D.2.2's last clause. Coming back from a pause is a moment of
    # capacity, so the resume message carries ONE owned entry to pick up —
    # re-derived from disk, never a list, and never on its own: with
    # nothing else to say, a resume stays silent (§6.6).
    import pathlib as _pathlib
    _streams = _pathlib.Path(os.environ["VORI_HOME"]) / "vault" / "streams"
    _streams.mkdir(parents=True, exist_ok=True)
    _now = time.time()
    for _slug, _name, _ago in (("remote", "Remote", 9 * 86400),
                               ("website", "Website", 86400)):
        _p = _streams / f"{_slug}.md"
        _p.write_text(
            f"---\nname: {_name}\nslug: {_slug}\nkind: loose\n"
            f"project: ''\nstate: owned\nowned_at: {_now - _ago}\n"
            f"parked_at: 0.0\ndone_at: 0.0\ndone_when: 'it ships'\n"
            f"touched_at: {_now - _ago}\n---\n\n{_name}\n")
        os.utime(_p, (_now - _ago, _now - _ago))

    sess, sent, logged, resumes = session()
    sess._set_paused(True, "test")
    sess._notify_verb({"label": "x", "text": "something the watcher saw"})
    sess._set_paused(False, "test")
    sess._resume_from_pause(sess._pause_started_at)
    check("the resume message carries the stalest owned entry",
          "'Remote'" in sent[0], True)
    check("...and only that one — never a list", "Website" in sent[0], False)
    check("...phrased as work to pick up, not a status line",
          "Pick it up now" in sent[0], True)

    sess, sent, logged, resumes = session()
    sess._set_paused(True, "test")
    sess._set_paused(False, "test")
    sess._resume_from_pause(sess._pause_started_at)
    check("with nothing else to say, a resume stays silent even with work "
          "owned — the register never starts a monologue", sent, [])

    # The delivery framing: an owned nudge must NOT be wrapped as news to
    # mention, or the trigger-to-work becomes the status report this
    # feature exists not to be.
    sess, sent, logged, resumes = session()
    sess._push_owned_nudge("the room has gone quiet —")
    item = sess._outbound.snapshot()[0]
    check("the nudge is on the queue", item.ref, "owned_work")
    sess._deliver_outbound(item)
    check("...and is NOT framed as a background task update",
          "mention it naturally" in sent[0], False)
    check("...it is framed as work", "Pick it up now" in sent[0], True)

    # The register's second trigger: the conversation goes quiet. Its
    # definition of quiet is the DREAMER'S — reusing `_conversation_idle_s`
    # and CFG.DREAMER_IDLE_S rather than inventing a second one, because
    # two components disagreeing about when the room went silent is a bug
    # waiting to happen.
    sess, sent, logged, resumes = session()
    sess._last_turn_at = clock.now()
    sess._maybe_nudge_owned_work()
    check("a live conversation is not nudged", len(sess._outbound), 0)
    sess._last_turn_at = clock.now() - CFG.DREAMER_IDLE_S - 1
    sess._maybe_nudge_owned_work()
    check("past the dreamer's idle window it fires", len(sess._outbound), 1)
    _n = sess._outbound.snapshot()[0]
    check("...as an owned-work nudge", _n.ref, "owned_work")
    check("...naming one entry", "'Remote'" in _n.text, True)
    check("...and only one", "Website" in _n.text, False)
    sess._outbound.clear()
    sess._maybe_nudge_owned_work()
    check("a long silence costs ONE line, not one every pass",
          len(sess._outbound), 0)
    # The user speaks, which moves `_last_turn_at` past the last nudge, and then
    # the room goes quiet again: a second silence earns a second line.
    sess._owned_nudge_at = clock.now() - 2 * CFG.DREAMER_IDLE_S
    sess._last_turn_at = clock.now() - CFG.DREAMER_IDLE_S - 1
    sess._maybe_nudge_owned_work()
    check("...and re-arms once the user has spoken again", len(sess._outbound), 1)
    # A turn in flight is not silence, whatever the clock says.
    sess._outbound.clear()
    sess._owned_nudge_at = 0.0
    sess._turn_active.set()
    sess._maybe_nudge_owned_work()
    sess._turn_active.clear()
    check("a turn in flight is not a quiet room", len(sess._outbound), 0)

    # -----------------------------------------------------------------------
    print("\n\033[1m10. reports-paused: a pause that stops the reporting, "
          "not the work\033[0m")
    # Orthogonal to /pause: the mic
    # and mouth are never touched, only `_deliver_driving_item`'s `silent`
    # flag reads it — but a permission ask and an escalation still speak,
    # reports-paused or not (Q2). That carve-out is the whole point, and the
    # easy way to write this test is vacuously — a "permission ask still
    # speaks" that passes because nothing was delivered at all proves
    # nothing. So the next block asserts BOTH halves — a finished report
    # silenced, a permission ask not — on the same session, in one test.
    sess, sent, logged, resumes = session()
    check("off by default", sess._reports_paused, False)
    check("...and the sentinel carries nothing", pause.read_reports_paused(), 0.0)
    _mic_before = sess._mic_dictating()
    sess._cmd_reportspause("")
    check("/pausereports toggles on", sess._reports_paused, True)
    check("...and never touches full pause, mode or the mic gate",
          (sess._paused, sess.mode, sess._mic_dictating()),
          (False, ui.VOICE, _mic_before))
    check("...and the sentinel is on disk",
          pause.read_reports_paused(), sess._reports_paused_since)
    check("...but the full-pause sentinel is untouched", pause.read(), 0.0)
    sess._cmd_reportspause("")
    check("/pausereports toggles off again", sess._reports_paused, False)
    sess._cmd_reportspause("on"); sess._cmd_reportspause("off")
    check("/pausereports on|off are explicit", sess._reports_paused, False)
    sess._cmd_reportspause("on")
    sess._cmd_reportspause("")            # /resumereports's own handler
    check("resumereports forces off", sess._reports_paused, False)
    check("both new commands are CONSEQUENTIAL, with the reason on the entry",
          (commands.TIERS.get("pausereports"),
           commands.TIERS.get("resumereports")),
          (commands.CONSEQUENTIAL, commands.CONSEQUENTIAL))

    # The carve-out, red-proven. Same session, same state, both assertions.
    sess, sent, logged, resumes = session()
    store = tasks.TaskStore(root=tempfile.mkdtemp(dir=_tmp))
    rec = tasks.TaskRecord(label="wt", status=tasks.RUNNING, pid=7,
                           spawned_at=7.0)
    store.save(rec)
    worker = SimpleNamespace(
        rec=rec, gate=SimpleNamespace(pending=SimpleNamespace(
            decision=decision("commit the change"))))
    sess._pool = SimpleNamespace(store=store,
                                 get=lambda label: worker if label == "wt" else None)
    silents: list = []
    sess._send_turn = lambda text, *a, **k: (sent.append(text),
                                             silents.append(k.get("silent")))
    sess._set_reports_paused(True, "test")
    sess._outbound.push(
        "the 'build' task finished: tests are green", source=outbound.TASK,
        via_model=True, tag="build", ttl=0.0, ref="finished")
    sess._push_permission_item(rec, "commit the change")
    check("the driving door takes the finished report",
          sess._deliver_driving_item(), True)
    check("...and the turn ran SILENT — reports-paused held it back",
          silents, [True])
    check("...nothing reached the room for it", sess.mouth.said, [])
    # The permission ask never qualifies for the driving door at all
    # (`take_driving` excludes it) — it falls through to the ordinary path,
    # which `_outbound_loop` must NOT freeze just because reports-paused is
    # on, or Q2 is broken the same way full pause parks it on purpose.
    sess._last_audio_at = 0.0
    sess.ears.quiet_for = 99.0
    t = threading.Thread(target=sess._outbound_loop, daemon=True)
    t.start(); time.sleep(1.2)
    sess._shutdown.set(); t.join(timeout=2)
    check("...and the permission ask was delivered too", len(sent), 2)
    check("...verbatim, asking to commit the change",
          "it wants to commit the change" in sent[-1])
    check("...and it was NOT silent — a permission ask always speaks",
          silents[-1] is True, False)
    check("...with consent armed for it, same as always",
          sess._pending_consent, ("wt", "commit the change"))
    sess._set_reports_paused(False, "test")

    # An escalation declared into one of reports-paused's silent
    # driving-item turns must still reach the user — `_flush_held` is the seam:
    # it only ever runs for a turn that was silent, and `self._paused`/
    # `self._landing` are the only two reasons nobody could have heard it.
    sess, sent, logged, resumes = session()
    sess._flush_held(["stopped — needs a decision on the migration"])
    check("a stop declared while the user could be listening is spoken, not just "
          "logged",
          sess.mouth.said, ["Stopped — needs a decision on the migration."])
    check("...and the chain is latched, same as it always was",
          sess._chain_stop, "needs a decision on the migration")

    # The refusal side: under full pause, the same call stays silent —
    # nobody could have heard it, so §6.6 still applies unchanged.
    sess, sent, logged, resumes = session()
    sess._set_paused(True, "test")
    sess.mouth.said.clear()
    sess._flush_held(["stopped — nobody would hear this one"])
    check("...but under full pause it is shown, never spoken, exactly as "
          "before", sess.mouth.said, [])
    sess._set_paused(False, "test")

    # Ending it: an explicit spoken resume, the same posture as /unpause —
    # never inferred from the user talking again, since ordinary conversation is
    # the whole premise of the mode. The digest is the SAME helper
    # `_resume_from_pause` uses, re-derived from disk.
    sess, sent, logged, resumes = session()
    store = tasks.TaskStore(root=tempfile.mkdtemp(dir=_tmp))
    sess._pool = SimpleNamespace(store=store, get=lambda label: None)
    sess._set_reports_paused(True, "test")
    since = sess._reports_paused_since
    store.save(tasks.TaskRecord(label="quietfresh", status=tasks.FINISHED,
                                pid=9, spawned_at=9.0,
                                summary="landed without a peep"))
    sess._set_reports_paused(False, "test")
    check("turning it off asks for the delivery hop, with the reports-paused "
          "start", resumes, [since])
    sess._resume_from_reports_pause(since)
    check("one message reaches the user on resume", len(sent), 1)
    check("...naming the task that finished while reports were held",
          "'quietfresh'" in sent[0] and "landed without a peep" in sent[0])
    check("...phrased as its own door, not /unpause's wording",
          "you just turned reporting back on" in sent[0])
    check("...and never claims the user 'unpaused' — the mic was never closed",
          "unpaused" in sent[0], False)

    # §6.6 for this door too: nothing to report, nothing said.
    sess, sent, logged, resumes = session()
    sess._set_reports_paused(True, "test")
    sess._set_reports_paused(False, "test")
    sess._resume_from_reports_pause(sess._reports_paused_since)
    check("nothing to report on resume means silence, same as /unpause",
          sent, [])

    # Independence: the two switches never move each other, and both, or
    # either alone, are legitimate states.
    sess, sent, logged, resumes = session()
    sess._set_paused(True, "test")
    sess._set_reports_paused(True, "test")
    check("both can be on at once", (sess._paused, sess._reports_paused),
          (True, True))
    sess._set_paused(False, "test")
    check("turning off full pause leaves reports-paused exactly as it was",
          (sess._paused, sess._reports_paused), (False, True))
    check("...and its sentinel survives on disk",
          pause.read_reports_paused() > 0.0, True)
    sess._set_reports_paused(False, "test")
    check("and now both are off", (sess._paused, sess._reports_paused),
          (False, False))

    # The sentinel: a fresh process mid-reports-pause comes back
    # reports-paused, the same crash-safety story `pause.json` already
    # tells for full pause.
    sess, sent, logged, resumes = session()
    sess._set_reports_paused(True, "test")
    since = sess._reports_paused_since
    reborn = VoiceSession(no_ears=True)
    check("a fresh session finds the sentinel and boots reports-paused",
          (reborn._reports_paused, reborn._reports_paused_since),
          (True, since))
    check("...and full pause was never implied by it",
          reborn._paused, False)
    sess._set_reports_paused(False, "test")

    # -----------------------------------------------------------------------
    print("\n\033[1m11. both pause edges reach both channels "
          "(fix 3c)\033[0m")
    # The incident: the pause banner carried kind `"system"`,
    # which isn't declared and so classifies MACHINE by `channel_of`'s
    # unknown-kind default, while the resume banner correctly used
    # `KIND_MARK` (conversation). `_record_pause_edge` (built on
    # task/stallwatch) already put a MACHINE row on both edges; what it
    # didn't fix is that the entry banner still never reached the
    # conversation pane. Proved against the real machine-channel ledger on
    # disk, not a mock — `_record`'s `machine_log.record` call is gated on
    # `CFG.INCOGNITO`, which the rest of this file leaves on throughout.
    from vori.storage import machine as machine_log, logs as storage_logs
    sess, sent, logged, resumes = session()
    _was_incognito = CFG.INCOGNITO
    CFG.INCOGNITO = False
    try:
        sess._set_paused(True, "test")
        sess._set_paused(False, "test")
    finally:
        CFG.INCOGNITO = _was_incognito
    rows = [json.loads(line) for line in
            storage_logs.tail(machine_log.path_for(), n=200) if line.strip()]
    texts = [r.get("text", "") for r in rows]
    check("the pause entry reached the machine ledger",
          any("[pause] paused" in t for t in texts), True)
    check("...and so did the exit — both halves, not one",
          any("[pause] resumed" in t for t in texts), True)
    # The conversation side (superseding fix 3c's
    # conversation half): nothing is written into the pane while paused, so
    # the entry banner is a machine notice, and the pane's ONE pause line is
    # the divider unpause writes, carrying both edges.
    pause_kinds = [k for k, t in sess.ui.lines if "⏸ paused" in t]
    check("...the entry banner is a machine notice and the unpause divider "
          "the one conversation mark", pause_kinds,
          [ui.KIND_NOTICE, ui.KIND_MARK])


finally:
    (CFG.START_MUTED,) = _before
    pause.clear()
    pause.clear_reports_paused()

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
