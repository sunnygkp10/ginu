#!/usr/bin/env python3
"""`--stream` on `taskctl spawn` (session-continuity step 6).

Two things live here. First, the CLI parser: `taskctl spawn <label> --stream
<name> <prompt...>` must reach the request as a `stream` field, in either
flag order, same grammar as `--model`/`--role`/`--title`. Second, the actual
resolution inside `WorkerPool.spawn()` against real `streams.py` fixture
files: an explicit `--stream` naming a real stream resolves to that
stream's slug and stamps `stream_source="explicit"`; no flag at all
resolves to whatever `Work.active_stream()` says right now and stamps
`stream_source="default"` — even when nothing is active, because absence
of the flag is a resolution, not a guess (0035); and an explicit `--stream`
naming nothing real refuses, by name, rather than silently falling back to
the default.

The second half writes stream fixture files straight to
`$VORI_HOME/vault/streams/*.md` and hands `Work` a stub writer — `streams.
all()` only ever reads plain files, and `Work.active_stream()` only ever
touches `local.json`, so neither needs a real git-backed vault. That sidesteps
`bootstrap.start()`, which shells out to `git` and refuses if it's missing or
unlicensed on this machine — a real machine hazard the CLI-parsing half above
does not share.

Run:  .venv/bin/python scripts/test_stream_flag.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Route logs/state to scratch before anything under vori/ is imported, same
# as test_task_queue.py and test_workers.py.
os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
os.environ["VORI_HOME"] = tempfile.mkdtemp()

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402
from vori import tasklog, tasks, workers                    # noqa: E402
from vori.config import CFG                                 # noqa: E402

CFG.INCOGNITO = True
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  the taskctl CLI parses --stream (real main(), socket stubbed)\n")

from vori import taskctl  # noqa: E402

captured: list[dict] = []
real_request = taskctl.request
# taskctl adds the caller's cwd to every spawn (placement); not what these assert
taskctl.request = lambda payload, **kw: (captured.append({k: x for k, x in payload.items() if k != "cwd"})
                                         or {"ok": True, "label": "stub"})
try:
    taskctl.main(["spawn", "orbit", "--stream", "billing-core", "--title",
                  "Orbit fix", "do the thing"])
    check("--stream reaches the request as a field",
          captured[-1],
          {"verb": "spawn", "stream": "billing-core", "title": "Orbit fix",
           "label": "orbit", "prompt": "do the thing"})

    captured.clear()
    taskctl.main(["spawn", "orbit2", "--title", "Orbit fix 2", "--stream",
                  "billing-core", "do the thing else"])
    check("--stream works after other flags too (either order)",
          captured[-1],
          {"verb": "spawn", "title": "Orbit fix 2", "stream": "billing-core",
           "label": "orbit2", "prompt": "do the thing else"})

    captured.clear()
    taskctl.main(["spawn", "no-stream", "--title", "Plain", "just do it"])
    check("no --stream means no stream field on the wire",
          "stream" in captured[-1], False)
finally:
    taskctl.request = real_request


print("\n  WorkerPool.spawn() resolves --stream against real stream files\n")

import tempfile as _tempfile  # noqa: E402

from vori import streams as streams_mod                     # noqa: E402
from vori import work as work_mod                            # noqa: E402
from vori.storage import paths as storage_paths               # noqa: E402
from vori.storage.schema import render_frontmatter             # noqa: E402


class _FakeWriter:
    """Writes straight to the vault directory — no git, no commit. Good
    enough for `streams.write()`, which only calls `write_sync(mutation,
    ...)` and never inspects the return beyond using it as a hash string."""

    def write_sync(self, mutation, **kw):
        for rel_path, content in mutation:
            full = storage_paths.vault() / rel_path
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content)
        return "fake-commit"


class _FakeVault:
    """`Work.projects()` walks `vault.path` directly — no git needed to
    list a plain directory, so a stand-in with the real path is enough."""

    def __init__(self, path):
        self.path = path


work = work_mod.Work(vault=_FakeVault(storage_paths.vault()),
                     writer=_FakeWriter(), index=None)
work_mod.set_current(work)  # so workers.py's `work_mod.current()` sees it

now = 1000.0
owned = streams_mod.Stream(name="Billing Core", slug="billing-core",
                           kind="loose", project="", state="owned",
                           owned_at=now, parked_at=0.0, body="")
parked = streams_mod.Stream(name="Old Thing", slug="old-thing", kind="loose",
                            project="", state="parked", owned_at=0.0,
                            parked_at=now, body="")
streams_mod.write(owned, work.writer, actor="test", reason="fixture")
streams_mod.write(parked, work.writer, actor="test", reason="fixture")
check("fixture streams round-trip through streams.all()",
      sorted(s.slug for s in streams_mod.all()), ["billing-core", "old-thing"])

work.set_active_stream("billing-core")

CFG.WORKER_WORKTREES = False
real_bridge = workers.bridge_for


class FakeBridge:
    def __init__(self, **kw):
        self.kw = kw
        self.session_id = "fake-session-1"
        self.alive = True

    def start(self):
        pass

    def send(self, text):
        pass

    def wait_for_turn(self, timeout=0, turn=None):
        return None

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


workers.bridge_for = lambda **kw: FakeBridge(**kw)
workers.SOCKET_PATH = os.path.join(_tempfile.mkdtemp(), "test.sock")

try:
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=_tempfile.mkdtemp()))
    lane_repo.bind(pool)

    ok, label = pool.spawn("explicit-stream", "do it", title="t",
                           stream="Billing Core")
    rec = pool.store.load(label)
    check("explicit --stream resolves ok", ok, True)
    check("explicit --stream resolves by name to the slug",
          rec.stream, "billing-core")
    check("explicit --stream stamps stream_source=explicit",
          rec.stream_source, "explicit")

    ok, label = pool.spawn("default-stream", "do it", title="t")
    rec = pool.store.load(label)
    check("no --stream still spawns ok", ok, True)
    check("no --stream tags the active stream", rec.stream, "billing-core")
    check("no --stream stamps stream_source=default",
          rec.stream_source, "default")

    work.set_active_stream("")
    ok, label = pool.spawn("no-active-stream", "do it", title="t")
    rec = pool.store.load(label)
    check("no --stream and nothing active still spawns ok", ok, True)
    check("no active stream resolves to empty, not a guess", rec.stream, "")
    check("still stamped default even when empty",
          rec.stream_source, "default")

    ok, detail = pool.spawn("bad-stream", "do it", title="t",
                            stream="does-not-exist")
    check("an unresolvable --stream refuses rather than defaulting", ok, False)
    check("the refusal names the streams that DO exist",
          "Billing Core" in detail and "Old Thing" in detail, True)
    check("the refusal does not silently spawn anything",
          pool.store.load("bad-stream"), None)

    ok, label = pool.spawn("parked-stream", "do it", title="t",
                           stream="old-thing")
    rec = pool.store.load(label)
    check("a parked stream still resolves by slug — parked is not gone",
          (ok, rec.stream), (True, "old-thing"))
finally:
    workers.bridge_for = real_bridge

n_fail = _results.count(False)
print(f"\n  {'all passed' if not n_fail else f'{n_fail} failed'}\n")
sys.exit(1 if n_fail else 0)
