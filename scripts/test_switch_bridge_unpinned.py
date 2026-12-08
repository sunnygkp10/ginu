#!/usr/bin/env python3
"""An engine-switch bridge must not stay pinned to the model it was built with.

After codex -> claude the replacement bridge was built
with an explicit model, which set `_model_override`, so a later Settings
conversation-row change restarted onto the OLD model (`--model opus`) while the
UI announced the new one. Sequence under test: engine switch -> Settings row
change -> restart argv carries the new model; and `_apply_restart` reports the
running model, writing it to the state session the chip reads.

Run:  python -B scripts/test_switch_bridge_unpinned.py
"""
from __future__ import annotations

import os
import sys
import types
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import cli_bridge, models  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

_ok: list[bool] = []


def check(name, ok, detail=""):
    _ok.append(bool(ok))
    print(("\033[32m  ok\033[0m" if ok else "\033[31mFAIL\033[0m"), name)
    if not ok and detail:
        print("       ", detail)


def model_of(argv):
    return argv[argv.index("--model") + 1] if "--model" in argv else None


# The switch builds the replacement with an explicit model, as session.py does.
bridge = cli_bridge.ClaudeBridge(on_text=lambda t: None, model="opus", effort="high")
sess = mock.MagicMock()
sess.bridge = types.SimpleNamespace(platform="codex")
with mock.patch.object(VoiceSession, "_install_engine_switch"), \
        mock.patch("vori.continuity.note_session_id"):
    VoiceSession.swap_install(sess, bridge)
check("first spawn after the switch carries the switch model",
      model_of(bridge._argv()) == "opus")

# Settings row change: conversation row now resolves to haiku. Restart.
bridge.session_id = "abc"
bridge.start = lambda: None
bridge.stop = lambda *a, **k: None
with mock.patch.object(models, "resolve", return_value="haiku"), \
        mock.patch.object(models, "resolve_effort", return_value="low"):
    bridge.restart()
check("restart after a Settings change carries the NEW model",
      model_of(bridge._argv()) == "haiku", str(bridge._argv()))

# _apply_restart announces the running model and feeds the chip.
said, updates = [], []
state = types.SimpleNamespace(update=lambda fn, **k: (updates.append(k), fn(d := {}),
                                                      updates.append(d)))
bridge.model = "opus"           # restart came back on something else
bridge.restart = lambda: None
bridge.session_id = None
app = types.SimpleNamespace(bridge=bridge, _state_session=state,
                            ui=types.SimpleNamespace(event=lambda k, m, *a: said.append(m)),
                            _on_continuity_session_id=lambda s: None)
with mock.patch("vori.session._forget_sent_if_new_conversation"):
    VoiceSession._apply_restart(app, "model", "haiku")
check("a mismatch is said plainly, not as success",
      any("asked for haiku, still on opus" in m for m in said)
      and not any("is now haiku" in m for m in said), str(said))
check("the state session (chip) gets the running model",
      {"model": "opus"} in updates, str(updates))

print(f"\n{_ok.count(True)}/{len(_ok)} checks passed")
sys.exit(1 if False in _ok else 0)
