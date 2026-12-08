#!/usr/bin/env python3
"""The owner's voiceprints, one per microphone (per-mic plan T4).

  §1  Migration: a v1 file (today's single print) loads as the `unknown`
      print and still matches; launch writes nothing (bytes and mtime);
      v1 legacy stays legacy; v1 and v2 unreadable are set aside; a newer
      version is left in place.
  §2  Writes: the first write after a v1 load backs it up to owner.json.v1
      byte-for-byte, the second never overwrites that; install replaces only
      its key; a write that dies mid-way leaves the old file; incognito
      writes nothing.
  §3  delete / attribute_unknown / reset, and the aggregate status.

Run:  .venv/bin/python scripts/test_owner_prints.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes as F  # noqa: E402

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402

check = F.check
me, other = F.unit(1), F.unit(2)


def sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def v1_file(path: str, guided: bool = True) -> None:
    row = {"embedding": me.tolist(), "n": 5, "recorded_at": 1790000000.0,
           "loo_median": 0.91}
    if guided:
        row["guided"] = True
    with open(path, "w") as fh:
        json.dump(row, fh)


# ---------------------------------------------------------------------------
print("\n\033[1m1. migration: v1 reads as `unknown`, and launch writes nothing\033[0m")
tmp = F.scratch_dir()
path = os.path.join(tmp, "owner.json")
v1_file(path)
before_sha, before_mtime = sha(path), os.stat(path).st_mtime_ns
p = owner.OwnerPrints(path)
check("v1 guided: recorded, one print, under `unknown`",
      (p.status, list(p.entries())), (owner.PRINT_RECORDED, [owner.UNKNOWN_KEY]))
check("...labelled 'unknown mic'", p.get(owner.UNKNOWN_KEY).label, "unknown mic")
check("...its samples, time and loo carried over",
      (p.samples, p.recorded_at, p.get("unknown").loo_median),
      (5, 1790000000.0, 0.91))
ok, score = p.verify(me)
check("an old-format file loads and still matches its owner", ok and score > 0.99)
check("...and refuses a stranger", p.verify(other)[0], False)
check("...version reads as 1", p.version, 1)
owner.OwnerPrints(path)
check("launch writes nothing: sha256 unchanged", sha(path), before_sha)
check("launch writes nothing: mtime unchanged", os.stat(path).st_mtime_ns, before_mtime)
check("launch writes nothing: no .v1 yet", os.path.exists(path + ".v1"), False)
check("no other file appeared", sorted(os.listdir(tmp)), ["owner.json"])

legacy_dir = F.scratch_dir()
legacy = os.path.join(legacy_dir, "owner.json")
v1_file(legacy, guided=False)
legacy_bytes = open(legacy, "rb").read()
pl = owner.OwnerPrints(legacy)
check("v1 without `guided`: legacy, not confident",
      (pl.status, pl.confident), (owner.PRINT_LEGACY, False))
check("...never verifies", pl.verify(me), (False, 0.0))
check("...left exactly as it was", open(legacy, "rb").read(), legacy_bytes)

for name, text in (("v1 unreadable", "{not json"),
                   ("v1 zero-norm", '{"embedding": [0, 0, 0], "n": 5, "guided": true}'),
                   ("v2 broken prints", '{"version": 2, "prints": []}'),
                   ("v2 bad row", '{"version": 2, "prints": {"x": {"n": 5}}}')):
    d = F.scratch_dir()
    fp = os.path.join(d, "owner.json")
    with open(fp, "w") as fh:
        fh.write(text)
    pu = owner.OwnerPrints(fp)
    aside = [n for n in os.listdir(d) if n.startswith("owner.json.bad-")]
    check(f"{name}: unreadable and set aside",
          (pu.status, os.path.exists(fp), len(aside)),
          (owner.PRINT_UNREADABLE, False, 1))

d = F.scratch_dir()
fp = os.path.join(d, "owner.json")
with open(fp, "w") as fh:
    fh.write('{"version": 3, "prints": {}}')
pn = owner.OwnerPrints(fp)
check("a newer version: unreadable but left in place",
      (pn.status, os.path.exists(fp)), (owner.PRINT_UNREADABLE, True))
try:
    pn.install(me, n=5, loo_median=0.9, key="mic-a", label="A")
    wrote = True
except OSError:
    wrote = False
check("...and never overwritten by a recording", (wrote, open(fp).read()),
      (False, '{"version": 3, "prints": {}}'))

check("no file: none", owner.OwnerPrints(os.path.join(F.scratch_dir(), "x.json")).status,
      owner.PRINT_NONE)
empty = os.path.join(F.scratch_dir(), "owner.json")
with open(empty, "w") as fh:
    fh.write('{"version": 2, "prints": {}}')
check("v2 with no prints: none", owner.OwnerPrints(empty).status, owner.PRINT_NONE)

# ---------------------------------------------------------------------------
print("\n\033[1m2. writes: backed up once, staged, replace one key only\033[0m")
p = owner.OwnerPrints(path)
p.install(other, n=5, loo_median=0.93, key="mic-air", label="AirPods Pro")
check("first write: owner.json.v1 is byte-equal to the old file",
      sha(path + ".v1"), before_sha)
data = json.load(open(path))
check("the file is now version 2 with both prints",
      (data.get("version"), sorted(data["prints"])), (2, ["mic-air", "unknown"]))
check("the unknown print went across unchanged",
      float(owner.OwnerPrints(path).get("unknown").score(me)) > 0.999)
check("in memory too", sorted(p.entries()), ["mic-air", "unknown"])
backup_mtime = os.stat(path + ".v1").st_mtime_ns
unknown_json = json.dumps(data["prints"]["unknown"], sort_keys=True)
p.install(F.unit(3), n=5, loo_median=0.9, key="mic-air", label="AirPods Pro")
check("second write never overwrites .v1",
      (sha(path + ".v1"), os.stat(path + ".v1").st_mtime_ns), (before_sha, backup_mtime))
data = json.load(open(path))
check("re-record replaces only that key",
      json.dumps(data["prints"]["unknown"], sort_keys=True), unknown_json)
check("...with the new embedding", p.get("mic-air").score(F.unit(3)) > 0.999)

# A write that dies before the rename: the old file is the file.
good_sha = sha(path)
real_replace = os.replace


def dying_replace(src, dst):
    if src.endswith(".new") and dst == path:
        raise OSError("killed mid-write")
    return real_replace(src, dst)


os.replace = dying_replace
try:
    p.install(F.unit(4), n=5, loo_median=0.9, key="mic-usb", label="USB")
    died = False
except OSError:
    died = True
finally:
    os.replace = real_replace
check("a write killed before the rename raises", died)
check("...the old file is untouched", sha(path), good_sha)
check("...memory is untouched", sorted(p.entries()), ["mic-air", "unknown"])
check("...no staged file left behind", os.path.exists(path + ".new"), False)

saved = CFG.INCOGNITO
CFG.INCOGNITO = True
try:
    for what, call in (("install", lambda: p.install(me, n=5, loo_median=0.9, key="z")),
                       ("delete", lambda: p.delete("mic-air")),
                       ("attribute", lambda: p.attribute_unknown("z", "Z")),
                       ("reset", lambda: p.reset())):
        try:
            call()
            refused = False
        except OSError:
            refused = True
        check(f"incognito refuses {what}", refused)
    check("incognito wrote nothing", sha(path), good_sha)
    d = F.scratch_dir()
    fp = os.path.join(d, "owner.json")
    v1_file(fp)
    v1_sha = sha(fp)
    pi = owner.OwnerPrints(fp)
    try:
        pi.install(other, n=5, loo_median=0.9, key="k")
    except OSError:
        pass
    check("incognito: a v1 file is read in memory, no backup, no write",
          (pi.status, sha(fp), os.listdir(d)),
          (owner.PRINT_RECORDED, v1_sha, ["owner.json"]))
finally:
    CFG.INCOGNITO = saved

# ---------------------------------------------------------------------------
print("\n\033[1m3. delete, attribute, reset\033[0m")
d = F.scratch_dir()
fp = os.path.join(d, "owner.json")
v1_file(fp)
q = owner.OwnerPrints(fp)
q.install(other, n=5, loo_median=0.9, key="mic-air", label="AirPods Pro")
q.attribute_unknown("mic-built", "MacBook Pro Microphone")
check("attribute: the unknown print is re-keyed to that mic",
      sorted(q.entries()), ["mic-air", "mic-built"])
check("...with its label and the same embedding",
      (q.get("mic-built").label, q.get("mic-built").score(me) > 0.999),
      ("MacBook Pro Microphone", True))
check("...on disk too", sorted(json.load(open(fp))["prints"]), ["mic-air", "mic-built"])
try:
    q.attribute_unknown("mic-x", "X")
    raised = None
except KeyError:
    raised = "KeyError"
check("attribute with no unknown print refuses", raised, "KeyError")
try:
    q.delete("nope")
    raised = None
except KeyError:
    raised = "KeyError"
check("delete of an unknown key refuses", raised, "KeyError")
q.delete("mic-air")
check("delete one of two leaves the other",
      (sorted(q.entries()), sorted(json.load(open(fp))["prints"])),
      (["mic-built"], ["mic-built"]))
check("...and the embedding is gone from disk",
      str(round(float(other[0]), 6))[:8] in open(fp).read(), False)
q.delete("mic-built")
check("delete the last: status none, file gone, .v1 gone",
      (q.status, os.path.exists(fp), os.path.exists(fp + ".v1")),
      (owner.PRINT_NONE, False, False))

d = F.scratch_dir()
fp = os.path.join(d, "owner.json")
v1_file(fp)
r = owner.OwnerPrints(fp)
r.install(other, n=5, loo_median=0.9, key="mic-air", label="AirPods Pro")
r.delete(owner.UNKNOWN_KEY)
check("deleting the v1 print removes its .v1 copy too",
      (sorted(r.entries()), os.path.exists(fp + ".v1")), (["mic-air"], False))
r.install(me, n=5, loo_median=0.9, key="mic-b", label="B")
r.reset()
check("reset: every print and the file gone",
      (r.status, os.path.exists(fp), r.entries()), (owner.PRINT_NONE, False, {}))

d = F.scratch_dir()
fp = os.path.join(d, "owner.json")
v1_file(fp, guided=False)
s = owner.OwnerPrints(fp)
s.install(other, n=5, loo_median=0.9, key="mic-air", label="AirPods Pro")
check("aggregate status: recorded when any print is confident", s.status,
      owner.PRINT_RECORDED)
row = json.load(open(fp))["prints"]["unknown"]
check("a legacy print is written into v2 as guided:false, not dropped",
      (row["guided"], len(row["embedding"])), (False, 256))
check("...and is never a candidate", s.get("unknown").confident, False)

sys.exit(F.finish("owner prints"))
