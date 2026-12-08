#!/usr/bin/env python3
"""extensions/47 — the Vocabulary area module (`vori/extensions/vocab.py`,
`vori/extensions/vocab_verbs.py`, Extensions design §4.2, implementation
task 47 `vocabdef`).

Guards, the task's own list:
  - a 3-character alias is refused
  - a common-word alias produces a warn-not-block result
  - a fresh vault seeds the `vori` example

Plus the shape this module shares with `surfaces.py`/`triggers.py`: CRUD
round-trips through `vocab.py` directly and through `ext vocab
add|edit|remove|list` via `on_ext`, registering with the shared index and
the façade.

Run:  python scripts/test_extensions_vocab_def.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn, code: str | None = None) -> str:
    """Run `fn`, returning the `HandlerError` message, or '' if it did not
    raise one. `code`, when given, is checked too."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import index as ext_index
        from vori.extensions import vocab
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        # ── a fresh vault seeds the vori example (VO-5) ───────────────────
        print("a fresh vault seeds the vori worked example")
        seeded = vocab.get_vocab("vori")
        check("the vori entry exists", seeded is not None)
        check("written is vori", seeded["written"] == "vori", seeded)
        check("spoken is the respelling", seeded["spoken"] == "vor-ee", seeded)
        check("hear carries the recorded mis-transcriptions",
              seeded["hear"] == ["vory", "vorey", "wori", "warri", "vari"],
              seeded["hear"])
        check("the note explains why", "never heard" in seeded["note"].lower(),
              seeded["note"])
        check("vori itself never warns (not a common word)",
              seeded["warnings"] == [], seeded["warnings"])
        check("kind is vocab", seeded["kind"] == "vocab")
        check("seeding again writes nothing new (idempotent)",
              vocab.ensure_vori_example(vault_path=report.vault.path) == [])

        # ── CRUD round-trip ────────────────────────────────────────────────
        print("\ncreate / get round-trip with all fields")
        row = vocab.create_vocab(
            {"written": "acme", "spoken": "ack-me", "hear": ["ackme", "acmey"],
             "bias": 1.5, "priority": 8, "note": "the product's own name"},
            writer=w, actor="test")
        check("create returns the row", row["written"] == "acme", row)
        check("slug derived from name", row["slug"] == "acme", row["slug"])
        check("kind is vocab", row["kind"] == "vocab")
        check("spoken persisted", row["spoken"] == "ack-me")
        check("hear persisted", row["hear"] == ["ackme", "acmey"])
        check("bias persisted", row["bias"] == 1.5)
        check("priority persisted", row["priority"] == 8)
        check("note persisted", row["note"] == "the product's own name")
        check("not modified (no source)", row["modified"] is None, str(row["modified"]))
        check("no warnings on clean aliases", row["warnings"] == [], row["warnings"])

        fetched = vocab.get_vocab("acme")
        check("get finds it", fetched is not None)
        check("get agrees with create", fetched["hear"] == ["ackme", "acmey"])

        listed = [r["slug"] for r in vocab.list_vocab()]
        check("list includes it", "acme" in listed, listed)
        check("list includes the seeded example", "vori" in listed, listed)

        print("\nupdate round-trip")
        updated = vocab.update_vocab(
            "acme", {"priority": 3, "note": "updated"}, writer=w, actor="test")
        check("priority changed", updated["priority"] == 3)
        check("note changed", updated["note"] == "updated")
        check("spoken untouched by a partial patch", updated["spoken"] == "ack-me")
        refetched = vocab.get_vocab("acme")
        check("update persisted to disk", refetched["note"] == "updated")

        print("\ndelete round-trip")
        vocab.delete_vocab("acme", writer=w, actor="test")
        check("get is None after delete", vocab.get_vocab("acme") is None)
        check("list no longer has it",
              "acme" not in [r["slug"] for r in vocab.list_vocab()])

        print("\nget/update/delete on a slug that never existed")
        check("get returns None", vocab.get_vocab("no-such-word") is None)
        msg = refused(lambda: vocab.update_vocab(
            "no-such-word", {"note": "x"}, writer=w, actor="test"), "not_found")
        check("update refuses not_found", msg != "", msg)
        msg = refused(lambda: vocab.delete_vocab(
            "no-such-word", writer=w, actor="test"), "not_found")
        check("delete refuses not_found", msg != "", msg)

        # ── VO-8: an alias under 4 characters is refused ─────────────────
        print("\na 3-character alias is refused")
        msg = refused(lambda: vocab.create_vocab(
            {"written": "widget", "spoken": "wij-it", "hear": ["wij"]},
            writer=w, actor="test"), "invalid")
        check("short alias refused", msg != "", msg)
        check("names the offending alias", "wij" in msg, msg)
        check("never written", vocab.get_vocab("widget") is None)

        print("a 4-character alias is accepted (the boundary)")
        four = vocab.create_vocab(
            {"written": "widg", "spoken": "wij", "hear": ["wijx"]},
            writer=w, actor="test")
        check("boundary alias accepted", four["hear"] == ["wijx"], four)
        vocab.delete_vocab(four["slug"], writer=w, actor="test")

        # ── VO-8: a common-word alias warns, never blocks ─────────────────
        print("\na common-word alias produces a warn-not-block result")
        common = vocab.create_vocab(
            {"written": "vault", "spoken": "vawlt", "hear": ["water", "food"]},
            writer=w, actor="test")
        check("the write succeeds despite the common words", common["hear"] ==
              ["water", "food"], common)
        check("both common aliases produce a warning",
              len(common["warnings"]) == 2, common["warnings"])
        check("the warning names the alias", any("water" in w_ for w_ in common["warnings"]),
              common["warnings"])
        check("the user's choice wins — the entry is really on disk",
              vocab.get_vocab("vault") is not None)

        pre_check = vocab.alias_warnings(["water", "xyzzyplugh"])
        check("alias_warnings is a pure, callable check",
              len(pre_check) == 1 and "water" in pre_check[0], pre_check)

        # ── required fields ────────────────────────────────────────────────
        print("\nwritten and spoken are required")
        msg = refused(lambda: vocab.create_vocab(
            {"spoken": "no-written"}, writer=w, actor="test"), "invalid")
        check("missing written refused", msg != "", msg)

        msg = refused(lambda: vocab.create_vocab(
            {"written": "noSpoken", "slug": "no-spoken-word"}, writer=w, actor="test"),
            "invalid")
        check("missing spoken refused", msg != "", msg)
        check("names spoken", "spoken" in msg, msg)

        # ── duplicate slug ─────────────────────────────────────────────────
        print("\na duplicate slug is refused at create")
        vocab.create_vocab({"written": "dup", "spoken": "dup", "slug": "dupword"},
                           writer=w, actor="test")
        msg = refused(lambda: vocab.create_vocab(
            {"written": "other", "spoken": "other", "slug": "dupword"},
            writer=w, actor="test"), "conflict")
        check("colliding slug refused", msg != "", msg)

        # ── registers with the shared index and the façade ────────────────
        print("\nregisters with the shared index and the façade")
        ext_index.reset()
        vocab.register()
        check("vocab is registered under its own kind",
              "vori" in [r["slug"] for r in ext_index.list("vocab")])
        check("vocab advertises add|edit|remove|list",
              ext_index._KINDS["vocab"].actions ==  # noqa: SLF001 — test-only peek
              ("add", "edit", "remove", "list"),
              ext_index._KINDS["vocab"].actions)
        check("vocab is never rendered into the routing block",
              "vocab" in ext_index.NOT_IN_BLOCK, ext_index.NOT_IN_BLOCK)

        facade = vocab.view()
        entries = facade["extensions"]["vocabulary"]["entries"]
        check("the façade carries entries", any(e["slug"] == "vori" for e in entries),
              entries)
        # This used to assert `budget_chars == 0` — the placeholder this
        # module left for task 48. `vocab_inbound` has landed, so the four
        # budget fields are real now: the shape is still the contract, but
        # the numbers come from the renderer that knows the budget.
        vocabulary = facade["extensions"]["vocabulary"]
        check("the façade carries the budget fields the screen reads",
              set(vocabulary) == {"entries", "in_prompt", "budget_chars",
                                  "used_chars", "dropped"}, sorted(vocabulary))
        check("and they are the renderer's real numbers, not the placeholder",
              vocabulary["budget_chars"] > 0
              and vocabulary["used_chars"] > 0
              and any(e["slug"] == "dupword" for e in vocabulary["in_prompt"]),
              vocabulary)
        # The seeded 'vori' entry is kept out of Whisper's prompt on purpose
        # (asr_artifacts: Whisper echoes prompt words on silence), so it is
        # reported as dropped rather than in the prompt.
        check("the echo-prone seed word is dropped with its reason",
              {e["slug"]: e["reason"] for e in vocabulary["dropped"]}.get("vori")
              == "echo-prone", vocabulary["dropped"])
        ext_index.reset()

        # ── ext vocab add|edit|remove|list through on_ext ─────────────────
        print("\next vocab add|edit|remove|list, through on_ext")
        from vori.extensions import verbs as ext_verbs
        from vori.state.registry import Registry

        reply = ext_verbs.on_ext({"action": "vocab-add",
                                  "fields": {"written": "gizmo", "spoken": "giz-mo"}})
        check("on_ext refuses before a writer is registered",
              reply.get("ok") is False and "writer" in reply.get("error", ""), reply)

        reg = Registry()
        ext_verbs.register(reg, writer=w)
        vocab.register()

        reply = ext_verbs.on_ext({"action": "vocab-add",
                                  "fields": {"written": "gizmo", "spoken": "giz-mo",
                                             "hear": ["gizmoh"]}})
        check("add succeeds", reply.get("ok") is True, reply)
        slug = reply["item"]["slug"]
        check("slug derived", slug == "gizmo", slug)

        reply = ext_verbs.on_ext({"action": "vocab-edit", "slug": slug,
                                  "patch": {"priority": 9}})
        check("edit succeeds", reply.get("ok") is True, reply)
        check("edit persisted", reply["item"]["priority"] == 9)

        # ── ext.vocab_edit, the browser's door (task 50 vocabui) ───────────
        print("\next.vocab_edit — the Vocabulary screen's write door")
        result = reg.run_command("ext.vocab_edit", {"slug": slug, "patch": {"priority": 2}})
        check("ext.vocab_edit persists the patch", result["priority"] == 2, result)
        check("ext.vocab_edit returns the full row", result["slug"] == slug, result)

        reply = ext_verbs.on_ext({"action": "vocab-list"})
        check("list succeeds", reply.get("ok") is True, reply)
        check("list includes the new entry",
              any(i["slug"] == slug for i in reply["items"]), reply["items"])

        reply = ext_verbs.on_ext({"action": "vocab-remove", "slug": slug})
        check("remove succeeds", reply.get("ok") is True, reply)
        check("really gone", vocab.get_vocab(slug) is None)

        reply = ext_verbs.on_ext({"action": "vocab-edit", "slug": "no-such-word",
                                  "patch": {"note": "x"}})
        check("editing a missing entry is a clean not_found",
              reply.get("ok") is False and reply.get("code") == "not_found", reply)

        ext_index.reset()

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
