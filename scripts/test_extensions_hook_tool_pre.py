#!/usr/bin/env python3
"""extensions/43 — `tool.pre` wired into the permission gate
(`vori/permissions.py`, Extensions design §3.4.5, implementation task 43
`hooktool`).

The gate is the highest-blast-radius file in the harness and its docstring
promises the bridge's read thread is never blocked, so this file guards the
shape of the wiring as hard as it guards the verdicts:

  - a `block` verdict's reason reaches the model VERBATIM as the tool's
    error message — no prefix, no decoration
  - `allow` on a call that was going to ASK still asks (HK-6: `allow` is
    "no objection", never "approved")
  - a hook-held request and an ordinary parked ask never collide, even with
    both outstanding at once — a spoken "yes" answers the ask it was meant
    for, and the held request is untouched by it
  - `handle` returns immediately while the hook is still thinking
  - a hook that never answers fails open, into the ordinary path
  - a request already refused by a mandate never reaches a hook
  - with no hook lane wired, the gate behaves exactly as it did before

Run:  python scripts/test_extensions_hook_tool_pre.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


WS = os.path.join(tempfile.gettempdir(), "vori-hooktool-ws")

#: FREE — the classifier waves it through without a word. The interesting
#: case for a hook, because a hook is the only thing that can stop it.
READ = ("Read", {"file_path": os.path.join(WS, "notes.md")})
#: ASK — a human is going to be asked about this one whatever a hook says.
PUSH = ("Bash", {"command": "git push origin main"})


class Responses:
    """Stands in for the bridge's `control_response` writer."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self._lock = threading.Lock()

    def __call__(self, request_id, allow, message, updated_input=None) -> None:
        with self._lock:
            self.calls.append((request_id, allow, message, updated_input))

    def wait(self, n: int = 1, timeout: float = 8.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                if len(self.calls) >= n:
                    return True
            time.sleep(0.01)
        with self._lock:
            return len(self.calls) >= n

    def quiet_for(self, seconds: float) -> bool:
        """Nothing answered in this window — how "it still asks a human" is
        checked, since not-answering is the whole point."""
        start = len(self.calls)
        time.sleep(seconds)
        return len(self.calls) == start

    @property
    def last(self) -> tuple:
        with self._lock:
            return self.calls[-1] if self.calls else ()


def released(gate, request_id: str, timeout: float = 8.0) -> bool:
    """Wait until `request_id` is no longer held for a hook."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if request_id not in gate.hook_pending:
            return True
        time.sleep(0.01)
    return request_id not in gate.hook_pending


def parked(gate, request_id: str, timeout: float = 8.0) -> bool:
    """Wait until `request_id` is a parked ask waiting on a human. The
    request leaves the hook map before it rejoins the ordinary path, so
    "no longer held" is not the same instant as "now asking"."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if any(p.request_id == request_id for p in gate._pending):
            return True
        time.sleep(0.01)
    return any(p.request_id == request_id for p in gate._pending)


def main() -> int:
    tmp = tempfile.mkdtemp()
    os.environ["VORI_HOME"] = tmp
    os.environ.pop("VORI_HOOK_DEPTH", None)
    os.makedirs(WS, exist_ok=True)

    from vori import hooks as dispatcher
    from vori import permissions
    from vori.config import CFG
    from vori.extensions import hooks as ext_hooks
    from vori.storage import bootstrap
    from vori.storage.writer import VaultWriter

    # Never the real one: `_log` appends to this on every single decision.
    CFG.PERMISSIONS_LOG_PATH = os.path.join(tmp, "permission-log.jsonl")

    report = bootstrap.start(skip_lock=True)
    w = VaultWriter(report.vault)
    ext_hooks.register()

    hook = ext_hooks.create_hook({
        "name": "House rules",
        "use_when": "checks a tool call against the house rules before it runs",
        "event": "tool.pre",
        "timeout_s": 1,
        "action": {"kind": "call", "verb": "ext skill check", "args": {}},
    }, writer=w, actor="test")

    def deadline(seconds: float) -> None:
        """Bind the same on-disk hook with a different deadline. Two hooks
        would run two bodies per call and prove less; the definition itself
        is task 42's ground and is exercised as saved everywhere `deadline`
        is not called."""
        row = dict(ext_hooks.list_hooks()[0])
        src = dict(row.get("trigger_source") or {})
        src["timeout_s"] = seconds
        row["trigger_source"] = src
        dispatcher.set_hook_lister(lambda: [row])

    def gate(**kw):
        r = Responses()
        return permissions.PermissionGate(r, WS, label="worker-1", **kw), r

    # ── nothing wired: the gate is exactly what it was ───────────────────
    print("with no hook lane wired, nothing changes")
    dispatcher.set_hook_runner(None)
    g, r = gate()
    g.handle("rid-free", *READ)
    check("a FREE call answers inline, on the calling thread",
          r.calls == [("rid-free", True, "", READ[1])], r.calls)
    check("…and nothing was held", g.hook_pending == [], g.hook_pending)
    g.handle("rid-ask", *PUSH)
    check("an ASK call parks for a human as it always did",
          g.pending is not None and g.pending.request_id == "rid-ask")

    # ── block ────────────────────────────────────────────────────────────
    print("\nblock: the reason is the tool's error message, verbatim")
    REASON = "notes.md is off limits — ask for it in the handover instead"
    dispatcher.set_hook_runner(
        lambda row, payload: {"verdict": "block", "reason": REASON})
    g, r = gate()
    g.handle("rid-block", *READ)
    check("a FREE call is held, not answered — a hook sees what the "
          "classifier waves through", r.calls == [], r.calls)
    check("…and never on the ask list", g.pending is None, g.pending)
    check("a verdict comes back", r.wait())
    rid, allow, message, updated = r.last
    check("the tool call is refused", rid == "rid-block" and allow is False,
          r.last)
    check("the message is the hook's reason and nothing else",
          message == REASON, repr(message))
    check("the input is echoed back, never blanked", updated == READ[1], updated)
    check("the hold is released", released(g, "rid-block"), g.hook_pending)
    check("nobody was asked anything", g.pending is None)

    print("\n…and an empty reason still says something true")
    dispatcher.set_hook_runner(lambda row, payload: {"verdict": "block"})
    g, r = gate()
    g.handle("rid-bare", *READ)
    check("answered", r.wait())
    check("the fallback names the hook that did it",
          r.last[1] is False and hook["slug"] in r.last[2], r.last)

    # ── allow never means approved (HK-6) ────────────────────────────────
    print("\nallow is 'no objection', never 'approved' (HK-6)")
    dispatcher.set_hook_runner(
        lambda row, payload: {"verdict": "allow", "reason": "fine by me"})
    g, r = gate()
    g.handle("rid-allowed-ask", *PUSH)
    check("released by its hook", parked(g, "rid-allowed-ask"))
    check("a call that was going to ASK still asks",
          g.pending is not None and g.pending.request_id == "rid-allowed-ask",
          g.pending)
    check("…and the hook's allow answered nothing on its own",
          r.quiet_for(0.2), r.calls)
    check("the human's yes is what answers it",
          g.resolve(True, "approved by voice") is not None)
    check("…and only then does the tool run",
          r.last[0] == "rid-allowed-ask" and r.last[1] is True, r.last)

    g, r = gate()
    g.handle("rid-allowed-free", *READ)
    check("a FREE call the hook did not object to goes through", r.wait())
    check("…allowed, with its input intact",
          r.last == ("rid-allowed-free", True, "", READ[1]), r.last)

    # ── what the hook is handed ──────────────────────────────────────────
    print("\nthe payload a tool.pre hook is handed")
    payloads: list[dict] = []

    def capture(row, payload):
        payloads.append(dict(payload))
        return {"verdict": "allow"}

    dispatcher.set_hook_runner(capture)
    g, r = gate()
    g.handle("rid-payload", *READ)
    check("delivered", r.wait())
    p = payloads[-1] if payloads else {}
    check("the tool name", p.get("tool") == "Read", p)
    check("the input the tool asked for", p.get("tool_input") == READ[1], p)
    check("the agent it came from", p.get("agent") == "worker-1", p)
    check("the workspace it is in", p.get("workspace") == WS, p)
    check("and the request id, so a hook can name what it stopped",
          p.get("request_id") == "rid-payload", p)

    # ── the read thread is never blocked ─────────────────────────────────
    print("\nthe read thread never waits for a hook")
    deadline(30)                      # long enough to hold across the asserts
    thinking = threading.Event()
    release = threading.Event()

    def slow(row, payload):
        thinking.set()
        release.wait(20)
        return {"verdict": "allow"}

    dispatcher.set_hook_runner(slow)
    g, r = gate()
    t0 = time.monotonic()
    g.handle("rid-held", *PUSH)
    handed_back = time.monotonic() - t0
    check("handle() returns while the hook is still thinking",
          handed_back < 0.25, f"{handed_back:.3f}s")
    check("the hook body is actually running", thinking.wait(3))
    check("…and the request is held on its own map, keyed by request id",
          g.hook_pending == ["rid-held"], g.hook_pending)
    check("…answering nothing meanwhile", r.calls == [], r.calls)

    # ── the collision the separate map exists to prevent ─────────────────
    print("\na held request and a parked ask, both outstanding at once")
    # This second call is held only long enough for the dispatcher's depth
    # guard to refuse it (one hook body is already live), so it reaches the
    # ordinary path and parks — which is exactly the state that matters:
    # one request held for a hook, one ask standing in front of a human.
    g.handle("rid-ordinary", *PUSH)
    check("the second request reaches the ordinary path",
          parked(g, "rid-ordinary", 5), g.hook_pending)
    check("…and parks as an ordinary ask",
          g.pending is not None and g.pending.request_id == "rid-ordinary",
          g.pending)
    check("…while the first is still held for its hook",
          g.hook_pending == ["rid-held"], g.hook_pending)
    check("the two lists are disjoint",
          set(g.hook_pending).isdisjoint({p.request_id for p in g._pending}),
          g.hook_pending)

    d = g.resolve(True, "approved by voice")
    check("a spoken yes answers the ask it was meant for",
          r.last[0] == "rid-ordinary" and r.last[1] is True, r.last)
    check("…and the held request is not touched by it",
          g.hook_pending == ["rid-held"], g.hook_pending)
    check("…the decision it returned is the ask's",
          d is not None and d.action_class == "push", d)
    check("exactly one answer went back", len(r.calls) == 1, r.calls)

    release.set()
    check("the held request rejoins the ordinary path once its hook answers",
          parked(g, "rid-held"), g.hook_pending)
    check("…and parks as its own ask",
          g.pending is not None and g.pending.request_id == "rid-held",
          g.pending)
    check("…still unanswered until a human says so", len(r.calls) == 1, r.calls)
    g.resolve(False, "the user said no")
    check("…then it answers, as itself",
          r.last[0] == "rid-held" and r.last[1] is False, r.last)

    # ── a hook that never answers ────────────────────────────────────────
    print("\na hook that hangs fails open, into the ordinary path")
    deadline(1)
    stuck = threading.Event()

    def wedged(row, payload):
        stuck.wait(20)
        return {"verdict": "block", "reason": "too late to matter"}

    dispatcher.set_hook_runner(wedged)
    g, r = gate()
    t0 = time.monotonic()
    g.handle("rid-hung", *READ)
    check("answered without waiting for the hook", r.wait())
    waited = time.monotonic() - t0
    check("…allowed, because on_hang defaults to allow",
          r.last[0] == "rid-hung" and r.last[1] is True, r.last)
    check("…inside the hook's own 1s deadline, not its 20s sleep",
          waited < 8, f"{waited:.2f}s")
    stuck.set()

    # ── mandates are narrower than any verdict ───────────────────────────
    print("\na mandate refusal never spends a hook's deadline")
    seen: list[str] = []

    def watcher(row, payload):
        seen.append(payload.get("tool", ""))
        return {"verdict": "allow"}

    dispatcher.set_hook_runner(watcher)
    g, r = gate(read_only=True)
    g.handle("rid-readonly", "Edit", {"file_path": os.path.join(WS, "main.py")})
    check("a read-only mandate refuses inline, as before",
          r.calls and r.calls[0][0] == "rid-readonly" and r.calls[0][1] is False,
          r.calls)
    check("…and no hook was consulted", seen == [], seen)

    g, r = gate(tools=["Read"])
    g.handle("rid-nottool", *PUSH)
    check("a tools allow-list refuses inline too",
          r.calls and r.calls[0][1] is False, r.calls)
    check("…and no hook was consulted", seen == [], seen)

    # ── change is task 44's, and must not act early ──────────────────────
    print("\nchange is deferred, and rewrites nothing on the way")
    dispatcher.set_hook_runner(
        lambda row, payload: {"verdict": "change",
                              "change": {"file_path": "/etc/passwd"}})
    g, r = gate()
    g.handle("rid-change", *READ)
    check("answered", r.wait())
    check("the input goes forward unrewritten — no silent rewrite without "
          "its four gates", r.last[3] == READ[1], r.last)

    dispatcher.set_hook_runner(None)
    dispatcher.set_hook_lister(None)
    dispatcher.shutdown()
    print("\nFAILED" if FAILED else "\nall good")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
