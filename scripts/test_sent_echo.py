"""A message sent to a worker shows in THAT worker's stream, and only there.

The bug: `agent_send` / `taskctl send` delivered the text to the CLI but wrote
nothing to the worker's tail, so the panel (which renders the tail) showed
nothing and the message looked lost.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import permissions, tasklog, tasks, workers  # noqa: E402
from vori.config import CFG               # noqa: E402

_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    mark = "\033[32m  ok\033[0m" if ok else "\033[31mFAIL\033[0m"
    print(f"{mark}  {name}" + ("" if ok else f"\n        got {got!r} want {want!r}"))


class FakeBridge:
    def __init__(self, **kw):
        self.sent: list[str] = []
        self.session_id = "fake"
        self.alive = True

    def start(self): pass
    def send(self, text): self.sent.append(text)
    def wait_for_turn(self, timeout=0, turn=None): return None
    def interrupt(self): pass
    def stop(self, grace=5.0): self.alive = False


CFG.WORKER_WORKTREES = False
CFG.WORKER_PERMISSIONS = True
workers.bridge_for = lambda **kw: FakeBridge(**kw)
CFG.PERMISSIONS_LOG_PATH = os.path.join(tempfile.mkdtemp(), "permission-log.jsonl")
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")


def worker(label: str, role: str = ""):
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    rec = tasks.TaskRecord(label=label, prompt="brief", role=role)
    store.save(rec)
    seen: list[tuple[str, int]] = []
    w = workers.Worker(rec=rec, store=store, on_event=lambda *a, **k: None)
    w.on_tail_line = lambda line, seq, run: seen.append((line, seq))
    return w, seen


print("\n  a sent message is echoed into the worker's own tail\n")

a, a_stream = worker("alpha", role="specialist")
b, b_stream = worker("beta", role="reviewer")
ok, _ = a.send_message("use the staging db\nnot prod")
check("delivery succeeded", ok, True)
check("...and reached the CLI", a.bridge.sent, ["use the staging db\nnot prod"])
check("A's tail shows who it was sent to, then the text",
      a.tail.dump(), ["▌ you  sent to specialist", "▌ use the staging db", "▌ not prod"])
check("...and it was published on the stream (every surface, reload)",
      [l for l, _ in a_stream], a.tail.dump())
check("B's tail is untouched", b.tail.dump(), [])
check("B's stream is untouched", b_stream, [])

print("\n  a message that was not delivered is not echoed\n")

a2, _ = worker("gamma")
a2.rec.status = tasks.DONE if hasattr(tasks, "DONE") else sorted(tasks.CLOSED_STATES)[0]
ok, _ = a2.send_message("hello?")
check("a closed task refuses", ok, False)
check("...and shows nothing as sent", a2.tail.dump(), [])

w, _ = worker("delta")
w.gate.grants = permissions.Grants(path=os.path.join(tempfile.mkdtemp(), "grants.toml"))
w.gate.handle("req-1", "Bash", {"command": "git push origin main"})
ok, _ = w.send_message("yes but check the tests first")
check("a message refused at the permission gate", ok, False)
check("...is not echoed", w.tail.dump(), [])

failed = _results.count(False)
print(f"\n  {len(_results) - failed}/{len(_results)} passed")
sys.exit(1 if failed else 0)
