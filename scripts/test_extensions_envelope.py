#!/usr/bin/env python3
"""extensions/1 — `vori/extensions/envelope.py`: the item envelope and
the schema-version gate (Extensions design §2.1, §2.2.3).

Guards:
  - write → read round-trips every common field, the area's own fields,
    and the `source` map, for both `.md` and `.yaml` items
  - `body_hash` is stable across a `source`/`created`/`updated` change and
    across key reordering; it changes when the body or a content field does
  - `is_modified` is None with no source, False when unchanged, True when
    edited — and None is never conflated with False
  - a `schema_version` above `EXT_SCHEMA` raises `EnvelopeRefused` naming
    both versions; a non-integer one is refused, never guessed
  - an older `schema_version` is brought forward through the migration
    runner on read, and the file on disk is not rewritten
  - slug validation rejects uppercase, spaces and >60 chars
  - `new_slug` dedups against a supplied set and respects the length cap
  - `write` rewrites `updated` on every save and refuses a bad envelope

Run:  python scripts/test_extensions_envelope.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.extensions import envelope, migrations  # noqa: E402
from vori.extensions.envelope import (  # noqa: E402
    EXT_SCHEMA, EnvelopeInvalid, EnvelopeRefused, body_hash, is_modified,
    new_slug, read, validate_common, write,
)

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def sample(**over) -> dict:
    env = {
        "schema_version": EXT_SCHEMA,
        "kind": "agent",
        "slug": "on-call",
        "name": "On-call",
        "version": "1.4",
        "use_when": "someone is paged and the runbook is unclear",
        "enabled": True,
        "system": False,
        "products": ["vori"],
        "source": {
            "url": "https://github.com/acme/vori-oncall",
            "kind": "repo",
            "revision": "a1b2c3d",
            "origin_hash": "sha256:0",
            "installed_at": "2026-09-06T21:14:00Z",
            "pack": "oncall-setup",
        },
        "auto_update": "inherit",
        "created": "2026-09-01T10:00:00Z",
        "updated": "2026-09-01T10:00:00Z",
        # an area's own field — must survive untouched
        "tier": "standard",
    }
    env.update(over)
    return env


BODY = "You are the on-call agent.\n\nRead the runbook first.\n"


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        print("round-trip")
        md = root / "agents" / "on-call.md"
        write(md, sample(), BODY)
        env, body = read(md)
        for k, v in sample().items():
            if k not in ("updated",):
                check(f"md keeps {k}", env.get(k) == v, f"{env.get(k)!r} != {v!r}")
        check("md keeps body", body.strip() == BODY.strip())
        check("md stamps schema_version", env["schema_version"] == EXT_SCHEMA)
        check("md updated is a Z stamp", envelope.STAMP_RE.match(env["updated"]) is not None)
        check("md file is frontmatter", md.read_text().startswith("---\nschema_version:"))

        ya = root / "surfaces" / "chart.yaml"
        write(ya, sample(kind="surface", slug="chart", template="<b>{{ x }}</b>"), "")
        env2, body2 = read(ya)
        check("yaml keeps source map", env2["source"] == sample()["source"])
        check("yaml keeps area field", env2["template"] == "<b>{{ x }}</b>")
        check("yaml body is empty", body2 == "")
        try:
            write(ya, sample(kind="surface", slug="chart"), "a body")
            check("yaml refuses a body", False)
        except EnvelopeInvalid as e:
            check("yaml refuses a body", "body" in str(e))

        print("hand-written yaml with a document marker")
        marked = root / "triggers" / "nightly.yaml"
        marked.parent.mkdir()
        marked.write_text("---\n" + envelope.render(sample(kind="trigger", slug="nightly"), "", "yaml"))
        mk, _ = read(marked)
        check("leading --- in yaml is not frontmatter", mk.get("slug") == "nightly")

        print("hand-written stamps")
        hand = root / "agents" / "hand.md"
        hand.write_text(textwrap.dedent("""\
            ---
            schema_version: 1
            kind: agent
            slug: hand
            name: Hand
            created: 2026-09-01T10:00:00Z
            updated: 2026-09-01T10:00:00Z
            source:
              kind: paste
              installed_at: 2026-09-06T21:14:00Z
            ---

            body
            """))
        h, _ = read(hand)
        check("unquoted stamp reads as the Z string", h["created"] == "2026-09-01T10:00:00Z")
        check("source.installed_at too", h["source"]["installed_at"] == "2026-09-06T21:14:00Z")
        check("no problems on a hand-written item", validate_common(h) == [], str(validate_common(h)))

        print("body_hash")
        base = envelope.render(sample(), BODY)
        h0 = body_hash(base)
        check("hash has the sha256 prefix", h0.startswith("sha256:"))
        prov = envelope.render(sample(
            source={"kind": "voice", "origin_hash": "sha256:zzz"},
            created="2020-01-01T00:00:00Z", updated="2030-01-01T00:00:00Z"), BODY)
        check("stable across source/created/updated", body_hash(prov) == h0)
        check("stable with source removed", body_hash(envelope.render(sample(source=None), BODY)) == h0)
        shuffled = dict(reversed(list(sample().items())))
        check("stable across key order", body_hash(envelope.render(shuffled, BODY)) == h0)
        check("stable across trailing whitespace", body_hash(envelope.render(sample(), BODY + "\n\n")) == h0)
        check("changes with the body", body_hash(envelope.render(sample(), BODY + "extra\n")) != h0)
        check("changes with a content field", body_hash(envelope.render(sample(name="Renamed"), BODY)) != h0)
        check("changes with an area field", body_hash(envelope.render(sample(tier="deep"), BODY)) != h0)
        check("yaml form hashes the same as md", body_hash(envelope.render(sample(), "", "yaml"))
              == body_hash(envelope.render(sample(), "", "md")))

        print("is_modified")
        check("None with no source", is_modified(sample(source=None), BODY) is None)
        check("None with a source but no origin_hash",
              is_modified(sample(source={"kind": "voice"}), BODY) is None)
        pristine = sample()
        pristine["source"]["origin_hash"] = body_hash(envelope.render(pristine, BODY))
        check("False when unchanged", is_modified(pristine, BODY) is False)
        check("still False after provenance changes",
              is_modified({**pristine, "updated": "2030-01-01T00:00:00Z"}, BODY) is False)
        check("True when the body changed", is_modified(pristine, BODY + "edit\n") is True)
        check("True when a field changed", is_modified({**pristine, "name": "X"}, BODY) is True)
        check("None is not False", is_modified(sample(source=None), BODY) is not False)

        print("the read rule")
        newer = root / "agents" / "future.md"
        newer.write_text(envelope.render(sample(schema_version=EXT_SCHEMA + 1), BODY))
        try:
            read(newer)
            check("newer refused", False)
        except EnvelopeRefused as e:
            check("newer refused naming both versions",
                  f"format {EXT_SCHEMA + 1}" in str(e) and f"reads {EXT_SCHEMA}" in str(e), str(e))
            check("refusal says what to do", "Update Ginu" in str(e))
        bad = root / "agents" / "bad.md"
        bad.write_text(envelope.render(sample(schema_version="two"), BODY))
        try:
            read(bad)
            check("non-integer refused", False)
        except EnvelopeRefused as e:
            check("non-integer refused, not guessed", "two" in str(e))

        # older → migrated forward through the runner; disk untouched
        older = root / "agents" / "old.md"
        older_text = envelope.render(sample(schema_version=EXT_SCHEMA - 1, source=None), BODY)
        older.write_text(older_text)
        steps = root / "steps"
        steps.mkdir()
        (steps / f"{EXT_SCHEMA:04d}_fixture.py").write_text(textwrap.dedent("""\
            def item(kind, env, body):
                env["brought_forward"] = True
                return env, body
            def pack(doc):
                return doc
            """))
        saved = migrations.MIGRATIONS_DIR
        try:
            try:
                read(older)
                check("older without the hop is refused", False)
            except EnvelopeRefused as e:
                check("older without the hop is refused loudly", f"{EXT_SCHEMA:04d}" in str(e), str(e))
            migrations.MIGRATIONS_DIR = steps
            o, ob = read(older)
            check("older is brought forward on read", o.get("brought_forward") is True)
            check("older reads at the current format", o["schema_version"] == EXT_SCHEMA)
            check("body survives the hop", ob.strip() == BODY.strip())
            check("disk is not rewritten by a read", older.read_text() == older_text)
        finally:
            migrations.MIGRATIONS_DIR = saved

        print("slug validation")
        for bad_slug, why in (("On-Call", "uppercase"), ("on call", "spaces"),
                              ("a" * 61, ">60 chars"), ("-lead", "leading hyphen"), ("", "empty")):
            probs = validate_common(sample(slug=bad_slug))
            check(f"rejects {why}", any(p.startswith("slug:") for p in probs), str(probs))
        check("accepts a good slug", not any(p.startswith("slug:") for p in validate_common(sample(slug="a" * 60))))
        check("clean sample has no problems", validate_common(sample()) == [], str(validate_common(sample())))

        print("other common checks")
        check("name too long", any(p.startswith("name:") for p in validate_common(sample(name="x" * 81))))
        check("use_when too long", any(p.startswith("use_when:") for p in validate_common(sample(use_when="x" * 201))))
        check("use_when may be empty", not any(p.startswith("use_when:") for p in validate_common(sample(use_when=""))))
        check("unknown kind", any(p.startswith("kind:") for p in validate_common(sample(kind="widget"))))
        check("kinds are a parameter",
              validate_common(sample(kind="product"), kinds={"product"}) == [])
        check("auto_update enum", any(p.startswith("auto_update:") for p in validate_common(sample(auto_update="maybe"))))
        check("repo source needs a url",
              any(p.startswith("source.url") for p in validate_common(sample(source={"kind": "repo"}))))
        check("voice source needs no url",
              validate_common(sample(source={"kind": "voice"})) == [])
        check("source may be null", validate_common(sample(source=None)) == [])
        check("bad stamp", any(p.startswith("created:") for p in validate_common(sample(created="yesterday"))))
        check("problems are a list, not a raise", isinstance(validate_common({}), list) and len(validate_common({})) >= 5)

        print("new_slug")
        check("slugifies", new_slug("My Agent!", set()) == "my-agent")
        check("dedups -2", new_slug("My Agent", {"my-agent"}) == "my-agent-2")
        check("dedups -3", new_slug("My Agent", {"my-agent", "my-agent-2"}) == "my-agent-3")
        long = new_slug("x" * 70, {"x" * 60})
        check("suffixed slug stays within the cap", long == "x" * 58 + "-2" and envelope.SLUG_RE.match(long))
        check("empty name still yields a slug", envelope.SLUG_RE.match(new_slug("!!!", set())) is not None)

        print("write")
        stale = sample(updated="2020-01-01T00:00:00Z", created="2020-01-01T00:00:00Z")
        write(md, stale, BODY)
        w, _ = read(md)
        check("updated rewritten on save", w["updated"] != "2020-01-01T00:00:00Z")
        check("created kept on save", w["created"] == "2020-01-01T00:00:00Z")
        try:
            write(md, sample(slug="Bad Slug"), BODY)
            check("write refuses a bad envelope", False)
        except EnvelopeInvalid as e:
            check("write refuses a bad envelope", any(p.startswith("slug:") for p in e.problems))
        check("bad write left the file intact", read(md)[0]["slug"] == "on-call")
        minted = sample()
        del minted["created"]
        del minted["schema_version"]
        write(root / "agents" / "minted.md", minted, BODY)
        m, _ = read(root / "agents" / "minted.md")
        check("created minted when absent", envelope.STAMP_RE.match(m["created"]) is not None)
        check("schema_version minted when absent", m["schema_version"] == EXT_SCHEMA)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
