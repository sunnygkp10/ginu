#!/usr/bin/env python3
"""The `about-me` gate — an environment fact offered to the person scope
is refused, not filed.
The failure it guards: a reading off `test_aec.py` ("AEC on this machine
measures as poor") written into `about-me`, the scope `personal.catch_up`
reads back as "what has been going on with the user".

Every check below is on the REFUSAL side except the two that prove the
gate can still say yes — a gate that refuses everything passes a refusal
test for the wrong reason, and a `return False` would be indistinguishable
from a working one without them.
Guards:
  - the exact historical candidate, verbatim, is refused
  - the environment veto OUTRANKS the subject test: naming the user does not
    rescue a fact about their machine
  - a genuinely personal fact is still admitted (both directions work)
  - non-personal scopes are untouched by the gate
  - the door, not just the handler: jobs.extraction DROPS a refused
    candidate — no Note is minted, nothing reaches propose()
  - a refusal is logged with its reason and the span that caused it
  - the prompt-side definition actually reaches the extractor prompt

Run:  .venv/bin/python scripts/test_memory_scope_policy.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_HOME = tempfile.mkdtemp(prefix="vori-scope-policy-")
os.environ["VORI_HOME"] = _HOME          # read at call time (storage/paths.py)

from vori.memory import model, scope_policy                      # noqa: E402
from vori.memory.dreamer import jobs                             # noqa: E402
from vori.memory.dreamer.scope import PassScope                  # noqa: E402
from vori.memory.notes import PERSONAL_SCOPE                     # noqa: E402
from vori.storage import logs                                    # noqa: E402

FAILED = 0

#: the note that caused this module to exist, copied out of the vault
_AEC_TITLE = "AEC on this machine measures as poor and likely causes interruptions"
_AEC_BODY = (
    "test_aec.py baseline shows poor echo cancellation. Rebuild completed "
    "but needs confirmation. Without improved performance or earphones, "
    "self-interruption during corpus capture is likely.")


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    print("the historical failure")
    d = scope_policy.admits_personal(_AEC_TITLE, _AEC_BODY)
    check("the real AEC candidate is REFUSED", not d.admit, f"admitted: {d}")
    check("refused as an environment fact", d.reason == "environment", d.reason)
    check("names the span that decided it", bool(d.evidence), repr(d.evidence))
    # title alone, in case a future body rewrite drops the filename
    check("refused on the title alone",
          not scope_policy.admits_personal(_AEC_TITLE).admit)

    print("the environment veto outranks the subject test")
    for text in (
        "Robin's machine has poor echo cancellation",
        "He rebuilt native/aec_io and the binary is still stale",
        "You should run the test suite before pushing",
        "His laptop drops the microphone when the display sleeps",
        "He set VORI_CORPUS_RETAIN=1 in his shell",
        "Robin's session.py:102 check silently wins",
    ):
        r = scope_policy.admits_personal(text)
        check(f"refuse {text[:44]!r}", not r.admit and r.reason == "environment",
              f"{r.reason}/{r.evidence}")

    print("no person named at all")
    for text in ("Corpus fixtures need three clips with far-end playing",
                 "The relay brokers one phone to one Mac"):
        r = scope_policy.admits_personal(text)
        check(f"refuse {text[:44]!r}", not r.admit)
    check("empty candidate refused", not scope_policy.admits_personal("", "").admit)

    print("the gate can still say yes")
    for text in ("He prefers Anthropic Claude over Codex for daily driving",
                 "The user wants the opening kept short and never spoken twice",
                 "He is based in Valencia and works office hours"):
        r = scope_policy.admits_personal(text)
        check(f"admit {text[:44]!r}", r.admit and r.reason == "ok", r.reason)
    check("Decision is truthy when it admits",
          bool(scope_policy.admits_personal("He prefers straight talk")))
    check("Decision is falsy when it refuses",
          not bool(scope_policy.admits_personal(_AEC_TITLE)))

    print("the door, not the handler — jobs.extraction")
    ctx = jobs.Ctx(vault=None, index=None, store=None,
                   scope=PassScope(from_head="", to_head="", vault_changes=[],
                                   doc_changes=[], log_records={}))
    offered = [
        {"scope": PERSONAL_SCOPE, "kind": "assumption",
         "title": _AEC_TITLE, "body": _AEC_BODY},
        {"scope": PERSONAL_SCOPE, "kind": "fact",
         "title": "He prefers Anthropic Claude over Codex", "body": ""},
        {"scope": "conventions", "kind": "convention",
         "title": "Measure the live page, not the diff", "body": ""},
        # the same environment fact, filed where it belongs: must pass
        {"scope": "projects/platform-independence", "kind": "assumption",
         "title": _AEC_TITLE, "body": _AEC_BODY},
    ]
    got = [a for a in jobs.extraction(ctx, extractor=lambda _r: offered)
           if a[0] == "candidate"]     # the stage also reports what it read
    titles = [n.meta.title for _k, n in got]
    scopes = [n.meta.scope for _k, n in got]
    check("three of four candidates survive", len(got) == 3, str(len(got)))
    check("NO about-me note was minted for the AEC fact",
          not any(s == PERSONAL_SCOPE and t == _AEC_TITLE
                  for s, t in zip(scopes, titles)),
          str(list(zip(scopes, titles))))
    check("the real personal fact still reaches propose()",
          "He prefers Anthropic Claude over Codex" in titles)
    check("a non-personal scope is untouched by the gate",
          "Measure the live page, not the diff" in titles)
    check("the SAME fact is allowed into a project scope",
          scopes.count("projects/platform-independence") == 1, str(scopes))

    print("the abstention is observable")
    rows = [r for r in logs.tail("dreamer/refused.jsonl", 10) if r.strip()]
    check("one refusal logged", len(rows) == 1, str(len(rows)))
    if rows:
        import json
        rec = json.loads(rows[-1])
        check("logs the scope refused", rec.get("scope") == PERSONAL_SCOPE)
        check("logs the reason", rec.get("reason") == "environment", str(rec))
        check("logs the offending span", bool(rec.get("evidence")), str(rec))
        check("logs the title, so it can be argued with",
              _AEC_TITLE[:30] in str(rec.get("title")))

    print("the prompt says what about-me is")
    hint = model._SCOPE_HINT
    check("names no operator", "robin" not in hint.lower()
          and "example" not in hint.lower())
    check("no he/him for the user",
          not re.search(r"\b(he|him|his|himself)\b", hint, re.I))
    check("says 'the user' and they/them",
          "the user" in hint and "they" in hint)
    check("a name-titled candidate is not admitted by name match",
          not scope_policy.admits_personal("Robin decided to use Codex").admit)
    check("rules out machine/test/codebase facts",
          all(w in hint for w in ("machine", "test", "codebase")))
    check("tells the model to drop rather than guess",
          "DROP THE CANDIDATE" in hint)
    # a refactor that stops appending the hint would silently undo the
    # prompt half of the fix, so capture the prompt the extractor really
    # builds rather than trusting that it still concatenates it
    seen: list[str] = []

    def _fake_run(prompt, **_kw):
        seen.append(prompt)
        return "[]"

    real_run = model.oneshot.call
    model.oneshot.call = lambda prompt, **kw: model.oneshot.Reply(_fake_run(prompt, **kw))
    try:
        model.extractor()({"sessions": ["a line"]})
    finally:
        model.oneshot.call = real_run
    check("the extractor really sends the definition",
          len(seen) == 1 and hint in seen[0],
          f"{len(seen)} prompts built")

    print("\n" + ("FAILED" if FAILED else "all ok"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
