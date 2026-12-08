#!/usr/bin/env python3
"""The dreamer's one-shot failures: a memory pass call must complete or fail
visibly, a note that could not be classified must genuinely be retried, a
failure must be logged as what it is, and a stuck extract window must drain.

Guards:
  - `oneshot.call` reports a timeout as a timeout, not as empty output,
    and the `[oneshot]` failure line names its caller
  - the classifier's budget is no longer the 25s that cut normal latency
  - `extractor()`: a timed-out call is reported `timed-out`, never
    `parse-failed`
  - `extractor()`: an excerpt whose call fails is split and retried in
    halves, so one oversized excerpt cannot hold the window forever
  - `classify()`: a fallback verdict is never cached — the same candidate
    against the same neighbours asks the model again
  - hygiene's reprocess really reclassifies: a duplicate is superseded
    onto its target (target confirmed), a genuinely new note just loses
    the tag, a contradiction is queued for the user rather than applied,
    and a note whose classify fails AGAIN keeps the tag and the pass says
    so (degraded, with an error naming the count)

Stubs the model — no real call.

Run:  .venv/bin/python scripts/test_dreamer_unreconciled.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import oneshot, ui
from vori.memory import model as mem_model, notes
from vori.memory.classify import NeighbourDoc, classify
from vori.storage.schema import content_hash

oneshot.BARE_DIR = os.path.join(tempfile.mkdtemp(), "oneshot")

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 512))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 512] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


def oneshot_reports_timeouts() -> None:
    print("oneshot: a timeout is a timeout, and the log line names its caller")
    real_run, real_event = subprocess.run, ui.event
    events: list[str] = []

    def timing_out(*a, **k):
        raise subprocess.TimeoutExpired(cmd="claude", timeout=k.get("timeout"))
    subprocess.run = timing_out
    ui.event = lambda kind, msg, *a, **k: events.append(msg)
    try:
        call = getattr(oneshot, "call", None)
        check("oneshot.call exists", call is not None)
        if call is not None:
            r = call("hello", timeout=7.0, caller="dreamer-extract")
            check("text is ''", r.text == "", repr(r.text))
            check("failure says timed-out", r.failure == "timed-out", repr(r.failure))
        events.clear()
        got = oneshot.run("hello", timeout=7.0, caller="dreamer-classify")
        check("run still degrades to ''", got == "")
        check("failure line names the caller",
              any("dreamer-classify" in e and "timed out" in e for e in events),
              repr(events))
    except TypeError as e:
        check("caller= accepted", False, str(e))
    finally:
        subprocess.run, ui.event = real_run, real_event

    def ok_run(*a, **k):
        class P:
            returncode, stdout, stderr = 0, "fine", ""
        return P()
    subprocess.run = ok_run
    try:
        call = getattr(oneshot, "call", None)
        if call is not None:
            r = call("hello")
            check("success has no failure", r.text == "fine" and r.failure == "",
                  repr((r.text, r.failure)))
    finally:
        subprocess.run = real_run


def classifier_budget() -> None:
    print("\nclassifier(): a realistic time limit")
    seen = {}
    real = oneshot.run

    def spy(prompt, **k):
        seen.update(k)
        return ""
    oneshot.run = spy
    try:
        mem_model.classifier()("p")
    finally:
        oneshot.run = real
    check("timeout well above measured p99 (24.4s)",
          float(seen.get("timeout", 0)) >= 45, str(seen.get("timeout")))


def _with_call(stub):
    """Install `stub(prompt, **k) -> oneshot.Reply` as both seams the
    extractor might use, so the red run fails on assertions, not on a
    missing attribute."""
    real_call = getattr(oneshot, "call", None)
    real_run = oneshot.run
    Reply = getattr(oneshot, "Reply", None)

    def as_call(prompt, **k):
        text, failure = stub(prompt, **k)
        if Reply is None:
            return text
        return Reply(text=text, failure=failure)

    def as_run(prompt, **k):
        return stub(prompt, **k)[0]
    oneshot.call = as_call
    oneshot.run = as_run
    return lambda: (setattr(oneshot, "run", real_run),
                    setattr(oneshot, "call", real_call) if real_call
                    else delattr(oneshot, "call"))


def extractor_timeouts() -> None:
    print("\nextractor(): a timed-out call is reported as a timeout")
    restore = _with_call(lambda prompt, **k: ("", "timed-out"))
    try:
        res = mem_model.extractor(max_chars=500)({"sessions": ["x" * 100] * 3})
    finally:
        restore()
    check("incomplete", not res.complete)
    check("reason names the timeout", "timed-out" in res.reason, res.reason)
    check("not mislabelled parse-failed", "parse-failed" not in res.reason,
          res.reason)

    print("\nextractor(): an excerpt that times out is split until it drains")
    # The model times out on any prompt carrying more than 4 of the lines
    # below: one chunk always too slow, the rest fine.
    lines = [f"line-{i:03d} " + "y" * 90 for i in range(24)]
    calls: list[int] = []

    def slow_on_big(prompt, **k):
        n = prompt.count("line-")
        calls.append(n)
        if n > 4:
            return "", "timed-out"
        return json.dumps([{"scope": "conventions", "title": f"c{len(calls)}",
                            "body": "b"}]), ""
    restore = _with_call(slow_on_big)
    try:
        res = mem_model.extractor(max_chars=1200, max_calls=64)(
            {"sessions": lines})
    finally:
        restore()
    check("the window drains: complete", res.complete,
          f"reason={res.reason!r} calls={calls}")
    check("every line marked read", res.lines_done.get("sessions") == 24,
          str(res.lines_done))
    check("bounded by the call budget", len(calls) <= 64, str(len(calls)))


def classify_does_not_cache_fallbacks() -> None:
    print("\nclassify(): a fallback is not cached")
    cand = notes.new_note(scope="conventions", kind="convention",
                          title="Tests before push", body="Always.",
                          actor="dreamer", ref="p")
    ns = [NeighbourDoc(id="mem_A", title="Run tests before pushing",
                       kind="convention", status="active",
                       last_confirmed="2026-09-01T00:00:00Z", confirmations=2,
                       body="Tests run before every push.",
                       content_hash=content_hash("x"))]
    r1 = classify(cand, ns, model=lambda p: "")
    check("first: fell back", r1.fell_back and r1.verdict.verdict == "new")
    asked = []

    def healthy(p):
        asked.append(1)
        return json.dumps({"verdict": "duplicate", "target": "mem_A"})
    r2 = classify(cand, ns, model=healthy)
    check("second asks the model again", asked == [1] and not r2.cache_hit,
          f"asked={asked} cache_hit={r2.cache_hit}")
    check("and gets the real verdict", r2.verdict.verdict == "duplicate",
          r2.verdict.verdict)
    r3 = classify(cand, ns, model=healthy)
    check("a real verdict is still cached", r3.cache_hit and asked == [1])


def reprocess_reclassifies() -> None:
    print("\nhygiene: reprocess actually reclassifies")
    from vori.memory.dreamer import Dreamer
    from vori.memory.embeddings import EmbeddingStore
    from vori.storage import bootstrap
    from vori.storage.index import Index
    from vori.storage.schema import parse_frontmatter
    from vori.storage.writer import VaultWriter

    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    w = VaultWriter(v, index=idx)
    store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())

    def put(title, body, tags=None, actor="user"):
        n = notes.new_note(scope="decisions", kind="decision", title=title,
                           body=body, actor=actor, ref="s1", tags=tags)
        w.write_sync([(n.path, n.render())], actor=actor, reason="memory-new")
        return n

    target = put("Worktree per agent", "Each agent gets its own git worktree.")
    dup = put("Agents each get a worktree", "Every agent runs in its own git worktree.",
              tags=["unreconciled"], actor="dreamer")
    fresh = put("Kokoro stays the voice", "The TTS swap was rejected.",
                tags=["unreconciled"], actor="dreamer")
    stuck = put("Relay cap stays at 64 kbps", "coturn is capped at 64 kbps.",
                tags=["unreconciled"], actor="dreamer")
    belief = put("Echo cancelling runs in the browser", "AEC moved to browser WebRTC.")
    contra = put("Echo cancelling stays on the Mac canceller",
                 "The Mac canceller stays; AEC is not in the browser.",
                 tags=["unreconciled"], actor="dreamer")
    store.ensure_current()

    def model(prompt):
        cand = prompt.split("Candidate", 1)[1].split("Neighbours:", 1)[0]
        if "Agents each get a worktree" in cand:
            if f"id: {dup.meta.id}" in prompt:
                return json.dumps({"verdict": "duplicate", "target": dup.meta.id})
            return json.dumps({"verdict": "duplicate", "target": target.meta.id})
        if "Relay cap" in cand:
            return ""                         # times out again
        if "stays on the Mac canceller" in cand:
            return json.dumps({"verdict": "contradiction", "target": belief.meta.id})
        return json.dumps({"verdict": "new"})

    queued = []
    d = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                attention=lambda item: queued.append(item) or f"att_{len(queued)}")
    d.run()
    rec = d.recent(1)[0]

    dm, _ = parse_frontmatter(v.read(dup.path))
    tm, _ = parse_frontmatter(v.read(target.path))
    fm, _ = parse_frontmatter(v.read(fresh.path))
    sm, _ = parse_frontmatter(v.read(stuck.path))
    check("duplicate superseded onto its target",
          dm.get("status") == "superseded" and dm.get("superseded_by") == target.meta.id,
          f"status={dm.get('status')} by={dm.get('superseded_by')}")
    check("target confirmed", int(tm.get("confirmations", 1)) == 2,
          str(tm.get("confirmations")))
    check("the note is never deleted", v.exists(dup.path))
    check("genuinely new: tag removed, still active",
          "unreconciled" not in (fm.get("tags") or []) and fm.get("status") == "active",
          str(fm.get("tags")))
    check("failed again: keeps the tag for next pass",
          "unreconciled" in (sm.get("tags") or []), str(sm.get("tags")))
    cm, _ = parse_frontmatter(v.read(contra.path))
    bm, _ = parse_frontmatter(v.read(belief.path))
    check("contradiction: nothing superseded without a yes",
          cm.get("status") == "active" and bm.get("status") == "active",
          f"{cm.get('status')} / {bm.get('status')}")
    check("contradiction: queued for the user",
          any("contradicts" in q.get("summary", "") for q in queued), str(queued))
    check("contradiction: tag removed, so it is asked once",
          "unreconciled" not in (cm.get("tags") or []), str(cm.get("tags")))
    check("the pass is not 'ok'", rec["status"] == "degraded", rec["status"])
    check("its error names what was left",
          "1 note" in rec.get("error", "") and "unreconciled" in rec.get("error", ""),
          rec.get("error", ""))
    check("counts say reconciled vs left",
          rec["counts"].get("reconciled") == 3 and rec["counts"].get("unreconciled") == 1,
          str(rec["counts"]))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        oneshot_reports_timeouts()
        classifier_budget()
        extractor_timeouts()
        classify_does_not_cache_fallbacks()
        reprocess_reclassifies()
    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all ok'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
