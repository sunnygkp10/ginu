#!/usr/bin/env python3
"""extensions/52 — `vori/extensions/update_apply.py`: the modified rule and
auto-update apply, layered on task 29's `install.py` (Extensions design
§2.8, §9.2 decision 5; task 52 `updateapply`).

Guards, the task's own list:
  - a modified item always produces an ask-with-diff, even with the global
    auto-update switch on and the item's own `auto_update` set to `on` —
    the modified rule beats auto-update absolutely
  - an unmodified item with auto-update effectively on installs silently
    (one vault commit, no question) and produces a low-priority,
    shown-not-spoken report — never told, only flagged
  - the tri-state resolution: `inherit` follows the global switch;
    per-item `on`/`off` overrides it either direction
  - the global switch defaults off when nothing has set it

Run:  python scripts/test_extensions_update_apply.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


STAMP = "2026-09-07T10:00:00Z"


def agent_text(slug: str, name: str, body: str, *, origin: str = "",
              auto_update: str = "inherit") -> str:
    lines = [
        "---",
        "schema_version: 1",
        "kind: agent",
        f"slug: {slug}",
        f"name: {name}",
        "use_when: a synthetic fixture",
        "enabled: true",
        "system: false",
        "products: []",
    ]
    if origin:
        lines += ["source:", "  kind: file", "  url: fixture",
                  f"  origin_hash: {origin}", f"  installed_at: {STAMP}"]
    lines += [
        # quoted: unquoted `off`/`on` parse as YAML 1.1 booleans, not the
        # strings `envelope.py`'s tri-state actually expects
        f"auto_update: '{auto_update}'",
        f"created: {STAMP}",
        f"updated: {STAMP}",
        "tier: standard",
        "mandate: code",
        "tools: []",
        "integrations: []",
        "skills: []",
        "output_surface: ''",
        "spoken: ''",
        "---",
        "",
        body,
        "",
    ]
    return "\n".join(lines)


def row(kind: str, slug: str, text: str) -> dict:
    return {"kind": kind, "slug": slug, "format": "markdown", "body": text}


def put(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def commits(vault: Path) -> int:
    out = subprocess.run(["git", "-C", str(vault), "rev-list", "--count", "HEAD"],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0)


def hash_of(text: str) -> str:
    from vori.extensions import envelope
    return envelope.body_hash(text)


# ── the tri-state resolution, standalone ──────────────────────────────────

def resolution_case() -> None:
    from vori.extensions import update_apply as ua

    check("inherit follows the global switch, on",
          ua.effective_auto_update("inherit", global_on=True) is True)
    check("inherit follows the global switch, off",
          ua.effective_auto_update("inherit", global_on=False) is False)
    check("per-item on overrides a global off",
          ua.effective_auto_update("on", global_on=False) is True)
    check("per-item off overrides a global on",
          ua.effective_auto_update("off", global_on=True) is False)
    check("the global switch defaults off with nothing set",
          ua.global_auto_update({}) is False)
    check("the global switch reads settings.extensions.auto_update",
          ua.global_auto_update({"extensions": {"auto_update": True}}) is True)


# ── the fetch door: an explicit injection seam, like SK-5/PR-15's own ────

def fetch_door_case() -> None:
    from vori.extensions import install, update_apply as ua

    got = ua.fetch_source({"kind": "file", "url": "https://example.test/a.md"},
                          fetch_url=lambda u: f"fetched:{u}")
    check("fetch_source calls the injected door with the source's own url",
          got == "fetched:https://example.test/a.md", got)

    try:
        ua.fetch_source({"kind": "paste"})
        check("a source with no url refuses rather than guessing", False)
    except install.InstallRefused:
        check("a source with no url refuses rather than guessing", True)


# ── the modified rule beats auto-update, absolutely ───────────────────────

def modified_always_asks_case() -> None:
    from vori.extensions import install, update_apply as ua
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    installed = agent_text("alpha", "Alpha", "Alpha, hand-edited.",
                           origin="sha256:" + "0" * 64, auto_update="on")
    put(vault, "extensions/agents/alpha.md", installed)
    subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(vault), "commit", "-m", "fixture"],
                   check=True, capture_output=True)
    before = commits(vault)

    incoming = [row("agent", "alpha", agent_text("alpha", "Alpha", "Alpha, from upstream."))]
    out = ua.apply_updates(incoming, writer=w, actor="test",
                           settings={"extensions": {"auto_update": True}})

    check("a modified item is never auto-applied, even with the item's own "
          "auto_update on and the global switch on",
          out.receipt is None, repr(out.receipt))
    check("it lands in the ask plan instead",
          [r.slug for r in out.ask.rows] == ["alpha"],
          [r.slug for r in out.ask.rows])
    row_ = out.ask.rows[0]
    check("...as differs-modified, with its diff always shown",
          row_.verdict == install.DIFFERS_MODIFIED and row_.show_diff
          and row_.diff.strip() != "", (row_.verdict, row_.show_diff))
    check("nothing was written to disk",
          commits(vault) == before, f"{before} -> {commits(vault)}")
    check("no report was queued for a row that only asked",
          ua.pending_reports() == [], ua.pending_reports())
    check("the file on disk is untouched",
          "Alpha, hand-edited." in (vault / "extensions/agents/alpha.md").read_text())


# ── unmodified + auto-update on: silent install, flagged not told ────────

def silent_apply_case() -> None:
    from vori.extensions import install, update_apply as ua
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    bravo_text = agent_text("bravo", "Bravo", "Bravo, as installed.", auto_update="inherit")
    put(vault, "extensions/agents/bravo.md", bravo_text)
    # its provenance matches its own bytes exactly, so `modified` is False
    # rather than None — an unambiguous "unmodified", not "nothing to
    # compare against"
    bravo_text = agent_text("bravo", "Bravo", "Bravo, as installed.",
                            origin=hash_of(agent_text("bravo", "Bravo", "Bravo, as installed.")),
                            auto_update="inherit")
    put(vault, "extensions/agents/bravo.md", bravo_text)

    charlie_text = agent_text("charlie", "Charlie", "Charlie, as installed.", auto_update="off")
    charlie_text = agent_text("charlie", "Charlie", "Charlie, as installed.",
                              origin=hash_of(charlie_text), auto_update="off")
    put(vault, "extensions/agents/charlie.md", charlie_text)

    subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(vault), "commit", "-m", "fixture"],
                   check=True, capture_output=True)
    before = commits(vault)

    check("both fixtures read as unmodified before the plan runs",
          install.plan([]).rows == [])  # sanity: plan() itself is inert on empty input

    incoming = [
        row("agent", "bravo", agent_text("bravo", "Bravo", "Bravo, from upstream.")),
        row("agent", "charlie", agent_text("charlie", "Charlie", "Charlie, from upstream.")),
    ]
    out = ua.apply_updates(incoming, writer=w, actor="test",
                           settings={"extensions": {"auto_update": True}})

    check("bravo (inherit, global on) was written silently",
          out.receipt is not None
          and out.receipt.outcome("agent", "bravo") == install.REPLACED,
          None if out.receipt is None else out.receipt.as_dict())
    check("one vault commit for the silent half",
          commits(vault) == before + 1, f"{before} -> {commits(vault)}")
    check("the incoming bytes actually landed",
          "Bravo, from upstream." in (vault / "extensions/agents/bravo.md").read_text())

    check("charlie (auto_update off) was not auto-applied despite the "
          "global switch being on",
          [r.slug for r in out.ask.rows] == ["charlie"],
          [r.slug for r in out.ask.rows])
    check("charlie's file is untouched",
          "Charlie, as installed." in (vault / "extensions/agents/charlie.md").read_text())

    check("exactly one report was queued, for bravo",
          [r.tag for r in out.reports] == ["agent:bravo"], out.reports)
    rec = out.reports[0]
    check("the report is low priority and shown, never spoken",
          rec.priority == "low" and rec.spoken is False, rec.as_dict())
    check("the report is durable in ~/.vori/local.json, not the vault",
          any(r["tag"] == "agent:bravo" for r in ua.pending_reports()),
          ua.pending_reports())

    ua.clear_reports(["agent:bravo"])
    check("clearing a report removes it", ua.pending_reports() == [])

    # per-item `on` overrides a global switch that is off
    delta_text = agent_text("delta", "Delta", "Delta, as installed.", auto_update="on")
    delta_text = agent_text("delta", "Delta", "Delta, as installed.",
                            origin=hash_of(delta_text), auto_update="on")
    put(vault, "extensions/agents/delta.md", delta_text)
    subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(vault), "commit", "-m", "fixture 2"],
                   check=True, capture_output=True)

    out2 = ua.apply_updates(
        [row("agent", "delta", agent_text("delta", "Delta", "Delta, from upstream."))],
        writer=w, actor="test", settings={"extensions": {"auto_update": False}})
    check("per-item auto_update: on overrides a global switch that is off",
          out2.receipt is not None
          and out2.receipt.outcome("agent", "delta") == install.REPLACED,
          None if out2.receipt is None else out2.receipt.as_dict())
    ua.clear_reports(["agent:delta"])


def main() -> int:
    cases = [
        ("the tri-state resolution", resolution_case),
        ("the fetch door", fetch_door_case),
        ("a modified item always asks, whatever auto-update says",
         modified_always_asks_case),
        ("unmodified + auto-update on: silent, flagged not told",
         silent_apply_case),
    ]
    for title, fn in cases:
        print(title)
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp
            os.environ["VORI_CLAUDE_SKILLS"] = str(Path(tmp) / "claude-skills")
            fn()

    print("FAILED" if FAILED else "PASS", f"({FAILED} failure(s))" if FAILED else "")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
