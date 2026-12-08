#!/usr/bin/env python3
"""Talking NEAR vori is not talking TO it — and a model failure never eats a turn.
The classifier itself is measured
offline (scripts/eval_addressing.py, §11.6) before it is ever armed; what
this file guards is everything AROUND it, which has to be correct whatever
the model says:

  §1  The parser accepts only well-formed verdicts; everything else is an
      abstention. Unknown kinds collapse to work — the safe direction.

  §2  The rolling window is the privacy decision as code: bounded by count
      and by age, memory-only, and the drop path feeds it while the CLI
      path never reads it into a payload.

  §3  The session gate: a "not addressed" verdict drops the turn with a row
      and restores whatever it interrupted; the exchange-open state rule
      skips the model entirely; a name-prefixed utterance never consults
      it; and an abstaining or crashing classifier ACCEPTS — the deafness
      failure class stays buried.
  §4  No routing: a "chat" verdict reaches `_send_turn` like any other
      accepted turn. The light path that once took those turns was removed
      after it misrouted most real voice turns away from the main session; this
      is the test that would have caught eb55846.

  §5  T1.5: `CFG.ADDRESSING` stopped meaning "the role is enabled" and
      started meaning "use the verdict if a backend was selected"
      (design §2.5, §2.8). `VORI_BACKENDS=addressing=none` must report a
      declared `Absent`, never crash, and — the trap the task exists to
      catch — never silently fall the other way into treating everything
      as addressed. The assertion is that the classifier's own abstain
      branch runs, with the real `Classifier` on the real gate, not that
      the session merely started.

Run:  .venv/bin/python scripts/test_addressing.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori import addressing, ui  # noqa: F401
from vori import capability as cap
from vori.config import CFG
from vori.inference import roles, select
from vori.session import VoiceSession

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


_tmp = tempfile.mkdtemp(prefix="vori-addressing-")
# The session log goes to a scratch store: `_log_turn` writes the dreamer's
# `sessions/<day>.jsonl` through storage/paths, and a test that writes
# there for real teaches memory a fixture (it did, 26 pairs).
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")
CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
# Named explicitly: addressing._default_path reroutes scripts/ runs to a
# scratch file of its own unless the path is set on purpose.
os.environ["VORI_ADDRESSING_LOG_PATH"] = os.path.join(_tmp, "addressing-log.jsonl")
CFG.ADDRESSING_LOG_PATH = os.environ["VORI_ADDRESSING_LOG_PATH"]


def rows() -> list[dict]:
    try:
        with open(CFG.DROP_LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def addressing_rows() -> list[dict]:
    try:
        with open(CFG.ADDRESSING_LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


# ---------------------------------------------------------------------------
# §1 — the parser
# ---------------------------------------------------------------------------
print("\n\033[1m1. the parser: strict in, abstain otherwise\033[0m")

v = addressing._parse('{"addressed": true, "kind": "chat"}')
check("a clean verdict parses", (v.addressed, v.kind), (True, "chat"))
v = addressing._parse('Sure!\n```json\n{"addressed": false, "kind": "work"}\n```')
check("...even wrapped in prose and fences", (v.addressed, v.kind),
      (False, "work"))
v = addressing._parse('{"addressed": true, "kind": "banter"}')
check("an unknown kind collapses to work", v.kind, "work")
check("a stringly-typed addressed is refused",
      addressing._parse('{"addressed": "yes"}'), None)
check("no JSON at all abstains", addressing._parse("hmm, hard to say"), None)
check("empty abstains", addressing._parse(""), None)

# ---------------------------------------------------------------------------
# §2 — the rolling window
# ---------------------------------------------------------------------------
print("\n\033[1m2. the window: bounded, labelled, memory-only\033[0m")

_saved_now = addressing.clock.now
_before_win = (CFG.ROLLING_WINDOW_TURNS, CFG.ROLLING_WINDOW_SECONDS)
try:
    CFG.ROLLING_WINDOW_TURNS, CFG.ROLLING_WINDOW_SECONDS = 4, 100
    t = [1000.0]
    addressing.clock.now = lambda: t[0]
    w = addressing.RollingWindow()
    for i in range(7):
        w.add("you", f"line {i}")
    check("count-bounded: only the newest survive",
          w.lines(), [f"you: line {i}" for i in (3, 4, 5, 6)])
    t[0] += 200            # everything ages out
    check("age-bounded: old context evaporates on its own", w.lines(), [])
    w.add("room", "x" * 400)
    check("entries are clipped, not unbounded",
          len(w.lines()[0]) < 320)
finally:
    addressing.clock.now = _saved_now
    CFG.ROLLING_WINDOW_TURNS, CFG.ROLLING_WINDOW_SECONDS = _before_win


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------
QUIET_TAIL = np.full(CFG.SAMPLE_RATE // 4, 0.0005, dtype=np.float32)
LOUD_VOICE = (np.random.default_rng(3).standard_normal(
    3 * CFG.SAMPLE_RATE).astype(np.float32) * 0.1)


def session(transcripts: list[str], judge=None) -> tuple:
    feed = list(transcripts)
    sess = VoiceSession(no_ears=True)
    # `no_ears` closes the MIC, not the speaker (modeone) — so the session
    # is already in voice mode and what has to be undone is named-only.
    sess._set_mic_mute(False)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: (feed.pop(0) if feed else "", 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        input_level=0.0,
        echo_floor=0.001,
        coupled=False,
        quiet_for=99.0,
        rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    spoken: list = []
    sess.mouth = SimpleNamespace(
        # `muted` is not decoration: mode is a read of it (modeone), so a
        # stub mouth that omitted it would leave the session with no mode.
        muted=False,
        stop=lambda salvage=False: None,
        drop_salvage=lambda: None,
        is_speaking=False,
        delivery_fault=lambda: "",
        say=lambda text: spoken.append(text),
        play_audio=lambda a: None,
        first_audio_at=None,
        silent_for=float("inf"),
        has_salvage=False,
        resume=lambda: None,
    )
    judged: list = []

    def _judge(window, text, name=None):
        judged.append((list(window), text))
        return judge(window, text) if judge else None

    sess._addressing = SimpleNamespace(judge=_judge)
    sent: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    sess._log = lambda line: None
    return sess, sent, spoken, judged


def utterance():
    return (QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)


_before = (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
           CFG.TURN_DEBOUNCE_MS, CFG.ADDRESSING, CFG.SPOKEN_ACKS)
CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO = True, False, False
CFG.TURN_DEBOUNCE_MS = 0

# ---------------------------------------------------------------------------
# §3 — the session gate
# ---------------------------------------------------------------------------
print("\n\033[1m3. the gate: drops say so, abstentions accept, "
      "state rules skip\033[0m")

try:
    CFG.ADDRESSING, CFG.SPOKEN_ACKS = True, False

    # -- not addressed: dropped, logged, windowed ---------------------------
    n = len(rows())
    sess, sent, spoken, judged = session(
        ["so then it caches the tokens right"],
        judge=lambda w, t: addressing.Verdict(addressed=False, kind="work"))
    sess._process_utterance(*utterance())
    check("room talk never reaches the model", sent, [])
    row = rows()[n:]
    check("...and the drop is on disk with the words",
          bool(row) and row[0]["reason"] == "not addressed"
          and row[0]["text"].startswith("so then"))
    check("...and lives on ONLY in the classifier window",
          sess._window.lines(), ["room: so then it caches the tokens right"])

    # -- addressed work flows exactly as before -----------------------------
    sess, sent, spoken, judged = session(
        ["look at the auth router."],
        judge=lambda w, t: addressing.Verdict(addressed=True, kind="work"))
    sess._process_utterance(*utterance())
    check("an addressed turn flows through", sent, ["look at the auth router."])
    check("...and the window carries it for the next judgement",
          "you: look at the auth router." in sess._window.lines())

    # -- the state rule: exchange open = no model consulted -----------------
    sess, sent, spoken, judged = session(["and the tests too."])
    sess.mouth.silent_for = 3.0        # we spoke seconds ago
    sess._process_utterance(*utterance())
    check("inside ADDRESS_OPEN_SECONDS the classifier is never asked",
          judged, [])
    check("...and the turn flows", sent, ["and the tests too."])

    # -- a turn in flight means engaged -------------------------------------
    sess, sent, spoken, judged = session(["wait, try the other file."])
    sess._turn_active.set()
    sess.bridge = SimpleNamespace(interrupt=lambda: None)
    sess._process_utterance(*utterance())
    check("interrupting live work is never classified", judged, [])
    sess._turn_active.clear()

    # -- the deterministic way in outranks the model ------------------------
    sess, sent, spoken, judged = session(["ginu, check the queue."])
    sess._process_utterance(*utterance())
    check("a name-prefixed turn never consults the classifier", judged, [])
    check("...and arrives with the name stripped", sent, ["check the queue."])

    # -- abstention and crash both ACCEPT -----------------------------------
    sess, sent, spoken, judged = session(["look at the logs."],
                                         judge=lambda w, t: None)
    sess._process_utterance(*utterance())
    check("an abstaining classifier accepts the turn",
          sent, ["look at the logs."])

    sess, sent, spoken, judged = session(["look at the logs again."])
    def boom(w, t, name=None):
        raise RuntimeError("mlx fell over")
    sess._addressing = SimpleNamespace(judge=boom)
    sess._process_utterance(*utterance())
    check("a CRASHING classifier accepts the turn — never deaf",
          sent, ["look at the logs again."])

    # -- off means off ------------------------------------------------------
    CFG.ADDRESSING = False
    sess, sent, spoken, judged = session(["anything at all."])
    sess._process_utterance(*utterance())
    check("ADDRESSING off: the model is never loaded, never asked",
          judged, [])
    CFG.ADDRESSING = True

    # ------------------------------------------------------------------
    # §4 — no routing: every accepted turn is the main session's
    # ------------------------------------------------------------------
    print("\n\033[1m4. no routing: a chat verdict still reaches the main "
          "session\033[0m")

    # The regression for eb55846. ADDRESSING on, voice mode, and the
    # classifier says {"addressed": true, "kind": "chat"} — exactly the
    # verdict that used to divert the turn to a second bridge. The main
    # bridge must receive the words, and nothing else may answer.
    chat_verdict = lambda w, t: addressing.Verdict(addressed=True, kind="chat")
    sess, sent, spoken, judged = session(["how's it going"], judge=chat_verdict)
    check("the harness is in voice mode with the classifier armed",
          (sess.mode, CFG.ADDRESSING), (ui.VOICE, True))
    sess._process_utterance(*utterance())
    check("a chat verdict reaches _send_turn with the words intact",
          sent, ["how's it going"])
    check("...and the classifier was the one that said chat",
          judged and judged[0][1] == "how's it going")
    check("...and nothing spoke in the main session's place", spoken, [])
    check("...and the verdict is on disk as measurement, not routing",
          any(r.get("kind") == "chat" for r in addressing_rows()))
    check("there is no second bridge to route to",
          not hasattr(sess, "_chat_bridge")
          and not hasattr(sess, "_send_chat")
          and not hasattr(CFG, "ROUTE_CHAT"))

    # a work verdict is the same path — kind never changes the destination
    sess, sent, spoken, judged = session(
        ["refactor the auth router."],
        judge=lambda w, t: addressing.Verdict(addressed=True, kind="work"))
    sess._process_utterance(*utterance())
    check("a work verdict takes the identical path",
          sent, ["refactor the auth router."])

finally:
    (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
     CFG.TURN_DEBOUNCE_MS, CFG.ADDRESSING, CFG.SPOKEN_ACKS) = _before


# ---------------------------------------------------------------------------
# §5 — T1.5: an absent backend reports absence, never crashes, and never
# silently addresses everything. The existing abstain-accepts path is what
# takes every turn.
# ---------------------------------------------------------------------------
print("\n\033[1m5. T1.5: addressing absent — reported, not crashed, not "
      "silently always-on\033[0m")

_before5 = (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
            CFG.TURN_DEBOUNCE_MS, CFG.ADDRESSING, CFG.SPOKEN_ACKS)
os.environ[cap.OVERRIDE_ENV] = "addressing=none"
try:
    # Same setup §3/§4 rely on for a synchronous `_send_turn` — without
    # `TURN_DEBOUNCE_MS = 0` the turn below lands on a timer, not in this
    # call, and the assertion would be racing the debounce instead of
    # proving anything.
    CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO = True, False, False
    CFG.TURN_DEBOUNCE_MS, CFG.SPOKEN_ACKS = 0, False
    select.reset()

    sel = select.choose(roles.ADDRESSING)
    check("select.choose reports addressing absent under "
          "VORI_BACKENDS=addressing=none",
          sel.absent and sel.reason == roles.DISABLED_BY_OVERRIDE)
    check("...and the reported line is 'addressing: absent: ...', the "
          "sentence a startup report would print (§2.10)",
          f"{roles.ADDRESSING}: {sel.describe()}"
          == "addressing: absent: disabled by configuration")

    # -- the Classifier itself: abstains, and never reaches for mlx_lm ------
    _poisoned_mlx = SimpleNamespace(
        load=lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("mlx_lm.load reached while addressing is absent")))
    _real_mlx_lm = sys.modules.get("mlx_lm")
    sys.modules["mlx_lm"] = _poisoned_mlx
    try:
        clf = addressing.Classifier()
        v = clf.judge([], "anything at all")
        check("a Classifier built while addressing is absent abstains",
              v is None)
        # T1.3 moved the model and the tokenizer below the seam, so the
        # thing to assert is that no backend was ever built — the poisoned
        # `mlx_lm` above is what proves nothing reached for one anyway.
        check("...without ever building a backend",
              clf._backend is None)
    finally:
        if _real_mlx_lm is not None:
            sys.modules["mlx_lm"] = _real_mlx_lm
        else:
            sys.modules.pop("mlx_lm", None)

    # -- the session: the REAL classifier on the REAL gate, one live turn ---
    CFG.ADDRESSING = True
    select.reset()
    room_talk = "so then it caches the tokens"
    sess, sent, spoken, judged = session([room_talk])
    sess._addressing = addressing.Classifier()
    verdict, _ = sess._judge_addressed(room_talk)
    check("_judge_addressed's own return is the abstention (verdict is "
          "None) — the abstain branch actually ran, not merely 'never "
          "asked'", verdict is None)
    sess._process_utterance(*utterance())
    check("...and the existing abstain-accepts policy takes the turn: "
          "room-shaped talk still reaches _send_turn, exactly as an "
          "abstaining or crashing classifier already did (§3)",
          sent, [room_talk])

    # -- red-proof: undo the short-circuit and the checks above go red ------
    def _load_ignoring_absence(self):
        """T1.5's forbidden shape: ask the seam, then ignore the answer.

        Written against the post-T1.3 shape, where the model itself lives in
        `backends/addressing_mlx_lm.py`: reaching past the `Absent` means
        building that backend by hand, and the first `reply()` on it is what
        would run `mlx_lm.load` on a machine the seam had just declared has
        no classifier.
        """
        if self._backend is not None or self._failed:
            return self._backend
        with self._lock:
            if self._backend is not None or self._failed:
                return self._backend
            self._selection = select.choose(roles.ADDRESSING)
            try:
                from vori.inference.backends import addressing_mlx_lm

                self._backend = addressing_mlx_lm.build()
            except Exception:
                self._failed = True
                return None
        return self._backend

    _touched: list = []

    def _poison_load(*a, **k):
        _touched.append(1)
        raise RuntimeError("poison: mlx_lm.load must not run while absent")

    _real_mlx_lm = sys.modules.get("mlx_lm")
    _real_classifier_load = addressing.Classifier._load
    sys.modules["mlx_lm"] = SimpleNamespace(load=_poison_load)
    try:
        select.reset()
        addressing.Classifier().judge([], "x")
        ok_before = _touched == []

        addressing.Classifier._load = _load_ignoring_absence
        _touched.clear()
        select.reset()
        addressing.Classifier().judge([], "x")
        ok_broken = _touched == [1]

        addressing.Classifier._load = _real_classifier_load
        _touched.clear()
        select.reset()
        addressing.Classifier().judge([], "x")
        ok_after = _touched == []

        check("red-proof: deleting the absence short-circuit makes the "
              "classifier reach mlx_lm while addressing is still declared "
              "absent — proving the check above is load-bearing, not "
              "merely passing by accident",
              ok_before and ok_broken and ok_after)
    finally:
        addressing.Classifier._load = _real_classifier_load
        if _real_mlx_lm is not None:
            sys.modules["mlx_lm"] = _real_mlx_lm
        else:
            sys.modules.pop("mlx_lm", None)
finally:
    (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
     CFG.TURN_DEBOUNCE_MS, CFG.ADDRESSING, CFG.SPOKEN_ACKS) = _before5
    os.environ.pop(cap.OVERRIDE_ENV, None)
    select.reset()


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
