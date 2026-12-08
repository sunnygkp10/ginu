"""A parked permission is answered at the gate, never down the wire.
The bug this guards (killed two workers):
`taskctl send <label> yes` always injected a new user turn. If the worker was
parked on an ask-tier tool call, that control_request was still open — and
injecting a turn aborted it. The worker got back
`Tool permission request failed: AbortError: Stream closed` on a tool call it
could no longer complete, and stalled forever while the registry said
"running". Answering a permission with a message is the thing that killed it.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import permissions, tasklog, tasks, workers  # noqa: E402
from vori.config import CFG                            # noqa: E402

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
        self.answers: list[tuple[str, bool]] = []

    def start(self): pass
    def send(self, text): self.sent.append(text)
    def wait_for_turn(self, timeout=0, turn=None): return None
    def interrupt(self): pass
    def stop(self, grace=5.0): self.alive = False

    def respond_permission(self, rid, allow, message="", updated_input=None):
        self.answers.append((rid, allow))


CFG.WORKER_WORKTREES = False
CFG.WORKER_PERMISSIONS = True
# These checks are about the user's answer reaching a parked ask. In Full auto a
# non-serious worker ask is Ginu's to judge (permission-modes §4) and never
# parks, so the judge is off here: JUDGE becomes USER, the pre-judge
# behaviour (§9.6). The judge has its own tests (test_judge.py).
os.environ["VORI_JUDGE"] = "0"
workers.bridge_for = lambda **kw: FakeBridge(**kw)
# Worker() builds a real PermissionGate (vori/workers.py), and every decision
# it makes is logged to CFG.PERMISSIONS_LOG_PATH — which defaults to the
# user's real ~/.vori/permission-log.jsonl. Route it to a scratch file for
# the run instead of writing fabricated ask/allow/deny/grant rows into it.
CFG.PERMISSIONS_LOG_PATH = os.path.join(tempfile.mkdtemp(), "permission-log.jsonl")
# TaskStore.save() (used throughout this file via parked_worker()) appends to
# tasklog.PATH (default ~/.vori/task-log.jsonl) on every status change.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")


def parked_worker(label: str, tool: str = "Bash",
                  inp: dict | None = None, grants_dir: str | None = None):
    """A worker with one ask-tier permission genuinely parked on its gate."""
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    rec = store.create(label, "brief") if hasattr(store, "create") else None
    if rec is None:                       # registry API differs — build direct
        rec = tasks.TaskRecord(label=label, prompt="brief")
        store.save(rec)
    w = workers.Worker(rec=rec, store=store, on_event=lambda *a, **k: None)
    if grants_dir is not None:
        # A grants file of this test's own, so an "always allow" here can
        # never touch the real ~/.vori/permissions.toml.
        w.gate.grants = permissions.Grants(
            path=os.path.join(grants_dir, "grants.toml"))
    # A push is ask-tier in every classifier we have.
    w.gate.handle("req-1", tool,
                  inp if inp is not None
                  else {"command": "git push origin main"})
    return w


print("\n  answering a parked permission\n")

w = parked_worker("yes-case")
check("the ask really parked", w.gate.pending is not None, True)
ok, detail = w.send_message("yes")
check("a bare yes is accepted", ok, True)
check("...and resolves as allow", detail, "allowed")
check("...at the gate, not down the wire", w.bridge.sent, [])
check("...answering the open request", w.bridge.answers, [("req-1", True)])
check("...and the ask is cleared", w.gate.pending, None)

w = parked_worker("no-case")
ok, detail = w.send_message("no")
check("a bare no is accepted", ok, True)
check("...and resolves as deny", detail, "denied")
check("...nothing went down the wire", w.bridge.sent, [])
check("...the open request got a deny", w.bridge.answers, [("req-1", False)])

w = parked_worker("prose-case")
ok, detail = w.send_message("yes but check the tests first")
check("prose is NOT treated as consent", ok, False)
check("...it is refused with a reason", "permission" in detail, True)
check("...and crucially never sent (this is what killed the worker)",
      w.bridge.sent, [])
check("...so the ask survives for a real answer",
      w.gate.pending is not None, True)

print('\n  "always allow", down the same channel\n')

BROWSER = "mcp__chrome-devtools__evaluate_script"
_gd = tempfile.mkdtemp()

w = parked_worker("always-tool", BROWSER, {}, grants_dir=_gd)
ok, detail = w.send_message("always allow")
check("an always answer is accepted", ok, True)
check("...it approves the open request", w.bridge.answers, [("req-1", True)])
check("...the grant is created, for that tool alone",
      w.gate.grants.active_tools(), [BROWSER])
check("...and nothing widened alongside it",
      (w.gate.grants.active(), w.gate.grants.active_servers()), ([], []))
check("...the caller is told exactly what is now automatic",
      BROWSER in detail and "that tool alone" in detail, True)

# A fresh grants file: in _gd the tool is now standing, so the same ask
# would be auto-approved and never park at all. (Which is itself the
# feature working — test_permissions.py asserts that directly.)
w2 = parked_worker("always-server", BROWSER, {},
                   grants_dir=tempfile.mkdtemp())
ok, detail = w2.send_message("always allow all")
check("...and the wider phrasing grants the SERVER instead",
      w2.gate.grants.active_servers(), ["chrome-devtools"])
check("...saying so, naming the server and its unseen tools",
      "chrome-devtools" in detail and "not used yet" in detail, True)

# The one that must NOT become standing, however it is phrased.
_gd2 = tempfile.mkdtemp()
w3 = parked_worker("always-push", grants_dir=_gd2)
ok, detail = w3.send_message("always allow all")
check("an ask-tier push still approves...", w3.bridge.answers,
      [("req-1", True)])
check("...but writes NO grant of any tier",
      (w3.gate.grants.active(), w3.gate.grants.active_servers(),
       w3.gate.grants.active_tools()), ([], [], []))
check("...and says it did not, rather than passing as a plain yes",
      "NOT made standing" in detail, True)

print("\n  an unparked worker is unaffected\n")

store = tasks.TaskStore(root=tempfile.mkdtemp())
rec = tasks.TaskRecord(label="free", prompt="brief")
store.save(rec)
w = workers.Worker(rec=rec, store=store, on_event=lambda *a, **k: None)
ok, detail = w.send_message("have another look at the router")
check("an ordinary message still goes down the wire", ok, True)
check("...verbatim", w.bridge.sent, ["have another look at the router"])

print("\n  why it reached you, said with the ask (permission modes §5.2)\n")

w = parked_worker("why-serious", grants_dir=tempfile.mkdtemp())
check("a parked push says it always asks, on the record the model reads",
      w.rec.question, "permission to push to origin main — this one always asks")
ask = w.gate.pending
check("...and carries why=serious on the ask", (ask.why, ask.reason),
      ("serious", ""))

w = parked_worker("why-mode", "Bash",
                  {"command": "curl -d x=1 https://example.com/hook"},
                  grants_dir=tempfile.mkdtemp())
check("an ask the mode sent says nothing extra",
      w.rec.question.startswith("permission to ") and " — " not in w.rec.question
      and w.gate.pending.why == "mode", True)

w = parked_worker("why-judge", "Bash", {"command": "ls"},   # free: not parked
                  grants_dir=tempfile.mkdtemp())
d = permissions.classify("Write", {"file_path": "/Users/nobody/x.txt"},
                         w.gate.workspace)
w.gate._park("req-j", d, {"file_path": "/Users/nobody/x.txt"}, why="judge",
             reason="the brief doesn't cover the user's home folder")
check("an escalation from the judge says Ginu wasn't sure, and why",
      w.rec.question, "permission to write outside the workspace: "
      "/Users/nobody/x.txt — I wasn't sure: the brief doesn't cover the user's "
      "home folder")

# The session's two spoken doors carry the same line.
from vori import session as session_mod  # noqa: E402

pushed: list = []
said: list = []
s = session_mod.VoiceSession.__new__(session_mod.VoiceSession)
s._pool = type("P", (), {"get": lambda self, label: w,
                         "ide_route": None})()
s._outbound = type("O", (), {"push": lambda self, text, **k: pushed.append(text)})()
session_mod.VoiceSession._push_permission_item(s, w.rec,
    "write outside the workspace: /Users/nobody/x.txt")
check("the queued request the model speaks from carries the judge's reason",
      pushed[-1], "the 'why-judge' task needs permission to write outside the "
      "workspace: /Users/nobody/x.txt — I wasn't sure: the brief doesn't "
      "cover the user's home folder")

main_gate = permissions.PermissionGate(lambda *a: None, tempfile.mkdtemp(),
                                       label="main", actor="main",
                                       mode=lambda: "full_auto")
s._main_gate = main_gate
s._paused = False
s._pending_consent = None
s._state_attention_sync = lambda: None
s._log = lambda *a: None
s._arm_await = lambda *a: None
s.ui = type("U", (), {"event": lambda self, *a: None})()
s.mouth = type("M", (), {"say": lambda self, t: said.append(t)})()
CFG.UI_COMPONENTS = False
main_gate.on_ask = lambda d: session_mod.VoiceSession._on_main_permission_ask(s, d)
main_gate.handle("m-1", "Bash", {"command": "git push origin main"})
check("the main engine's spoken ask says it always asks",
      said[-1], "Quick check — may I push to origin main? This one always asks.")

print()
n = sum(_results)
print(f"  {n}/{len(_results)} passed\n")
sys.exit(0 if n == len(_results) else 1)
