#!/usr/bin/env python3
"""extensions/1.2 `engineslice` — the engine table's two acts
(`vori/session.py`'s `_state_register_acts`): `set_engine_platform` and
`set_engine_row` (design.md §7).

Built the same way `test_extensions_surface_screen_acts.py` and
`test_extensions_agent_screen_acts.py` do: boot a bare `Session` shell,
call `_state_register_acts`, invoke the registered handlers directly.

Guards, the four cases the task names:
  - setting a row pins it, and the `settings` slice says so (`source: user`)
  - setting an alias more expensive than the row's default returns a
    warning as data and still applies it — warn, never block (AG-10)
  - setting a tier that isn't one of the three is refused
  - `apex` is refused as a *row*, with the message pointing at the
    escalation row rather than the generic "unknown tier" message

Run:  python scripts/test_engine_acts.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        for var in ("VORI_MODEL", "VORI_WORKER_MODEL", "VORI_WORKER_SUMMARY_MODEL"):
            os.environ.pop(var, None)

        from vori.config import CFG
        from vori import models
        from vori.memory.system import MemorySystem
        from vori.session import VoiceSession as Session
        from vori.state import memmeta, runtime
        from vori.state.relay import Relay
        from vori.state.server import StateServer

        class Bag:
            status = "ready"

            def encode(self, texts):
                out = np.zeros((len(texts), 64))
                for i, t in enumerate(texts):
                    for tok in t.lower().split():
                        out[i, zlib.crc32(tok.encode()) % 64] += 1.0
                return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)

        real_boot = MemorySystem.boot.__func__

        def boot(cls, **kw):
            kw.setdefault("encoder", Bag())
            kw.setdefault("model_name", "test-bag")
            kw.setdefault("skip_lock", True)
            return real_boot(cls, **kw)
        MemorySystem.boot = classmethod(boot)

        CFG.VAULT = True
        CFG.VERIFY = False
        CFG.WORKDIR = tmp
        # `set_engine_platform` now also kicks off an auto-mapping pass
        # (tasks.md §1.4, trigger 1 of three). Point the CLI at nothing, so
        # this offline test's pass is the documented no-op instead of a real
        # `claude` call — §1.4's own test is where the pass is exercised.
        CFG.CLAUDE_BIN = os.path.join(tmp, "no-cli-here")
        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")
        memmeta.NOTES_DIR = os.path.join(tmp, "notes")
        memmeta.PRIMERS_DIR = os.path.join(tmp, "primers")
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")
        memmeta.reindex()
        relay = Relay(rt)
        with open(os.path.join(tmp, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=tmp)

        sess = Session.__new__(Session)
        sess._pool = None
        sess._verb_server = None
        sess._review = None
        sess._state_server = srv
        sess._state_session = w_sess
        sess._resume_project = ""
        # _state_register_acts builds a session-scoped FeedbackActs from this;
        # a stub that skips __init__ has to supply it or registration raises.
        sess._session_id = "test"
        events: list[str] = []
        from vori import ui as _ui
        orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = orig_event

        Session._state_register_acts(sess, srv)
        acts = srv._acts  # noqa: SLF001 — test-only peek at the registry

        for name in ("set_engine_platform", "set_engine_row"):
            check(f"{name} is registered", name in acts)

        def engine_slice() -> dict:
            data, _version = rt.snapshot("settings")
            return data["engine"]

        print("\n  a fresh vault: every row default, unpinned\n")
        check("light row is default", engine_slice()["rows"]["light"],
              {"alias": None, "pinned": False, "source": "default"})
        check("platforms lists the registry", engine_slice()["platforms"], list(models.REGISTRY))
        check("active platform is claude", engine_slice()["platform"], "claude")

        print("\n  setting a row pins it, and the slice says so\n")
        result = acts["set_engine_row"]({"tier": "light", "alias": "custom-light"})
        ok, why, *rest = result
        data = rest[0] if rest else {}
        check("it succeeds", ok, why)
        check("no warning — custom-light isn't a recognised, pricier alias",
              not data.get("warning"), str(data))
        check("the store round-trips pinned",
              models.read_engine_settings()["rows"]["light"],
              {"alias": "custom-light", "pinned": True})
        check("the slice says pinned, source user",
              engine_slice()["rows"]["light"],
              {"alias": "custom-light", "pinned": True, "source": "user"})
        check("resolution actually uses it", models.for_worker("light"), "custom-light")

        print("\n  clearing the alias un-pins\n")
        ok, why, *rest = acts["set_engine_row"]({"tier": "light", "alias": ""})
        check("it succeeds", ok, why)
        check("the store round-trips unpinned",
              models.read_engine_settings()["rows"]["light"],
              {"alias": None, "pinned": False})
        check("the slice is back to default",
              engine_slice()["rows"]["light"],
              {"alias": None, "pinned": False, "source": "default"})

        print("\n  an alias more expensive than the row's default warns, and still applies\n")
        ok, why, *rest = acts["set_engine_row"]({"tier": "light", "alias": "opus"})
        data = rest[0] if rest else {}
        check("it still succeeds — warn, never block (AG-10)", ok, why)
        check("a warning came back", bool(data.get("warning")), str(data))
        check("naming both the alias and the tier's default",
              "opus" in data.get("warning", "") and "haiku" in data.get("warning", ""),
              str(data))
        check("the override applied anyway",
              models.read_engine_settings()["rows"]["light"],
              {"alias": "opus", "pinned": True})
        check("resolution reflects the pricier override", models.for_worker("light"), "opus")

        print("\n  a cheaper (or unranked) alias never warns\n")
        ok, why, *rest = acts["set_engine_row"]({"tier": "deep", "alias": "haiku"})
        data = rest[0] if rest else {}
        check("it succeeds", ok, why)
        check("no warning — haiku is cheaper than deep's default (opus)",
              not data.get("warning"), str(data))

        print("\n  a tier that isn't one of the three is refused\n")
        before = models.read_engine_settings()
        ok, why, *rest = acts["set_engine_row"]({"tier": "made-up", "alias": "x"})
        check("it fails", ok is False)
        check("naming the bad tier", "made-up" in why, why)
        check("nothing was written", models.read_engine_settings(), before)

        print("\n  apex is refused as a row, pointing at the escalation row\n")
        ok, why, *rest = acts["set_engine_row"]({"tier": "apex", "alias": "fable"})
        check("it fails", ok is False)
        check("distinct from the generic unknown-tier refusal",
              "escalation" in why, why)
        check("nothing was written", models.read_engine_settings(), before)

        print("\n  set_engine_row with neither alias nor pinned is refused\n")
        ok, why, *rest = acts["set_engine_row"]({"tier": "standard"})
        check("it fails", ok is False)

        print("\n  set_engine_platform switches the active platform\n")
        ok, why, *rest = acts["set_engine_platform"]({"platform": "claude"})
        check("it succeeds (claude is the only registered platform today)", ok, why)
        check("the slice reflects it", engine_slice()["platform"], "claude")

        print("\n  set_engine_platform refuses an unregistered platform\n")
        before_platform = models.read_engine_settings()["platform"]
        ok, why, *rest = acts["set_engine_platform"]({"platform": "codex-cli"})
        check("it fails", ok is False)
        check("naming the unknown platform", "codex-cli" in why, why)
        check("nothing changed", models.read_engine_settings()["platform"], before_platform)

        # Engine switching: with a conversation live, the act
        # arms a context swap onto the new engine; the live bridge keeps
        # resolving its own engine's model until the pointer moves.
        print("\n  set_engine_platform mid-conversation arms the switch\n")
        from vori import ctxswap
        from vori.cli_bridge import ClaudeBridge
        models.write_engine_settings(platform="claude")
        CFG.MODEL = ""
        live = ClaudeBridge(on_text=lambda t: None)
        live.proc = type("P", (), {"poll": lambda self: None, "pid": 0})()
        live_model = live.model
        sess.bridge = live
        sess._ctxswap = ctxswap.SwapController(sess)       # never started
        ok, why, *rest = acts["set_engine_platform"]({"platform": "codex"})
        check("it succeeds", ok is True, why)
        check("and says the conversation moves at the next pause",
              "next pause" in why, why)
        check("the swap is armed onto codex", sess._ctxswap.target == "codex",
              repr(sess._ctxswap.target))
        check("the setting is the user's choice at once",
              models.read_engine_settings()["platform"] == "codex")
        check("the slice shows the switch in flight",
              engine_slice().get("switching") == {
                  "from": "claude", "to": "codex", "stage": "preparing"},
              repr(engine_slice().get("switching")))
        check("the live bridge still resolves a Claude model",
              models.resolve(models.MAIN, platform=live.platform) == live_model
              and live.platform == "claude", live_model)

        print("\n  an unregistered pick mid-switch changes nothing\n")
        ok, why, *rest = acts["set_engine_platform"]({"platform": "codex-cli"})
        check("it fails", ok is False)
        check("the switch stays armed", sess._ctxswap.target == "codex")

        print("\n  picking the engine the conversation is on withdraws it\n")
        ok, why, *rest = acts["set_engine_platform"]({"platform": "claude"})
        check("it succeeds", ok is True, why)
        check("saying the switch is cancelled", "cancelled" in why, why)
        check("nothing is armed", sess._ctxswap.target == "")
        check("the slice shows no switch", engine_slice().get("switching") is None,
              repr(engine_slice().get("switching")))

        print("\n  with no live conversation it is the plain setting\n")
        live.proc = None
        ok, why, *rest = acts["set_engine_platform"]({"platform": "codex"})
        check("it succeeds", ok is True, why)
        check("the plain message", why == "engine is now codex", why)
        check("nothing is armed", sess._ctxswap.target == "")
        models.write_engine_settings(platform="claude")

        print()
        if FAILED:
            print(f"{FAILED} check(s) FAILED")
        else:
            print("all checks passed")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
