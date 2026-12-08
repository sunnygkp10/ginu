#!/usr/bin/env python3
"""Owner detection as a setting (owner-detection spec, tests T1-T6, T11,
T13-T17, T21).

The switch, the print's lifecycle, the on-screen notice and the settings
acts, through a real `VoiceSession(no_ears=True)`. No microphone, no model:
the embedding is a stub keyed on the clip's first sample, and the guided
enrolment clips carry marker samples the stub reads (as in
test_owner_enrolment.py).

    uv run scripts/test_owner_setting.py
"""
from __future__ import annotations

import inspect
import json
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-owner-setting-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")
os.environ.pop("VORI_OWNER_VERIFY", None)

import numpy as np  # noqa: E402

from vori import clock, owner, owner_enrol  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.transport import Transport  # noqa: E402

CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CFG.DROP_LOG = True
PRINT = os.path.join(_tmp, "owner.json")
PREF = os.path.join(_tmp, "owner-detection.json")
CFG.OWNER_PRINT_PATH = PRINT
CFG.OWNER_PREF_PATH = PREF
CFG.OWNER_VERIFY = None
CFG.OWNER_SHADOW = False
CFG.OWNER_GATE_PRE_ASR = False
CFG.ADDRESSING = False
CFG.SEMANTIC_ENDPOINT = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.CORPUS_RETAIN = False
CFG.INCOGNITO = False
CFG.OWNER_GUIDED_LISTEN_DELAY_S = 0.0
SR = CFG.SAMPLE_RATE

# Hermetic mic: never this machine's real input (per-mic plan T6; the
# keyed-mic cases are test_owner_per_mic_gate.py's).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes  # noqa: E402
_owner_fakes.pin_unkeyed_mic()

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32)
    return v / float(np.linalg.norm(v))


OWNER_VEC = unit(np.random.default_rng(1).standard_normal(256))
STRANGER_VEC = unit(np.random.default_rng(2).standard_normal(256))
_orth = unit(STRANGER_VEC - float(np.dot(STRANGER_VEC, OWNER_VEC)) * OWNER_VEC)


def scoring(score: float) -> np.ndarray:
    """A vector scoring exactly `score` against OWNER_VEC."""
    return unit(score * OWNER_VEC + np.sqrt(1 - score ** 2) * _orth)


# The clip's first sample picks its vector; scored vectors are registered.
VECS: dict[float, np.ndarray] = {0.5: OWNER_VEC, -0.5: STRANGER_VEC}
MARK = 0.0123          # guided-enrolment clips (owner), as in the other suite


def clip(seconds: float, who="owner", score: float | None = None) -> np.ndarray:
    a = np.random.default_rng(5).standard_normal(int(SR * seconds)).astype(
        np.float32) * 0.1
    if score is not None:
        key = round(0.3 + score / 10, 6)
        VECS[key] = scoring(score)
        a[0] = key
    else:
        a[0] = 0.5 if who == "owner" else -0.5
    return a


