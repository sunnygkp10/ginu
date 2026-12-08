#!/usr/bin/env python3
"""Which microphone an owner decision was made on (per-mic plan T1, T3).

  §1  `mic_key` is the pure §4.1 rule: a stable device id, or None when the
      machine cannot tell mics apart (no ref, empty id, `name_only`, a
      canceller's virtual node). `key_id` hashes it — never the raw id.
  §2  Every owner row carries `mic` (the hash) and `mic_label`: the
      owner_accept / owner_abstain / owner_rejection trace rows and the
      OWNER_SHADOW row. Instrumentation only — no verdict changes.

Run:  .venv/bin/python scripts/test_owner_mic_key.py
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes as F  # noqa: E402  — first: scratches VORI_HOME

import hashlib  # noqa: E402

import numpy as np  # noqa: E402

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402

check = F.check

# ---------------------------------------------------------------------------
print("\n\033[1m1. mic_key: an id, or None when mics can't be told apart\033[0m")
built_in, airpods = F.standard_refs()
check("a stable id is the key", owner.mic_key(built_in), "BuiltInMicrophoneDevice")
check("no ref: None", owner.mic_key(None), None)
check("empty id: None", owner.mic_key(F.ref("", "Somewhere")), None)
check("whitespace id: None", owner.mic_key(F.ref("   ", "Somewhere")), None)
check("name_only: None (a name is never a key, ADR 0039)",
      owner.mic_key(F.ref("USB Mic", name_only=True)), None)
for virtual in ("echo-cancel-source", "alsa_input.pci.analog-stereo.echo-cancel",
                "echoCancel_source"):
    check(f"canceller node {virtual!r}: None", owner.mic_key(F.ref(virtual)), None)
check("a real Linux node name is a key",
      owner.mic_key(F.ref("alsa_input.usb-Blue_Yeti-00.analog-stereo")),
      "alsa_input.usb-Blue_Yeti-00.analog-stereo")

kid = owner.key_id("BuiltInMicrophoneDevice")
check("key_id is 12 hex of sha256",
      kid, hashlib.sha256(b"BuiltInMicrophoneDevice").hexdigest()[:12])
check("key_id never contains the raw id", "BuiltIn" in kid, False)
check("key_id(None) is None", owner.key_id(None), None)
check("the unknown key keeps its name", owner.key_id(owner.UNKNOWN_KEY), "unknown")
check("label is the name", owner.mic_label(airpods), "AirPods Pro")
check("label of nothing is empty", owner.mic_label(None), "")

# ---------------------------------------------------------------------------
print("\n\033[1m2. every owner row says which mic\033[0m")
tmp = F.scratch_dir()
CFG.DROP_LOG = True
CFG.DROP_LOG_PATH = os.path.join(tmp, "drop-log.jsonl")
os.environ["VORI_DROP_LOG_PATH"] = CFG.DROP_LOG_PATH
CFG.OWNER_PRINT_PATH = os.path.join(tmp, "owner.json")
CFG.OWNER_PREF_PATH = os.path.join(tmp, "owner-detection.json")
CFG.OWNER_SHADOW_LOG_PATH = os.path.join(tmp, "owner-log.jsonl")
TRACE = os.path.join(tmp, "drop-log.trace.jsonl")


def trace_rows(kind: str) -> list[dict]:
    try:
        with open(TRACE) as fh:
            return [r for r in (json.loads(x) for x in fh if x.strip())
                    if r.get("kind") == kind]
    except FileNotFoundError:
        return []


from vori.session import VoiceSession  # noqa: E402

fake = F.FakeDevices(built_in)
saved_embed = owner.embed
try:
    sess = VoiceSession(no_ears=True)
    me = F.unit(1)
    sess._owner.install(me, n=5, loo_median=0.95)
    owner.set_preference(owner.PREF_ON)
    voice = np.zeros(3 * CFG.SAMPLE_RATE, dtype=np.float32)

    owner.embed = lambda a, sr: me
    accept, _ = sess._check_owner(voice)
    row = (trace_rows("owner_accept") or [{}])[-1]
    check("an accepted turn is accepted (no behaviour change)", accept)
    check("owner_accept row carries mic = key_id of the in-use input",
          row.get("mic"), owner.key_id("BuiltInMicrophoneDevice"))
    check("...and its label", row.get("mic_label"), "MacBook Pro Microphone")

    owner.embed = lambda a, sr: F.unit(2)
    accept, _ = sess._check_owner(voice)
    row = (trace_rows("owner_rejection") or [{}])[-1]
    check("owner_rejection row carries mic", row.get("mic"),
          owner.key_id("BuiltInMicrophoneDevice"))

    owner.embed = lambda a, sr: None
    fake.switch_to(F.ref("USB Mic", name_only=True))
    sess._check_owner(voice)
    row = (trace_rows("owner_abstain") or [{}])[-1]
    check("owner_abstain row has the mic field (None: name-only)",
          "mic" in row and row["mic"] is None)
    check("...and still the human label", row.get("mic_label"), "USB Mic")

    fake.switch_to(airpods)
    CFG.OWNER_SHADOW = True
    owner.embed = lambda a, sr: me
    sess._check_owner(voice)
    with open(CFG.OWNER_SHADOW_LOG_PATH) as fh:
        shadow = [json.loads(x) for x in fh if x.strip()]
    check("shadow row carries mic", (shadow or [{}])[-1].get("mic"),
          owner.key_id("AA-BB-CC-DD:input"))
    check("no row anywhere holds the raw device id",
          "AA-BB-CC-DD" in open(TRACE).read() + open(CFG.OWNER_SHADOW_LOG_PATH).read(),
          False)
finally:
    CFG.OWNER_SHADOW = False
    owner.embed = saved_embed
    fake.restore()

# ---------------------------------------------------------------------------
print("\n\033[1m3. the input actually feeding Ears (T3)\033[0m")
from vori import devices  # noqa: E402


class FakeAec:
    def __init__(self, bound="", alive=True, boom=False):
        self.bound, self.alive, self.boom = bound, alive, boom

    def opened(self):
        if self.boom:
            raise RuntimeError("helper gone")
        return self.bound, "out"


fake = F.FakeDevices(airpods)
fake.listed = [built_in, airpods]
try:
    check("no canceller: the in-use input", devices.input_ref_in_use(None), airpods)
    check("a canceller bound to another input: the canceller's, named from the list",
          devices.input_ref_in_use(FakeAec("BuiltInMicrophoneDevice")), built_in)
    check("a canceller bound to the same input: the in-use ref",
          devices.input_ref_in_use(FakeAec("AA-BB-CC-DD:input")), airpods)
    got = devices.input_ref_in_use(FakeAec("Unlisted-UID"))
    check("an unlisted bound input: its id, the id standing in for a name",
          (got.id, got.name), ("Unlisted-UID", "Unlisted-UID"))
    check("a canceller that reports nothing: the in-use input",
          devices.input_ref_in_use(FakeAec("")), airpods)
    check("a dead canceller: the in-use input",
          devices.input_ref_in_use(FakeAec("BuiltInMicrophoneDevice", alive=False)),
          airpods)
    check("a canceller that raises: the in-use input, no raise",
          devices.input_ref_in_use(FakeAec(boom=True)), airpods)
    sess.aec = FakeAec("BuiltInMicrophoneDevice")
    check("the session's owner rows follow the canceller's input",
          sess._owner_mic()["mic"], owner.key_id("BuiltInMicrophoneDevice"))
    sess.aec = None
    check("...and the in-use input without one",
          sess._owner_mic()["mic"], owner.key_id("AA-BB-CC-DD:input"))
finally:
    fake.restore()

sys.exit(F.finish("owner mic key"))
