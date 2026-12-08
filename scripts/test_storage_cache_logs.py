#!/usr/bin/env python3
"""storage/8 — cache manifests and the logs area.

Guards:
  - cache: manifest round-trip; stale on missing/other-head/other-producer/
    other named input; invalidate removes the area and stale() goes true
    (the delete-cache-and-rebuild rule, §5)
  - logs: JSONL append + raw append; tail reads from the end and survives
    a big file; index.json catalogues files without walking on read;
    bad paths refused
  - janitor: age rule (sessions) and count rule (agents) honoured,
    dreamer passes never touched

Run:  .venv/bin/python scripts/test_storage_cache_logs.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.storage import cache, logs, paths

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def test_cache() -> None:
    print("cache")
    cache.write_manifest("embeddings/mini", built_from_head="abc",
                         producer_version="1", model="MiniLM")
    m = cache.manifest("embeddings/mini")
    check("manifest round-trip", m is not None and m["built_from_head"] == "abc" and m["model"] == "MiniLM")
    check("fresh", not cache.stale("embeddings/mini", head="abc", producer_version="1", model="MiniLM"))
    check("stale on head", cache.stale("embeddings/mini", head="def", producer_version="1", model="MiniLM"))
    check("stale on producer", cache.stale("embeddings/mini", head="abc", producer_version="2", model="MiniLM"))
    check("stale on input", cache.stale("embeddings/mini", head="abc", producer_version="1", model="Gemma"))
    cache.invalidate("embeddings/mini")
    check("invalidate", cache.manifest("embeddings/mini") is None)
    check("stale after invalidate", cache.stale("embeddings/mini", head="abc", producer_version="1"))


def test_logs() -> None:
    print("logs")
    logs.append("dreamer/passes.jsonl", {"id": "pass_1", "verdict": "routine"})
    logs.append("dreamer/passes.jsonl", {"id": "pass_2", "verdict": "wants-a-look"})
    logs.append("agents/run-1.log", "raw output line")
    rows = logs.tail("dreamer/passes.jsonl", 10)
    check("jsonl append+tail", len(rows) == 2 and json.loads(rows[-1])["id"] == "pass_2", str(rows))
    check("raw append", logs.tail("agents/run-1.log", 1) == ["raw output line"])

    # tail from the end of a big file
    for i in range(5000):
        logs.append("sessions/big.jsonl", {"n": i})
    t = logs.tail("sessions/big.jsonl", 3)
    check("tail of big file", [json.loads(x)["n"] for x in t] == [4997, 4998, 4999], str(t))

    logs._touch_index()
    idx = logs.index()
    check("index catalogues", "dreamer/passes.jsonl" in idx["files"]
          and idx["files"]["agents/run-1.log"]["bytes"] > 0)

    for bad in ["../escape.jsonl", "/abs.log"]:
        try:
            logs.append(bad, "x")
            check(f"bad path refused: {bad}", False)
        except ValueError:
            check(f"bad path refused: {bad}", True)


def test_janitor() -> None:
    print("janitor")
    root = paths.logs()
    old = time.time() - 120 * 86400
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    ancient = root / "sessions" / "ancient.jsonl"
    ancient.write_text("{}\n")
    os.utime(ancient, (old, old))
    for i in range(25):
        f = root / "agents" / f"run-{i:02d}.log"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x\n")
        os.utime(f, (old + i, old + i))
    (root / "dreamer").mkdir(parents=True, exist_ok=True)
    keep = root / "dreamer" / "passes.jsonl"
    if not keep.exists():
        keep.write_text("{}\n")
    os.utime(keep, (old, old))

    removed = logs.janitor()
    check("aged session removed", "sessions/ancient.jsonl" in removed)
    check("recent session kept", (root / "sessions" / "big.jsonl").exists())
    agent_files = sorted((root / "agents").glob("*.log"))
    check("agents kept last 20", len(agent_files) == 20, str(len(agent_files)))
    check("oldest agents gone", not (root / "agents" / "run-00.log").exists()
          and (root / "agents" / "run-24.log").exists())
    check("dreamer never touched", keep.exists())


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        try:
            test_cache()
            test_logs()
            test_janitor()
        finally:
            os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