def guided_clip(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    room = lambda k: rng.standard_normal(k).astype(np.float32) * 0.001
    a = np.concatenate([room(int(0.4 * SR)),
                        rng.standard_normal(3 * SR).astype(np.float32) * 0.1,
                        room(int(0.5 * SR))])
    a[::997] = MARK
    a[0] = 0.0    # not a turn-clip key
    return a


def stub_embed(audio, sr):
    if int(np.sum(np.isclose(audio, MARK, atol=1e-7))) > 3:
        return OWNER_VEC
    return VECS.get(round(float(audio[0]), 6))


owner.embed = stub_embed
owner.available = lambda: True


def drop_rows(trace=False) -> list[dict]:
    path = CFG.DROP_LOG_PATH
    if trace:
        root, ext = os.path.splitext(path)
        path = f"{root}.trace{ext}"
    try:
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


class FakeServer:
    def __init__(self):
        self.acts = {}

    def register_act(self, name, handler):
        self.acts[name] = handler

    def __getattr__(self, name):
        if name.startswith("register"):
            return lambda *a, **k: None
        raise AttributeError(name)


def make(transcripts: dict[str, str] | None = None):
    sess = VoiceSession(no_ears=True)
    sess._set_mic_mute(False)
    transcripts = transcripts or {}

    def transcribe(audio):
        if int(np.sum(np.isclose(audio, MARK, atol=1e-7))) > 3:
            return "the quick brown fox", 0.0
        return transcripts.get("owner" if audio[0] > 0 else "stranger",
                               "hello there"), 0.0

    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=transcribe,
        input_level=0.0, echo_floor=0.0, coupled=False, capturing=False,
        mark_alive=lambda: None, quiet_for=99.0, rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    spoken: list[str] = []
    stops: list[int] = []
    sess.mouth = SimpleNamespace(
        muted=False, stop=lambda salvage=False: stops.append(1),
        drop_salvage=lambda: None, is_speaking=False,
        delivery_fault=lambda: "", say=spoken.append, say_now=spoken.append,
        wait_until_quiet=lambda timeout=0: True,
        play_audio=lambda a: None, first_audio_at=None,
        silent_for=5.0, has_salvage=False, resume=lambda: None,
    )
    sent: list[str] = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    sess._resume_reply = lambda *a, **k: None
    logged: list[str] = []
    sess._log = logged.append
    server = FakeServer()
    sess._state_register_acts(server)
    return SimpleNamespace(sess=sess, sent=sent, spoken=spoken, stops=stops,
                           acts=server.acts, logged=logged)


def hear(sess, voice):
    sess._process_utterance(voice, False, clock.now(), (), 0, voice)


def act(t, name, **params):
    out = t.acts[name](params)
    return out[0], out[1]


def fresh():
    for p in (PRINT, PREF):
        if os.path.exists(p):
            os.remove(p)


def record_print(loo=0.95):
    owner.OwnerPrint(path=PRINT).install(OWNER_VEC, n=5, loo_median=loo)


def stat(path):
    if not os.path.exists(path):
        return None, None
    return open(path, "rb").read(), os.path.getmtime(path)


# ---------------------------------------------------------------------------
print("\n\033[1mT4. the default rule\033[0m")


def active_for(status, pref=None, env=None):
    fresh()
    if pref is not None:
        owner.set_preference(pref)
    CFG.OWNER_VERIFY = env
    try:
        return owner.detection_active(status)
    finally:
        CFG.OWNER_VERIFY = None


check("recorded print, no preference: ON", active_for("recorded"), True)
check("no print: off", active_for("none"), False)
check("legacy print: off", active_for("legacy"), False)
check("unreadable print: off", active_for("unreadable"), False)
check("recorded print, preference off: off", active_for("recorded", "off"), False)
check("no print, preference on: active (but abstaining, below)",
      active_for("none", "on"), True)
check("env 0 forces off over a recorded print and 'on'",
      active_for("recorded", "on", env=False), False)
check("env 1 forces on with no print", active_for("none", env=True), True)
fresh()
with open(PREF, "w") as fh:
    fh.write("{broken")
check("an unreadable preference file reads as default, never 'on'",
      (owner.preference(), owner.detection_active("none")), ("default", False))

# ---------------------------------------------------------------------------
print("\n\033[1mT3. the toggle is live — same session, no restart\033[0m")
fresh()
record_print()
t = make()
hear(t.sess, clip(2.0, "stranger"))
check("recorded print, default: a stranger is ignored", t.sent, [])
check("owner_set off is accepted", act(t, "owner_set", enabled=False)[0], True)
hear(t.sess, clip(2.0, "stranger"))
check("...the very next stranger utterance is answered", t.sent, ["hello there"])
act(t, "owner_set", enabled=True)
hear(t.sess, clip(2.0, "stranger"))
check("...and on again ignores it", t.sent, ["hello there"])
check("the preference file says on, the print file has no switch in it",
      (json.load(open(PREF)), "owner_detection" in (stat(PRINT)[0] or b"").decode()
       if os.path.exists(PRINT) else "print deleted"),
      ({"owner_detection": "on"}, False))

# ---------------------------------------------------------------------------
print("\n\033[1mT2/T1. toggle-off never deletes or writes; the print survives "
      "restart\033[0m")
fresh()
record_print()
before = stat(PRINT)
t = make()
resets: list[int] = []
real_reset = t.sess._owner.reset
t.sess._owner.reset = lambda: (resets.append(1), real_reset())[1]
act(t, "owner_set", enabled=False)
for _ in range(10):
    hear(t.sess, clip(2.0, "stranger"))
act(t, "owner_set", enabled=True)
act(t, "owner_set", enabled=False)
check("owner.json bytes and mtime unchanged across toggles and 10 utterances",
      stat(PRINT), before)
check("OwnerPrint.reset never called", resets, [])
t2 = make()
check("a restart with detection off still finds the recorded print",
      (t2.sess._owner.status, stat(PRINT)), ("recorded", before))
CFG.OWNER_SHADOW = True
t3 = make()
CFG.OWNER_SHADOW = False
check("...and with shadow on (it used to delete prints on launch)",
      (t3.sess._owner.status, stat(PRINT)), ("recorded", before))

# ---------------------------------------------------------------------------
print("\n\033[1mT5/T6. no silent enrolment, no live reinforcement\033[0m")
fresh()
for env, shadow in ((True, False), (None, True), (True, True)):
    CFG.OWNER_VERIFY, CFG.OWNER_SHADOW = env, shadow
    t = make()
    for _ in range(20):
        hear(t.sess, clip(2.5, "owner"))
    check(f"no print (VERIFY={env}, SHADOW={shadow}): 20 long utterances "
          f"never create owner.json",
          (os.path.exists(PRINT), t.sess._owner.status, len(t.sent)),
          (False, "none", 20))
CFG.OWNER_VERIFY, CFG.OWNER_SHADOW = True, True
record_print()
before = stat(PRINT)
t = make()
centroid = t.sess._owner._centroid.copy()
for _ in range(20):
    hear(t.sess, clip(2.5, "owner"))
check("recorded print: 20 accepted owner utterances leave the file alone",
      (len(t.sent), stat(PRINT)), (20, before))
check("...and the live centroid does not move",
      np.array_equal(t.sess._owner._centroid, centroid))
CFG.OWNER_VERIFY, CFG.OWNER_SHADOW = None, False

# ---------------------------------------------------------------------------
print("\n\033[1mT16. legacy and unreadable prints\033[0m")
fresh()
legacy = '{"embedding": %s, "n": 56}' % (OWNER_VEC.tolist(),)
with open(PRINT, "w") as fh:
    fh.write(legacy)
act_pref = owner.set_preference("on")
t = make()
hear(t.sess, clip(2.0, "stranger"))
check("legacy print with detection on: status legacy, stranger accepted",
      (t.sess._owner.status, t.sent), ("legacy", ["hello there"]))
check("...the legacy file is untouched", open(PRINT).read(), legacy)
fresh()
owner.set_preference("on")
with open(PRINT, "w") as fh:
    fh.write("{garbage")
t = make()
for _ in range(5):
    hear(t.sess, clip(2.5, "stranger"))
aside = [n for n in os.listdir(_tmp) if n.startswith("owner.json.bad-")]
check("garbage file: unreadable, set aside, every voice accepted",
      (t.sess._owner.status, bool(aside), len(t.sent)), ("unreadable", True, 5))
check("...and nothing re-enrols", os.path.exists(PRINT), False)
check("...the session said so on screen",
      any("could not be read" in text for _, text in t.sess.ui.lines))
for n in aside:
    os.remove(os.path.join(_tmp, n))

# ---------------------------------------------------------------------------
print("\n\033[1mT15. remote audio without a phone print is accepted, not judged by desk prints\033[0m")
fresh()
record_print()
t = make()
t.sess._active_transport = Transport(source=None, sink=None,
                                     text=lambda s: None, display=None)
check("remote transport: a stranger is accepted, 'abstain (no phone voiceprint)'",
      t.sess._check_owner(clip(2.0, "stranger")), (True, "abstain (no phone voiceprint)"))
from vori.transport import LocalTransport  # noqa: E402
t.sess._active_transport = LocalTransport(t.sess)
check("local: the same stranger is rejected",
      t.sess._check_owner(clip(2.0, "stranger"))[0], False)

# ---------------------------------------------------------------------------
print("\n\033[1mlockout guard: the live threshold follows the print\033[0m")
fresh()
record_print(loo=0.78)          # a loose enrolment: threshold 0.63
t = make()
check("a loose print's owner at 0.66 is accepted (fixed 0.70 would refuse)",
      t.sess._check_owner(clip(2.0, score=0.66))[0], True)
check("...a voice at 0.60 still is not",
      t.sess._check_owner(clip(2.0, score=0.60))[0], False)

print("\n\033[1maccepts and abstains are logged too, one line each\033[0m")
before = len(drop_rows(trace=True))
t.sess._check_owner(clip(2.0, score=0.80))
t.sess._check_owner(clip(0.3, score=0.80), min_seconds=CFG.OWNER_MIN_WAKE_SECONDS)
rows = drop_rows(trace=True)[before:]
check("an accept writes a trace row with its score; a short clip an abstain row",
      [(r["kind"], r["path"], r.get("score")) for r in rows],
      [("owner_accept", "post_asr", 0.8), ("owner_abstain", "post_asr", None)])

# ---------------------------------------------------------------------------
print("\n\033[1mT13. the near-miss notice\033[0m")
now = [0.0]


def tracker():
    now[0] = 0.0
    return owner.NoticeTracker(now=lambda: now[0])


def reject(tr, score, dt=0.0):
    now[0] += dt
    return tr.record(score, 0.70)


tr = tracker()
reject(tr, 0.65)
reject(tr, 0.65, 10)
check("2 near misses in 90 s: no notice", tr.notice, None)
reject(tr, 0.65, 10)
check("3 in 90 s: one near_miss notice", (tr.notice or {}).get("kind"), "near_miss")
tr = tracker()
reject(tr, 0.65)
reject(tr, 0.65, 50)
reject(tr, 0.65, 50)
check("3 over 100 s: none", tr.notice, None)
tr = tracker()
for _ in range(3):
    reject(tr, 0.59, 1)
check("0.59 is not a near miss (band is 0.60 to under 0.70)",
      (tr.notice, tr.record(0.59, 0.70)["near_misses"]), (None, 0))
check("0.60 is", tr.record(0.60, 0.70)["near_miss"], True)
check("0.70 is not (that is an accept)", tr.record(0.70, 0.70)["near_miss"], False)
tr = tracker()
for _ in range(3):
    reject(tr, 0.65, 1)
tr.clear()
for _ in range(3):
    reject(tr, 0.65, 1)
check("cooldown: after a notice is shown, not again within 30 min",
      tr.notice, None)
now[0] += CFG.OWNER_NEAR_MISS_COOLDOWN_S
for _ in range(3):
    reject(tr, 0.65, 1)
check("...and again after it", (tr.notice or {}).get("kind"), "near_miss")
tr = tracker()
for _ in range(3):
    reject(tr, 0.65, 1)
tr.dismiss()
now[0] += 10 * CFG.OWNER_NEAR_MISS_COOLDOWN_S
for _ in range(10):
    reject(tr, 0.65, 1)
check("Dismiss silences both triggers for the rest of the session", tr.notice, None)
tr = tracker()
for _ in range(4):
    reject(tr, 0.30, 60)
check("wide trigger: 4 rejections of any score: none", tr.notice, None)
reject(tr, 0.30, 60)
check("...5 within 10 min: a 'rejections' notice",
      (tr.notice or {}).get("kind"), "rejections")
tr.clear()
for _ in range(10):
    reject(tr, 0.30, 1)
check("...once per session only", tr.notice, None)
tr = tracker()
for _ in range(5):
    reject(tr, 0.30, 160)
check("5 rejections spread over 10m40s: none", tr.notice, None)

# through the session, on the paths that judge
fresh()
record_print()
t = make({"stranger": "vori stop"})
for _ in range(2):
    hear(t.sess, clip(2.0, score=0.65))
before = len(drop_rows(trace=True))
t.sess._check_owner(clip(2.0, score=0.65), min_seconds=CFG.OWNER_MIN_WAKE_SECONDS)
view = t.sess._owner_view()
check("near misses on the override path and a direct wake-style call count "
      "together: notice raised", (view["notice"] or {}).get("kind"), "near_miss")
rows = drop_rows(trace=True)[before:]
check("each rejection's counters go to drop-log.trace.jsonl",
      [(r["kind"], r["near_misses"], r["raised"]) for r in rows],
      [("owner_rejection", 3, "near_miss")])
check("the stranger's 'vori stop' never stopped anything", t.stops, [])

print("\n\033[1mT14. the notice is never spoken\033[0m")
check("nothing was said, sent, or remembered for it",
      (t.spoken, t.sent), ([], []))
lines = [text for _, text in t.sess.ui.lines]
check("no transcript line mentions the notice",
      any("ignoring this voice" in x for x in lines + t.logged), False)
src = inspect.getsource(t.sess._owner_rejected) + inspect.getsource(owner.NoticeTracker)
code = "\n".join(line.split("#")[0] for line in src.splitlines()
                 if not line.strip().startswith(('"', "'", "-", "`"))
                 and "never" not in line)
check("the notice path calls no mouth, speaker, turn, swallow or attention code",
      [w for w in ("mouth", ".speaker(", "_send_turn", "_remember_swallowed",
                   "attention", "_log(") if w in code], [])
hear(t.sess, clip(2.0, "owner"))
check("an accepted owner turn clears it", t.sess._owner_view()["notice"], None)

# ---------------------------------------------------------------------------
print("\n\033[1mT17. acts and settings.owner\033[0m")
fresh()
t = make()
v = t.sess._owner_view()
check("no print: inactive, status none, can record",
      (v["active"], v["print"]["status"], v["can_record"], v["preference"]),
      (False, "none", True, "default"))
check("delete with no print is refused with a reason",
      act(t, "owner_delete_print"), (False, "There's no voiceprint to delete."))
CFG.OWNER_VERIFY = True
check("env override: the switch refuses and says why",
      act(t, "owner_set", enabled=False)[0], False)
check("...view shows the override", t.sess._owner_view()["env_override"], "on")
CFG.OWNER_VERIFY = None
CFG.INCOGNITO = True
check("incognito: Record refused", act(t, "owner_enrol_start")[1],
      "Incognito is on, so a voiceprint can't be saved.")
CFG.INCOGNITO = False
owner.available = lambda: False
check("no voiceprint model: Record refused",
      act(t, "owner_enrol_start")[0], False)
owner.available = lambda: True
t.sess._active_transport = Transport(source=None, sink=None,
                                     text=lambda s: None, display=None)
check("phone is the input: Record starts, for the phone's print",
      (act(t, "owner_enrol_start")[0], t.sess._owner_enrol.mic_key),
      (True, owner.REMOTE_KEY))
act(t, "owner_enrol_cancel")
t.sess._owner_enrol.join(5)
t.sess._owner_enrol_close()
t.sess._active_transport = LocalTransport(t.sess)

record_print()
owner.set_preference("on")
t = make()
check("delete removes the file only", act(t, "owner_delete_print")[0], True)
check("...file gone, preference kept, status none, live gate abstains",
      (os.path.exists(PRINT), owner.preference(), t.sess._owner.status,
       t.sess._check_owner(clip(2.0, "stranger"))),
      (False, "on", "none", (True, "abstain (no voiceprint recorded)")))

# ---------------------------------------------------------------------------
print("\n\033[1mT11 + live swap. guided recording through the session\033[0m")
fresh()
t = make({"stranger": "vori stop"})
overrides: list[str] = []
t.sess._handle_override = lambda cmd, text, tok: overrides.append(cmd)
rows_before = len(drop_rows())
check("Record starts", act(t, "owner_enrol_start"), (True, "Recording started."))
check("a second start is refused while one runs",
      act(t, "owner_enrol_start")[0], False)
check("delete is refused during enrolment",
      act(t, "owner_delete_print")[1], "Finish or cancel the recording first.")
enrol = t.sess._owner_enrol


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


wait_for(lambda: enrol.state == "listening")
hear(t.sess, clip(2.0, "stranger"))       # "vori stop", mid-enrolment
wait_for(lambda: enrol.state == "listening")
check("spoken 'vori stop' during enrolment: no override, no turn",
      (overrides, t.sent, t.stops), ([], [], []))
check("...and no 'not the owner' drop row",
      [r for r in drop_rows()[rows_before:] if "not the owner" in r["reason"]], [])
worker = threading.Thread(target=t.sess._typed_worker, daemon=True)
worker.start()
t.sess._on_typed_line("typed while recording")
wait_for(lambda: "typed while recording" in t.sent)
t.sess._typed_q.put(None)
worker.join(2)
check("a typed line mid-enrolment still reaches the model",
      "typed while recording" in t.sent)
for i in range(5):
    wait_for(lambda: enrol.state == "listening")
    done = enrol.view()["done"]
    hear(t.sess, guided_clip(i))
    wait_for(lambda: enrol.view()["done"] > done or not enrol.active)
enrol.join(5)
v = t.sess._owner_view()
check("five guided clips through the utterance path: finished and recorded",
      (enrol.state, v["print"]["status"], v["print"]["samples"]),
      ("finished", "recorded", 5))
check("the model never saw a word of it", t.sent, ["typed while recording"])
check("default ON once recorded, with no restart",
      (v["active"], v["protecting"]), (True, True))
check("...the new print gates the very next stranger in the same session",
      t.sess._check_owner(clip(2.0, "stranger"))[0], False)
check("close clears the finished recording from the view",
      (act(t, "owner_enrol_close")[0], t.sess._owner_view()["enrolment"]),
      (True, None))

fresh()
t = make()
act(t, "owner_enrol_start")
enrol = t.sess._owner_enrol
wait_for(lambda: enrol.state == "listening")
hear(t.sess, guided_clip(1))
check("cancel mid-recording", act(t, "owner_enrol_cancel")[0], True)
enrol.join(5)
check("...cancelled, nothing saved, preference untouched",
      (enrol.state, os.path.exists(PRINT), os.path.exists(PREF)),
      ("cancelled", False, False))

# ---------------------------------------------------------------------------
print("\n\033[1mT21. the model warms on live enable, off the caller's thread\033[0m")
fresh()
t = make()
warmed: list[str] = []
real_warm = owner.warm
owner.warm = lambda active=None: warmed.append(threading.current_thread().name)
act(t, "owner_set", enabled=True)
wait_for(lambda: warmed)
owner.warm = real_warm
check("warm called once, on another thread",
      (len(warmed), warmed[0] != threading.current_thread().name if warmed else None),
      (1, True))

# ---------------------------------------------------------------------------
print("\n\033[1mper-mic plan T9. prints, mic, and the acts on the wire\033[0m")
fresh()
if os.path.exists(PRINT + ".v1"):
    os.remove(PRINT + ".v1")
fake = _owner_fakes.FakeDevices(_owner_fakes.standard_refs()[0])
built_in, airpods = _owner_fakes.standard_refs()
fake.listed = [built_in]
BUILT, AIR = "BuiltInMicrophoneDevice", "AA-BB-CC-DD:input"
try:
    t = make()
    v = t.sess._owner_view()
    check("0 prints: an empty list, and the mic in use",
          (v["prints"], v["mic"]),
          ([], {"key_id": owner.key_id(BUILT), "label": "MacBook Pro Microphone",
                "has_print": False}))
    record_print()                         # a v1-era single print: `unknown`
    t = make()
    v = t.sess._owner_view()
    check("1 print (from before per-mic): the unknown row",
          [(r["key_id"], r["label"], r["in_use"], r["connected"], r["status"],
            r["samples"]) for r in v["prints"]],
          [("unknown", "unknown mic", False, False, "recorded", 5)])
    t.sess._owner.install(STRANGER_VEC, n=5, loo_median=0.9, key=AIR,
                          label="AirPods Pro")
    t.sess._owner.install(OWNER_VEC, n=5, loo_median=0.9, key=BUILT,
                          label="Old name")
    v = t.sess._owner_view()
    rows = {r["key_id"]: r for r in v["prints"]}
    check("3 prints: one row each, the unknown one last",
          [r["key_id"] for r in v["prints"]][-1], "unknown")
    check("the in-use mic's row: in use, connected, live name",
          (rows[owner.key_id(BUILT)]["in_use"], rows[owner.key_id(BUILT)]["connected"],
           rows[owner.key_id(BUILT)]["label"]),
          (True, True, "MacBook Pro Microphone"))
    check("a mic not plugged in: not connected, stored label",
          (rows[owner.key_id(AIR)]["connected"], rows[owner.key_id(AIR)]["label"]),
          (False, "AirPods Pro"))
    check("mic.has_print for the in-use mic", v["mic"]["has_print"], True)
    wire = json.dumps(v)
    check("the published view holds no raw device id",
          [x for x in (BUILT, AIR, "AA-BB") if x in wire], [])
    check("...and no embedding", "embedding" in wire, False)

    check("delete with no key_id among several: refused, nothing deleted",
          (act(t, "owner_delete_print"), len(t.sess._owner.entries())),
          ((False, "Choose which voiceprint to delete."), 3))
    check("an unknown key_id: refused with a reason",
          act(t, "owner_delete_print", key_id="ffffffffffff"),
          (False, "That voiceprint isn't on this computer."))
    check("a raw device id is not a key_id",
          act(t, "owner_delete_print", key_id=AIR)[0], False)
    check("delete one of three by key_id", act(t, "owner_delete_print",
                                                key_id=owner.key_id(AIR))[0], True)
    check("...leaves the other two, on disk too",
          (sorted(t.sess._owner.entries()),
           sorted(json.load(open(PRINT))["prints"])),
          (sorted([BUILT, "unknown"]), sorted([BUILT, "unknown"])))

    check("attribute: refused while this mic already has a print",
          act(t, "owner_attribute_unknown")[0], False)
    act(t, "owner_delete_print", key_id=owner.key_id(BUILT))
    check("attribute the unknown print to the in-use mic",
          act(t, "owner_attribute_unknown"), (True, "Done."))
    check("...it is now the built-in mic's",
          [(r["key_id"], r["in_use"]) for r in t.sess._owner_view()["prints"]],
          [(owner.key_id(BUILT), True)])
    check("attribute again: nothing to attribute",
          act(t, "owner_attribute_unknown")[0], False)

    t.sess._owner.install(STRANGER_VEC, n=5, loo_median=0.9, key=AIR, label="AirPods Pro")
    t.sess._owner_enrol = SimpleNamespace(active=True)
    check("delete refused mid-recording",
          act(t, "owner_delete_print", key_id=owner.key_id(AIR)),
          (False, "Finish or cancel the recording first."))
    t.sess._owner_enrol = None
    t.sess._set_owner("reset")
    check("/owner reset deletes every print and says how many",
          (t.sess._owner.status, any("2 voiceprints deleted" in x
                                     for _, x in t.sess.ui.lines)),
          ("none", True))

    record_print()
    t = make()
    act(t, "owner_delete_print")
    check("the only print, no key_id (an older client): deleted, status none",
          t.sess._owner_view()["print"]["status"], "none")
    t.sess._active_transport = Transport(source=None, sink=None,
                                         text=lambda s: None, display=None)
    check("on the phone: mic is null", t.sess._owner_view()["mic"], None)
finally:
    fake.restore()

print()
if all(_results):
    print(f"  \033[1mowner setting: {len(_results)}/{len(_results)} passed\033[0m")
    sys.exit(0)
print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m")
sys.exit(1)
