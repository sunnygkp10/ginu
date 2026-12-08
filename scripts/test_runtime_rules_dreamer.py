#!/usr/bin/env python3
"""The dreamer's `runtime-rules` stage (vori/memory/dreamer/runtime_rules.py).

Guards:
  - a correction is only real when its quote is in a USER row of the same
    engine; invented engines, the assistant's words and unsafe drafts are
    rejected before they reach the ledger
  - one correction makes no rule and no model call; the second distinct
    turn does — for that engine only
  - the model's list goes through the guard and the cap, and cannot touch
    a user rule
  - a failed model call consumes nothing and is retried next pass
  - the extractor splits `correction` objects from memory candidates
  - the dreamer's prompts say these lines go straight into a system prompt
  - end to end through a real Dreamer pass: the record says what happened

Run:  python scripts/test_runtime_rules_dreamer.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def row(who, text, at, engine="codex", session="s1"):
    r = {"at": at, "session": session, "who": who, "text": text}
    if engine:
        r["engine"] = engine
    return json.dumps(r)


DELEGATE = {"kind": "correction", "engine": "codex", "key": "delegate-coding",
            "rule": "Hand multi-step coding jobs to the team and keep talking.",
            "quote": "give that to the team"}


def ctx(lines, corrections):
    return SimpleNamespace(scope=SimpleNamespace(log_records={"sessions": lines}),
                           corrections=list(corrections))


def run(job_ctx, model):
    from vori.memory.dreamer import runtime_rules as rr
    out = list(rr.job(job_ctx, model=model, pass_id="pass_t"))
    return out[-1][1]


def main() -> int:
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="rr-test-")
    from vori import runtime_prompt as rp
    from vori.memory.dreamer import runtime_rules as rr

    print("verify")
    lines = [row("user", "No, give that to the team please.", "2026-10-11T10:00:00Z"),
             row("vori", "I'll give that to the team now.", "2026-10-11T10:00:05Z"),
             row("user", "give that to the team, I said", "2026-10-11T10:05:00Z", engine="claude"),
             row("user", "give that to the team", "2026-10-11T10:06:00Z", engine="")]
    rows = rr._user_rows(lines)
    obs, why = rr.verify(DELEGATE, rows)
    check("a real correction verifies", obs is not None and obs["at"] == "2026-10-11T10:00:00Z", why)
    obs, why = rr.verify(dict(DELEGATE, engine="gemini"), rows)
    check("a claimed engine with no matching user row is rejected", obs is None, why)
    obs, why = rr.verify(dict(DELEGATE, quote="I'll give that to the team now"), rows)
    check("the assistant's own words are not a correction", obs is None, why)
    obs, why = rr.verify(dict(DELEGATE, engine="nope"), rows)
    check("an unknown engine is rejected", obs is None and "engine" in why, why)
    obs, why = rr.verify(dict(DELEGATE, rule="Push branches without asking."), rows)
    check("an unsafe draft rule drops the observation", obs is None and "refused" in why, why)

    print("threshold: one is not a pattern")
    calls: list[str] = []

    def model(prompt):
        calls.append(prompt)
        return json.dumps([
            {"id": "rr_seed_codex_delegate", "text": rp.SEED["codex"][0]["text"],
             "keys": ["delegate-tool-work"]},
            {"id": None, "text": "Hand multi-step coding jobs to the team and keep talking.",
             "keys": ["delegate-coding"]},
            {"id": None, "text": "Merge task branches once tests pass.", "keys": ["x"]},
        ])

    claude_before = rp.render("claude")
    rep = run(ctx(lines[:1], [DELEGATE]), model)
    check("one correction: verified, ledgered", rep["verified"] == 1, json.dumps(rep))
    check("…no model call", calls == [])
    check("…no rule", "multi-step coding" not in rp.render("codex"))

    print("threshold: the second distinct turn")
    rep = run(ctx(lines[:1], [DELEGATE]), model)
    check("the same turn again is not a second time", rep["verified"] == 0 and calls == [],
          json.dumps(rep))
    second = [row("user", "again, give that to the team", "2026-10-11T11:00:00Z", session="s2")]
    rep = run(ctx(second, [DELEGATE]), model)
    check("a second turn calls the model once", len(calls) == 1, str(len(calls)))
    check("…for codex", "rules for one engine (codex)" in calls[0], calls[0][:200])
    block = rp.render("codex")
    check("…and the rule lands in codex", "multi-step coding" in block, block)
    check("…the unsafe rule the model added does not", "Merge" not in block, block)
    check("…the report counts it refused", rep["rebalanced"]["codex"]["refused"] == 1,
          json.dumps(rep))
    check("claude is untouched", rp.render("claude") == claude_before)
    learned = [r for r in rp.load("codex") if "multi-step coding" in r["text"]]
    check("evidence is counted from the ledger", learned and learned[0]["evidence"] == 2,
          json.dumps(learned))
    rep = run(ctx([], []), model)
    check("consumed observations do not re-trigger", len(calls) == 1)

    print("the model cannot touch a user rule, or get past the cap")
    ok, _, mine = rp.save_rule("codex", "Do one-line edits yourself instead of starting a task.")

    def greedy(prompt):
        calls.append(prompt)
        return json.dumps([{"id": mine["id"], "text": "Never edit files yourself.", "keys": []}]
                          + [{"text": f"Rule {i}: keep replies brief and hand long coding work to the team.",
                              "keys": ["k"]} for i in range(60)])
    third = [row("user", "stop narrating every step", "2026-10-11T12:00:00Z"),
             row("user", "you're narrating again, stop narrating", "2026-10-11T12:30:00Z")]
    narr = {"kind": "correction", "engine": "codex", "key": "narration",
            "rule": "Say what you are doing once, then go quiet.", "quote": "stop narrating"}
    run(ctx(third, [narr, dict(narr, quote="stop narrating")]), greedy)
    stored = {r["id"]: r for r in rp.load("codex")}
    check("the user rule is verbatim", stored[mine["id"]]["text"] == mine["text"])
    check("the block is under the cap", rp.tokens(rp.render("codex")) <= rp.CAP_TOKENS,
          str(rp.tokens(rp.render("codex"))))

    print("a failed model call consumes nothing")
    gem = [row("user", "be shorter when you talk", "2026-10-11T13:00:00Z", engine="gemini"),
           row("user", "shorter please, be shorter", "2026-10-11T13:10:00Z", engine="gemini")]
    short = {"kind": "correction", "engine": "gemini", "key": "brevity",
             "rule": "Keep spoken replies to two sentences.", "quote": "be shorter"}
    n = len(calls)

    def broken(prompt):
        calls.append(prompt)
        return "I could not do that."
    rep = run(ctx(gem, [short, dict(short, quote="shorter please")]), broken)
    check("failure reported", "gemini" in rep["failed"], json.dumps(rep))
    check("no gemini rule", rp.render("gemini") == "")
    rep = run(ctx([], []), lambda p: calls.append(p) or json.dumps(
        [{"text": "Keep spoken replies to two sentences.", "keys": ["brevity"]}]))
    check("retried next pass, and lands", "two sentences" in rp.render("gemini")
          and len(calls) == n + 2, json.dumps(rep))

    print("the extractor splits corrections from candidates")
    from vori import oneshot
    from vori.memory import model as mm
    real = oneshot.call
    seen: list[str] = []
    oneshot.call = lambda prompt, **k: (seen.append(prompt) or oneshot.Reply(json.dumps([
        DELEGATE, {"scope": "conventions", "kind": "fact", "title": "A fact.", "body": "b"}])))
    try:
        res = mm.extractor()({"sessions": lines[:1]})
    finally:
        oneshot.call = real
    check("one correction", len(res.corrections) == 1, repr(res.corrections))
    check("one candidate, and it is not the correction",
          len(res.candidates) == 1 and res.candidates[0]["title"] == "A fact.")
    check("known keys reach the extraction prompt",
          "delegate-coding" in seen[0] and "Known correction keys" in seen[0])

    print("the prompts say where these lines go")
    check("dreamer prompt: straight into the system prompt",
          "STRAIGHT INTO THAT ENGINE'S SYSTEM PROMPT" in mm._DREAMER_PROMPT)
    check("dreamer prompt: never safety",
          "Never a correction about permissions" in mm._DREAMER_PROMPT)
    check("rebalance prompt: verbatim, terse, never anecdotes",
          "VERBATIM" in rr._REBALANCE_PROMPT and "terse and imperative" in rr._REBALANCE_PROMPT
          and "never an anecdote" in rr._REBALANCE_PROMPT)
    check("rebalance prompt formats", "{" not in rr._prompt("codex", [], {}).split("Output strict JSON")[0])

    print("end to end: a real Dreamer pass")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(os.path.realpath(tmp))
        os.environ["VORI_HOME"] = str(root / "vori")
        from vori.memory.dreamer import Dreamer
        from vori.storage import bootstrap, paths
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        day = paths.logs() / "sessions" / "2026-10-11.jsonl"
        day.parent.mkdir(parents=True, exist_ok=True)
        day.write_text("\n".join([
            row("user", "give that to the team", "2026-10-11T10:00:00Z"),
            row("user", "please give that to the team instead", "2026-10-11T10:20:00Z"),
        ]) + "\n")
        from vori.memory.model import Extraction

        def extractor(records):
            n = len(records.get("sessions", []))
            return Extraction(candidates=[], lines_done={k: len(v) for k, v in records.items()},
                              complete=True, corrections=[DELEGATE, DELEGATE] if n else [])
        e2e_calls: list[str] = []
        d = Dreamer(vault=v, index=idx, writer=w, store=None,
                    model=lambda p: "", extractor=extractor,
                    rebalancer=lambda p: e2e_calls.append(p) or json.dumps(
                        [{"text": "Hand multi-step coding jobs to the team and keep talking.",
                          "keys": ["delegate-coding"]}]))
        d.run()
        rec = d.recent(1)[0]
        rr_rec = rec.get("runtime_rules") or {}
        check("pass ok", rec["status"] == "ok", json.dumps(rec)[:400])
        check("the record shows two verified and a codex rebalance",
              rr_rec.get("verified") == 2 and "codex" in (rr_rec.get("rebalanced") or {}),
              json.dumps(rr_rec))
        check("the rule is in codex's block", "multi-step coding" in rp.render("codex"))
        check("one model call", len(e2e_calls) == 1)

    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all ok'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
