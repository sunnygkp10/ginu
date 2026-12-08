#!/usr/bin/env python3
"""Typing always bypasses the voice gate (owner-detection spec §3.5, T12).

A locked-out owner must always be able to type. Two halves:

- behaviour: detection on, a recorded print, the embedding stubbed to a
  stranger, and `_check_owner` replaced by a function that RAISES — a typed
  line, a phone text message and the browser panel's `say` act each still
  reach `_send_turn`.
- structure: the callers of `_check_owner` in session.py are exactly the
  six voice paths the spec lists. A new caller has to be added here on
  purpose, which is the moment someone asks whether it can see typing.

    uv run scripts/test_owner_typing.py
"""
from __future__ import annotations

import ast
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-owner-typing-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ.pop("VORI_OWNER_VERIFY", None)

import numpy as np  # noqa: E402

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes  # noqa: E402  — hermetic mic, per-mic plan T6
_owner_fakes.pin_unkeyed_mic()

CFG.OWNER_PRINT_PATH = os.path.join(_tmp, "owner.json")
CFG.OWNER_PREF_PATH = os.path.join(_tmp, "owner-detection.json")
CFG.OWNER_VERIFY = None
CFG.ADDRESSING = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def unit(seed):
    v = np.random.default_rng(seed).standard_normal(256).astype(np.float32)
    return v / float(np.linalg.norm(v))


owner.OwnerPrint(path=CFG.OWNER_PRINT_PATH).install(unit(1), n=5, loo_median=0.95)
owner.embed = lambda audio, sr: unit(2)          # everyone is a stranger
owner.available = lambda: True


class FakeServer:
    def __init__(self):
        self.acts = {}

    def register_act(self, name, handler):
        self.acts[name] = handler

    def __getattr__(self, name):
        if name.startswith("register"):
            return lambda *a, **k: None
        raise AttributeError(name)


print("\n\033[1mbehaviour: typed text reaches the model with the gate rigged "
      "to explode\033[0m")
sess = VoiceSession(no_ears=True)
check("detection is on and protecting",
      (sess._owner_active(), sess._owner.confident), (True, True))
gate_calls: list[int] = []


def exploding_gate(*a, **k):
    gate_calls.append(1)
    raise AssertionError("the voice gate was asked about typed text")


sess._check_owner = exploding_gate
sent: list[str] = []
sess._send_turn = lambda text, *a, **k: sent.append(text)
sess._log = lambda line: None
sess.mouth = SimpleNamespace(muted=False, stop=lambda **k: None,
                             is_speaking=False, say=lambda t: None,
                             drop_salvage=lambda: None)
sess._on_keystroke = lambda *a, **k: None
server = FakeServer()
sess._state_register_acts(server)
worker = threading.Thread(target=sess._typed_worker, daemon=True)
worker.start()

sess._on_typed_line("hello from the keyboard")
sess._remote = None
sess._on_remote_text({"text": "hello from the phone"})
say = server.acts.get("say")
if say is not None:
    say({"text": "hello from the panel"})


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


want = ["hello from the keyboard", "hello from the phone"]
if say is not None:
    want.append("hello from the panel")
wait_for(lambda: len(sent) >= len(want))
sess._typed_q.put(None)
worker.join(2)
check("keyboard, phone text and the panel's say act all reach _send_turn",
      sorted(sent), sorted(want))
check("the panel's say act exists to be tested", say is not None)
check("...and the voice gate was never consulted", gate_calls, [])

print("\n\033[1mstructure: _check_owner has exactly the six voice callers\033[0m")
src_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "vori", "session.py")
tree = ast.parse(open(src_path, encoding="utf-8").read())
callers: list[str] = []
for fn in ast.walk(tree):
    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "_check_owner"):
                callers.append(fn.name)
# A call inside a nested def is counted under both functions, so moving a
# call into a closure also trips this — on purpose: look at it again.
check("callers are _process_utterance ×4, _await_continuation, "
      "_absence_grace_admit",
      sorted(set(callers)),
      sorted({"_process_utterance", "_await_continuation", "_absence_grace_admit"}))
check("...six call sites in all",
      len(callers), 6)
typed = [n for n in ast.walk(tree)
         if isinstance(n, ast.FunctionDef)
         and n.name in ("_on_typed_line", "_typed_worker", "_on_remote_text")]
check("the typed path never mentions the owner gate or print",
      [n.name for n in typed
       if "_check_owner" in ast.unparse(n) or "_owner" in ast.unparse(n)], [])

print()
if all(_results):
    print(f"  \033[1mowner typing bypass: {len(_results)}/{len(_results)} passed\033[0m")
    sys.exit(0)
print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m")
sys.exit(1)
