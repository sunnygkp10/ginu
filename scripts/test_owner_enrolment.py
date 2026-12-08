#!/usr/bin/env python3
"""Guided voiceprint recording (owner-detection spec §3.3, tests T7-T10).

Drives `owner_enrol.GuidedEnrolment` end to end on its own thread with
synthetic clips — no microphone, no model. Stub points:

- **levels** (too short, too noisy, clipped) are real: the clips are built
  from a quiet lead-in, a louder "speech" stretch and a quiet tail, and
  `owner_enrol.measure` reads them as any captured buffer.
- **the embedder** is a stub keyed on marker samples written into the clip
  every 997 samples (`MARK`), so a clip's two halves can belong to two
  different "speakers" and the two-halves check has something to find.
- **vori's own voice** is a stub `is_own_voice` keyed on a marker too.
- **the clock** for the 10-minute timeout is injected (`now=`).

    uv run scripts/test_owner_enrolment.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-owner-enrol-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

import numpy as np  # noqa: E402

from vori import owner, owner_enrol  # noqa: E402
from vori.config import CFG  # noqa: E402

CFG.OWNER_GUIDED_LISTEN_DELAY_S = 0.0
CFG.INCOGNITO = False
SR = CFG.SAMPLE_RATE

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


def rand(seed: int) -> np.ndarray:
    return unit(np.random.default_rng(seed).standard_normal(256))


OWNER = rand(1)
STRANGER = rand(2)
# Close enough to pass the per-sample "same speaker" check against the owner
# (cos 0.72 >= 0.70) but not the final leave-one-out one (< 0.75).
_orth = unit(STRANGER - float(np.dot(STRANGER, OWNER)) * OWNER)
NEAR = unit(0.72 * OWNER + np.sqrt(1 - 0.72 ** 2) * _orth)

MARK = {"owner": 0.0123, "stranger": 0.0456, "near": 0.0789, "vori": 0.0321}
VEC = {"owner": OWNER, "stranger": STRANGER, "near": NEAR, "vori": OWNER}
STEP = 997


def make_clip(speech_s=3.0, who="owner", second=None, noise=0.001, level=0.1,
              clip_frac=0.0, seed=0) -> np.ndarray:
    """0.4 s room, `speech_s` of speech, 0.5 s room. `second` makes the
    second half of the speech another speaker's (by marker)."""
    rng = np.random.default_rng(seed)
    lead, tail = int(0.4 * SR), int(0.5 * SR)
    n = int(speech_s * SR)
    room = lambda k: rng.standard_normal(k).astype(np.float32) * noise
    speech = rng.standard_normal(n).astype(np.float32) * level + room(n)
    a = np.concatenate([room(lead), speech, room(tail)])
    total = len(a)
    for i in range(0, total, STEP):
        who_here = who if (second is None or i < total // 2) else second
        a[i] = MARK[who_here]
    if clip_frac:
        idx = rng.choice(np.arange(lead, lead + n), int(clip_frac * total),
                         replace=False)
        a[idx] = 1.0
    return a


def stub_embed(audio, sr):
    counts = {k: int(np.sum(np.isclose(audio, m, atol=1e-7)))
              for k, m in MARK.items()}
    who = max(counts, key=counts.get)
    return VEC[who] if counts[who] else None


def stub_own_voice(audio) -> bool:
    return int(np.sum(np.isclose(audio, MARK["vori"], atol=1e-7))) > 3


class Run:
    """One enrolment with every emitted view recorded."""

    def __init__(self, path, now=time.monotonic, embed=stub_embed):
        self.views: list[dict] = []
        self.said: list[str] = []
        self.saved = 0
        self.cond = threading.Condition()
        self.print = owner.OwnerPrint(path=path)
        self.e = owner_enrol.GuidedEnrolment(
            self.print, on_change=self._changed, say=self.said.append,
            embed=embed, is_own_voice=stub_own_voice,
            on_saved=self._on_saved, now=now)

    def _on_saved(self):
        self.saved += 1

    def _changed(self, view):
        with self.cond:
            self.views.append(view)
            self.cond.notify_all()

    def wait(self, pred, timeout=5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self.cond:
            while not pred():
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.cond.wait(left)
            return True

    def feed(self, audio) -> dict:
        """Wait until listening, offer one clip, return the view after it
        was judged (the first prompting/terminal view after checking)."""
        assert self.wait(lambda: self.e.state == "listening"), self.e.state
        mark = len(self.views)
        assert self.e.offer(audio)

        def judged():
            seen_check = False
            for v in self.views[mark:]:
                if v["state"] == "checking":
                    seen_check = True
                elif seen_check and v["state"] != "checking":
                    return True
            return False
        assert self.wait(judged), self.views[mark:]
        return self.e.view()


path_n = iter(range(1000))


def fresh_path() -> str:
    return os.path.join(_tmp, f"owner-{next(path_n)}.json")


writes: list[str] = []
_real_write = owner.disk.write_json_atomic


def counting_write(path, obj, **kw):
    writes.append(path)
    return _real_write(path, obj, **kw)


owner.disk.write_json_atomic = counting_write

# ---------------------------------------------------------------------------
print("\n\033[1mT7. the happy path\033[0m")
path = fresh_path()
r = Run(path)
writes.clear()
r.e.start()
ticks = []
for i in range(5):
    v = r.feed(make_clip(seed=i))
    ticks.append([it["ok"] for it in v["items"]])
r.e.join(5)
check("five good clips: finished", r.e.state, "finished")
check("each good sample ticks its slot and the count moves on",
      ticks, [[True] + [None] * 4, [True] * 2 + [None] * 3,
              [True] * 3 + [None] * 2, [True] * 4 + [None], [True] * 5])
check("'n of 5' tracks the ticks", [v["done"] for v in r.views if v["state"] == "finished"], [5])
check("written exactly once (one staged write, renamed into place)",
      [w for w in writes if w.startswith(path)], [f"{path}.new"])
check("no staging file is left behind", os.path.exists(f"{path}.new"), False)
saved = owner.OwnerPrint(path=path)
check("the file is a guided print of five samples",
      (saved.status, saved.samples), (owner.PRINT_RECORDED, 5))
check("...with the enrolment's leave-one-out median recorded",
      saved._loo_median is not None and saved._loo_median > 0.99)
check("the live object was swapped in (no restart needed)",
      r.print.confident and r.print.status == owner.PRINT_RECORDED)
check("on_saved ran once", r.saved, 1)
check("vori talked it through: intro, a prompt per phrase, 'got it'",
      r.said[0].startswith("Let's record your voiceprint")
      and sum("Got it." in s for s in r.said) == 4
      and sum("Phrase" in s for s in r.said) == 5)
check("states seen in order: prompting, listening, checking … finished",
      [s for s in dict.fromkeys(v["state"] for v in r.views)],
      ["prompting", "listening", "checking", "finished"])

# ---------------------------------------------------------------------------
print("\n\033[1mT8. each quality rejection names its reason, saves nothing, "
      "and the slot is re-asked\033[0m")
CASES = [
    ("too_short", make_clip(speech_s=1.0)),
    ("clipped", make_clip(clip_frac=0.02)),
    ("noisy", make_clip(noise=0.025, level=0.1)),
    ("own_voice", make_clip(who="vori")),
    ("two_speakers", make_clip(speech_s=4.0, who="owner", second="stranger")),
]
for reason, bad in CASES:
    path = fresh_path()
    r = Run(path)
    r.e.start()
    v = r.feed(bad)
    first = v["items"][0]
    check(f"{reason}: slot 1 shows ok=false with its reason",
          (first["ok"], first["reason"]), (False, owner_enrol.REASONS[reason]))
    check(f"{reason}: the slot did not advance, nothing written",
          (v["step"], v["done"], os.path.exists(path)), (1, 0, False))
    check(f"{reason}: vori says the reason once",
          sum(owner_enrol.REASONS[reason] in s for s in r.said), 1)
    v = r.feed(make_clip(seed=9))
    check(f"{reason}: a good clip then passes the same slot",
          (v["items"][0]["ok"], v["done"]), (True, 1))
    r.e.cancel()
    r.e.join(5)

path = fresh_path()
r = Run(path)
r.e.start()
r.feed(make_clip(seed=1))
r.feed(make_clip(seed=2))
v = r.feed(make_clip(who="stranger"))
check("from the third sample on, a different voice is 'more than one voice'",
      v["items"][2]["reason"], owner_enrol.REASONS["two_speakers"])
for _ in range(2):
    v = r.feed(make_clip(speech_s=1.0))
check("three failures in a row on one slot add a tip for that reason",
      (v["tip"], v["items"][2]["reason"]),
      (None, owner_enrol.REASONS["too_short"]))
v = r.feed(make_clip(speech_s=1.0))
check("...the third same-reason failure shows the tip",
      v["tip"], owner_enrol.TIPS["too_short"])
r.e.cancel()
r.e.join(5)

# ---------------------------------------------------------------------------
print("\n\033[1mT9. a corrupted print cannot be saved\033[0m")
path = fresh_path()
r = Run(path)
writes.clear()
r.e.start()
for i in range(4):
    r.feed(make_clip(seed=i))
v = r.feed(make_clip(who="near"))
check("(a) a near voice passes the per-sample check (slot 5 ticked first)",
      any(x["items"][4]["ok"] is True for x in r.views))
check("(a) ...but the final leave-one-out check reopens that slot",
      (v["items"][4]["ok"], v["items"][4]["reason"]),
      (False, owner_enrol.REASONS["inconsistent"]))
check("(a) ...and nothing was written", (os.path.exists(path), writes), (False, []))
v = r.feed(make_clip(seed=7))
r.e.join(5)
check("(a) the re-asked slot then saves", (r.e.state, os.path.exists(path)),
      ("finished", True))

# (b) the write raises: error, never finished, old print intact
path = fresh_path()
old = owner.OwnerPrint(path=path)
old.install(STRANGER, n=5, loo_median=0.9)
old_bytes = open(path, "rb").read()


def failing_write(p, obj, **kw):
    raise OSError("disk full")


r = Run(path)
owner.disk.write_json_atomic = failing_write
r.e.start()
for i in range(5):
    r.feed(make_clip(seed=i))
r.e.join(5)
owner.disk.write_json_atomic = counting_write
check("(b) a failing write ends in error, never finished",
      (r.e.state, any(v["state"] == "finished" for v in r.views)), ("error", False))
check("(b) the old print file is untouched", open(path, "rb").read(), old_bytes)
check("(b) the live print is still the old one",
      round(r.print.verify(STRANGER)[1], 3), 1.0)
check("(b) on_saved never ran", r.saved, 0)

# (c) incognito: install refuses outright
CFG.INCOGNITO = True
path = fresh_path()
r = Run(path)
r.e.start()
for i in range(5):
    r.feed(make_clip(seed=i))
r.e.join(5)
CFG.INCOGNITO = False
check("(c) incognito: error, no file", (r.e.state, os.path.exists(path)),
      ("error", False))

# (d) written but does not read back: error, old print intact on disk
path = fresh_path()
old = owner.OwnerPrint(path=path)
old.install(STRANGER, n=5, loo_median=0.9)
old_bytes = open(path, "rb").read()


def garbage_write(p, obj, **kw):
    with open(p, "w") as fh:
        fh.write("{garbage")


r = Run(path)
owner.disk.write_json_atomic = garbage_write
r.e.start()
for i in range(5):
    r.feed(make_clip(seed=i))
r.e.join(5)
owner.disk.write_json_atomic = counting_write
check("(d) a file that doesn't read back ends in error",
      (r.e.state, any(v["state"] == "finished" for v in r.views)), ("error", False))
check("(d) ...and the old print on disk is exactly as it was",
      open(path, "rb").read(), old_bytes)
check("(d) ...with no staging or set-aside file left",
      sorted(n for n in os.listdir(_tmp) if n.startswith(os.path.basename(path) + ".")),
      [])

# ---------------------------------------------------------------------------
print("\n\033[1mT10. cancel and timeout save nothing\033[0m")
path = fresh_path()
old = owner.OwnerPrint(path=path)
old.install(STRANGER, n=5, loo_median=0.9)
old_bytes = open(path, "rb").read()
r = Run(path)
r.e.start()
for i in range(3):
    r.feed(make_clip(seed=i))
r.e.cancel()
r.e.join(5)
check("cancel after 3 samples: cancelled", r.e.state, "cancelled")
check("...old print bytes unchanged, no partial file",
      (open(path, "rb").read() == old_bytes, os.path.exists(f"{path}.new")),
      (True, False))
check("...and offer() stops taking utterances",
      r.e.offer(make_clip()), False)

path = fresh_path()
t = [1000.0]
r = Run(path, now=lambda: t[0])
r.e.start()
r.feed(make_clip(seed=1))
assert r.wait(lambda: r.e.state == "listening")
t[0] += CFG.OWNER_GUIDED_TIMEOUT_S + 1
r.e.offer(make_clip(seed=2))   # judged, then the next wait finds no time left
r.e.join(5)
check("the 10-minute timeout ends in error with nothing saved",
      (r.e.state, os.path.exists(path), "timed out" in (r.e.message or "")),
      ("error", False, True))

# ---------------------------------------------------------------------------
print("\n\033[1mlistening is armed only after vori stops talking\033[0m")
path = fresh_path()
r = Run(path)
gate = threading.Event()
r.e._wait_quiet = gate.wait          # vori "still speaking" until set
r.e.start()
assert r.wait(lambda: r.e.state == "prompting")
took = r.e.offer(make_clip(seed=1))
check("an utterance while vori speaks is swallowed (not passed on)", took, True)
gate.set()
assert r.wait(lambda: r.e.state == "listening")
check("...but never judged as a sample",
      [v["items"][0]["ok"] for v in r.views], [None] * len(r.views))
r.e.cancel()
r.e.join(5)

# ---------------------------------------------------------------------------
print("\n\033[1mper-mic plan T7. a print is for the mic it was recorded on\033[0m")
import json  # noqa: E402


def mic_run(path, key, label, current):
    r = Run(path)
    r.e = owner_enrol.GuidedEnrolment(
        r.print, on_change=r._changed, say=r.said.append, embed=stub_embed,
        is_own_voice=stub_own_voice, on_saved=r._on_saved,
        mic_key=key, mic_label=label, current_key=current)
    return r


def record(r):
    r.e.start()
    for i in range(5):
        r.feed(make_clip(seed=i))
    r.e.join(5)


def prints(path):
    return json.load(open(path))["prints"]


path = fresh_path()
r = mic_run(path, "mic-a", "MacBook Pro Microphone", lambda: "mic-a")
check("the view names the mic being recorded", r.e.view()["mic_label"],
      "MacBook Pro Microphone")
record(r)
check("saved under the in-use key", (r.e.state, sorted(prints(path))),
      ("finished", ["mic-a"]))
check("...with its label", prints(path)["mic-a"]["label"], "MacBook Pro Microphone")
first = json.dumps(prints(path)["mic-a"], sort_keys=True)

r = mic_run(path, "mic-b", "AirPods Pro", lambda: "mic-b")
record(r)
check("a second mic adds a second print", sorted(prints(path)), ["mic-a", "mic-b"])
check("...and leaves the first print's JSON identical",
      json.dumps(prints(path)["mic-a"], sort_keys=True), first)
second = json.dumps(prints(path)["mic-b"], sort_keys=True)

r = mic_run(path, "mic-a", "MacBook Pro Microphone", lambda: "mic-a")
r.e._embed = lambda audio, sr: rand(77) if stub_embed(audio, sr) is not None else None
record(r)
check("re-record replaces only that mic's print",
      (json.dumps(prints(path)["mic-b"], sort_keys=True) == second,
       json.dumps(prints(path)["mic-a"], sort_keys=True) != first), (True, True))

before = open(path, "rb").read()
r = mic_run(path, "mic-a", "MacBook Pro Microphone", lambda: "mic-c")
record(r)
check("the mic changed between start and save: error, the reason said",
      (r.e.state, r.e.message), ("error", owner_enrol.MIC_CHANGED))
check("...the file bytes are unchanged", open(path, "rb").read(), before)
check("...on_saved never ran", r.saved, 0)

r = mic_run(path, "mic-a", "MacBook Pro Microphone", lambda: 1 / 0)
record(r)
check("a mic that can't be read at save: nothing saved, never a guess",
      (r.e.state, open(path, "rb").read() == before), ("error", True))

r = mic_run(path, "mic-a", "MacBook Pro Microphone", lambda: "mic-a")
r.e.start()
r.feed(make_clip(seed=1))
r.e.mic_changed()
r.e.join(5)
check("mic_changed mid-recording: stops with the mic-changed message",
      (r.e.state, r.e.message, open(path, "rb").read() == before),
      ("error", owner_enrol.MIC_CHANGED, True))

path = fresh_path()
r = mic_run(path, None, "", lambda: None)
record(r)
check("a machine that can't tell mics apart records under `unknown`",
      (r.e.state, sorted(prints(path)), r.e.view()["mic_label"]),
      ("finished", ["unknown"], "unknown mic"))

owner.disk.write_json_atomic = _real_write
print()
if all(_results):
    print(f"  \033[1mguided enrolment: {len(_results)}/{len(_results)} passed\033[0m")
    sys.exit(0)
print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m")
sys.exit(1)
