#!/usr/bin/env python3
"""`vori/engine_models.py` — every model an engine offers, tiered — and the
pin semantics the Settings dropdowns stand on.

Guards:
  - the two real listings parse into tiers (output shapes captured from
    codex-cli 0.161.0 `model/list` and agy 1.2.7 `agy models`)
  - an engine with no listing gets the registry, never "missing"
  - a failed listing keeps the last good list and says why — never raises
  - the conversation row moves MAIN, and nothing else does; pinning a tier
    no longer changes the conversation's reasoning effort
  - a mapping pass on a listing engine reads the list, asks no model, and
    never touches a pinned row
  - a pinned model that leaves the list falls back to the recommendation,
    keeps its pin, is announced once, and is back in force when it returns
  - the act refuses an id the listing engine doesn't offer (decision 0035)

Run:  python scripts/test_engine_models.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

for _var in ("VORI_MODEL", "VORI_WORKER_MODEL", "VORI_WORKER_SUMMARY_MODEL"):
    os.environ.pop(_var, None)

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


AGY_OUTPUT = """Fetching available models...
gemini-3.8-flash-high\tGemini 3.8 Flash (High)
gemini-3.8-flash-medium\tGemini 3.8 Flash (Medium)
gemini-3.8-flash-low\tGemini 3.8 Flash (Low)
gemini-3.1-pro-high\tGemini 3.1 Pro (High)
gemini-3.1-pro-low\tGemini 3.1 Pro (Low)
claude-sonnet-4-6\tClaude Sonnet 4.6 (Thinking)
gpt-oss-120b-medium\tGPT-OSS 120B (Medium)
"""

# The ids and order codex-cli 0.161.0's `model/list` returned,
# plus the 6.1 Astra some accounts list.
CODEX_IDS = ["gpt-6.1-sol", "gpt-6.1-astra", "gpt-6-astra", "gpt-6-sol",
             "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"]


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import engine_automap, engine_models, models
        from vori.storage import bootstrap
        bootstrap.start(skip_lock=True)

        print("\n  the real listings, tiered\n")
        gemini = engine_models.parse_agy(models.GEMINI, AGY_OUTPUT)
        tiers = {m.id: m.tier for m in gemini}
        check("the progress line is not a model", len(gemini), 7)
        check("flash-low is light", tiers["gemini-3.8-flash-low"], "light")
        check("flash-medium and -high are standard",
              (tiers["gemini-3.8-flash-medium"], tiers["gemini-3.8-flash-high"]),
              ("standard", "standard"))
        check("pro is deep", tiers["gemini-3.1-pro-low"], "deep")
        check("another vendor's model through agy is offered, under other",
              tiers["claude-sonnet-4-6"], "other")
        check("the label is the CLI's display name, the id is the id",
              (gemini[0].id, gemini[0].label), ("gemini-3.8-flash-high", "Gemini 3.8 Flash (High)"))
        codex_tiers = {i: engine_models.classify(models.CODEX, i) for i in CODEX_IDS}
        check("codex: sol is standard (the tester's pick)", codex_tiers["gpt-6.1-sol"], "standard")
        check("codex: astra is deep", codex_tiers["gpt-6.1-astra"], "deep")
        check("codex: luna is light, terra standard",
              (codex_tiers["gpt-6-luna"], codex_tiers["gpt-5.6-terra"]), ("light", "standard"))

        print("\n  no listing: the registry stands in, and nothing is ever missing\n")
        claude = engine_models.catalog("claude")
        check("claude's catalog is the declaration", claude.source, "registry")
        check("...not authoritative", claude.authoritative, False)
        check("...and complete", sorted(claude.ids()), ["fable", "haiku", "opus", "sonnet"])
        check("a model the registry doesn't name is not 'missing'",
              engine_models.is_missing("claude", "claude-opus-4-7"), False)
        check("a codex catalog before any listing is the registry too",
              engine_models.catalog("codex").source, "registry")
        check("every platform has a view for the slice",
              sorted(engine_models.views()), sorted(models.REGISTRY))

        print("\n  a failed listing keeps the last good one and says why\n")
        listing = {"ids": list(CODEX_IDS), "fail": None}

        def fake_codex(adapter):
            if listing["fail"]:
                raise RuntimeError(listing["fail"])
            return [engine_models.ModelInfo(id=i, tier=engine_models.classify(adapter, i))
                    for i in listing["ids"]]
        engine_models.LISTERS["codex-app-server"] = fake_codex
        good = engine_models.refresh("codex")
        check("the listing is authoritative", (good.source, good.authoritative), ("cli", True))
        check("cheapest tier first", good.models[0].tier, "light")
        listing["fail"] = "not signed in"
        after = engine_models.refresh("codex")
        check("refresh does not raise, and the list stands", after.ids(), good.ids())
        check("the reason is carried", "not signed in" in (after.error or ""), True)
        listing["fail"] = None
        engine_models.refresh("codex")
        check("the cache survives a restart (read back from disk)",
              (engine_models.reset_for_tests(), engine_models.catalog("codex").ids())[1], good.ids())

        print("\n  the conversation row moves the conversation, and only it\n")
        models.write_engine_settings(platform="codex")
        check("recommended conversation model on codex", models.resolve(models.MAIN), "gpt-6-astra")
        check("...thinking at the declared effort", models.resolve_effort(models.MAIN), "high")
        models.write_engine_settings(rows={"conversation": {"alias": "gpt-6.1-sol", "pinned": True}},
                                     overwrite_pinned=True)
        check("pinned: the conversation runs on Sol", models.resolve(models.MAIN), "gpt-6.1-sol")
        check("...at the same effort it had", models.resolve_effort(models.MAIN), "high")
        check("deep tier untouched", models.for_worker("deep"), "gpt-6-astra")
        check("worker default untouched", models.resolve(models.WORKER), "gpt-5.6-terra")
        models.write_engine_settings(rows={"deep": {"alias": "gpt-6.1-sol", "pinned": True}},
                                     overwrite_pinned=True)
        models.write_engine_settings(rows={"conversation": {"alias": None, "pinned": False}},
                                     overwrite_pinned=True)
        check("pinning deep leaves the conversation's model alone",
              models.resolve(models.MAIN), "gpt-6-astra")
        check("...and its effort (it used to inherit apex's xhigh)",
              models.resolve_effort(models.MAIN), "high")
        models.write_engine_settings(rows={"deep": {"alias": None, "pinned": False}},
                                     overwrite_pinned=True)

        print("\n  a mapping pass on a listing engine reads the list, asks no model\n")
        models.write_engine_settings(rows={"conversation": {"alias": "gpt-6.1-sol", "pinned": True}},
                                     overwrite_pinned=True)
        asked = []
        real_classify = engine_automap._classify
        engine_automap._classify = lambda *a, **k: (asked.append(1), ([], "no"))[1]
        real_version = engine_automap.cli_version
        engine_automap.cli_version = lambda: "0.161.0"
        listing["ids"] = [i for i in CODEX_IDS if i != "gpt-5.6-luna"]
        engine_automap.remap(engine_automap.MANUAL, force=True)
        check("the classifier was never asked", asked, [])
        check("the pass succeeded", engine_automap.last_attempt()["state"], "ok")
        check("the conversation pin survived the pass",
              models.read_engine_settings()["rows"]["conversation"],
              {"alias": "gpt-6.1-sol", "pinned": True, "effort": None})
        check("a declared default the list lost is replaced by its tier's newest",
              models.read_engine_settings()["rows"]["light"]["alias"], "gpt-6-luna")
        check("...as an auto row, not a pin",
              models.read_engine_settings()["rows"]["light"]["pinned"], False)
        check("a declared default still listed stays default",
              models.read_engine_settings()["rows"]["deep"]["alias"], None)
        engine_automap._classify = real_classify

        print("\n  a pinned model that leaves the list: fall back, keep running, say so once\n")
        said = []
        from vori import ui
        real_event = ui.event
        ui.event = lambda kind, text, level=1: said.append(text)
        listing["ids"] = [i for i in CODEX_IDS if i != "gpt-6.1-sol"]
        engine_models.refresh("codex")
        check("the conversation runs on the recommendation", models.resolve(models.MAIN), "gpt-6-astra")
        check("the pin is still stored",
              models.read_engine_settings()["rows"]["conversation"]["alias"], "gpt-6.1-sol")
        row = models.engine_slice_view()["rows"]["conversation"]
        check("the page row says missing, and what runs instead",
              (row["missing"], row["model"]), (True, "gpt-6-astra"))
        check("the person was told, once", len(said), 1)
        check("...in words that name both models",
              "gpt-6.1-sol" in said[0] and "gpt-6-astra" in said[0], True)
        engine_models.refresh("codex")
        engine_models.reset_for_tests()          # a restart in between
        engine_models.LISTERS["codex-app-server"] = fake_codex
        engine_models.refresh("codex")
        check("not again on the next listing, nor after a restart", len(said), 1)
        listing["ids"] = list(CODEX_IDS)
        engine_models.refresh("codex")
        check("the model came back: the pin is in force again", models.resolve(models.MAIN), "gpt-6.1-sol")
        listing["ids"] = [i for i in CODEX_IDS if i != "gpt-6.1-sol"]
        engine_models.refresh("codex")
        check("and gone again is told again", len(said), 2)
        ui.event = real_event
        listing["ids"] = list(CODEX_IDS)
        engine_models.refresh("codex")

        print("\n  the act: ids only, refused when the engine doesn't offer it\n")
        from vori.session import VoiceSession
        moved = []
        stub = types.SimpleNamespace(_apply_conversation_model=moved.append)
        ok, why, _ = VoiceSession._set_engine_row(stub, "conversation", "GPT-6.1-Sol", True, None)
        check("a display name is refused", ok, False)
        check("...saying the engine doesn't offer it", "doesn't offer" in why, True)
        ok, why, _ = VoiceSession._set_engine_row(stub, "deep", "gpt-9-imagined", True, None)
        check("an invented id is refused", ok, False)
        models.write_engine_settings(rows={"conversation": {"alias": None, "pinned": False}},
                                     overwrite_pinned=True)
        ok, why, _ = VoiceSession._set_engine_row(stub, "conversation", "gpt-6.1-sol", True, None)
        check("a listed id is pinned", (ok, models.read_engine_settings()["rows"]["conversation"]["pinned"]),
              (True, True))
        check("...and the live conversation is told to move", moved, ["gpt-6.1-sol"])
        ok, why, _ = VoiceSession._set_engine_row(stub, "conversation", "", True, None)
        check("blank unpins, back to the recommendation",
              (ok, models.read_engine_settings()["rows"]["conversation"]["pinned"], models.resolve(models.MAIN)),
              (True, False, "gpt-6-astra"))
        check("...and the conversation moves back", moved, ["gpt-6.1-sol", "gpt-6-astra"])
        ok, why, _ = VoiceSession._set_engine_row(stub, "apex", "gpt-6.1-sol", True, None)
        check("apex is still not a row", ok, False)
        engine_automap.cli_version = real_version

    passed = sum(_results)
    print(f"\n{passed}/{len(_results)} passed")
    return 0 if passed == len(_results) else 1


if __name__ == "__main__":
    sys.exit(main())
