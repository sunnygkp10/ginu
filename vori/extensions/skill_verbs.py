"""Skills lifecycle verbs (Extensions design §3.2.3, implementation task 17
`skillverbs`), built on task 15's store (`vori/extensions/skills.py`) and
task 16's CLI adapter (`vori/extensions/adapters/claude_skills.py`).

`ext skill create|edit|delete|enable|disable|list|show` are thin doors onto
`Skills` — that CRUD, and the sync out to the CLI, are already built and
already tested (`skilldef`, `skillsync`). This module adds the four things
that are not plain CRUD:

**Install** (SK-5) has three doors — pasted markdown, a URL vori fetches, a
file or directory — and one shape: the source's own frontmatter and body
travel through byte-for-byte, exactly the way `skills.py`'s `render()`
already treats third-party passthrough on an edit. The only thing this
module ever writes fresh is `name` (when the source did not give one) and
`description` (SK-13: a source with no use-when is never saved with one
silently). Handed a source with no use-when, `install()` does not write —
it hands back a proposal (`status: "proposed"`, a heuristic
`proposed_use_when`) for whoever is driving to show and accept or edit;
calling `install()` again with `use_when=` set is the acceptance and is
what actually commits.

**Export** (SK-14) is the native form of the directory — `SKILL.md` without
vori's `vori:` block, via `claude_skills.native_text()`, the exact bytes
the CLI itself already reads — zipped with every resource file beside it
when there are any, plain markdown when there are none. A lone `SKILL.md`
whose scripts are silently missing is a broken export that reports success;
this module never produces one.

**Scan and adopt** (decision 11 — list, read, adopt, never edit in place).
`scan()` walks `<root>/.claude/skills/*/SKILL.md` under whatever roots it
is given — ordinarily `Work.artifact_paths()`'s values, though this module
takes them as a plain argument rather than importing `Work` itself, so a
test never has to construct one — and only ever reads. `adopt()` copies one
found skill's `SKILL.md` and every resource file beside it into the vault,
verbatim, under a fresh `vori:` envelope; the source directory is read and
never written, not even to fix it up afterwards. From there it is an
ordinary managed skill: `skills.py`'s CRUD, `claude_skills.py`'s sync to
the CLI, all of it.
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterable

from ..storage.schema import utcnow
from . import envelope
from . import index as ext_index
from . import skills as skills_area
from .adapters import claude_skills
from .skills import Skills, SkillRefused

__all__ = ["SkillVerbs", "SkillRefused"]

_HEADING_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)


def _split_source(text: str) -> tuple[list[str], dict[str, str], dict[str, Any], str]:
    """Pasted/fetched/read text → (order, raw, native, body) — the same
    three-way shape `skills.py`'s own parser produces, so a source that
    already carries a frontmatter fence round-trips its keys byte-for-byte
    the same way an ordinary edit does. A source with no fence at all (a
    bare paste, SK-5's "eventually it's a markdown, figure it out") has no
    native keys to preserve — its entire text is the body."""
    if text.startswith("---\n"):
        parsed = skills_area.parse(text)
        return parsed.order, parsed.raw, dict(parsed.native), parsed.body
    return [], {}, {}, text


def _title_from_body(body: str) -> str | None:
    m = _HEADING_RE.search(body)
    return m.group(1).strip() or None if m else None


def _propose_use_when(name: str, body: str) -> str:
    """A heuristic first draft for SK-13's proposal — the first non-empty,
    non-heading line of the body (the heading is already the name; reusing
    it as the use-when too would say nothing new). Whoever is driving
    install (voice, or a screen) shows this and either accepts or edits
    it; this module never writes it unless it comes back through
    `use_when=`."""
    for line in body.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped[:envelope.USE_WHEN_MAX]
    return f"Use for {name}."[:envelope.USE_WHEN_MAX]


def _http_get(url: str) -> str:
    """The default URL door. Callers that need to avoid a real network
    call in a test inject `fetch_url=` on `SkillVerbs` instead of patching
    this."""
    import urllib.request

    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 — an explicit fetch door, SK-5
        return resp.read().decode("utf-8")


class SkillVerbs:
    """The `ext skill …` surface. Wraps one `Skills` store; never talks to
    the CLI-visible copy directly — that sync is `claude_skills.py`'s job,
    already wired onto the store's `VaultWriter` as a post-commit hook, and
    runs the same way no matter which verb here made the write.
    """

    def __init__(self, *, store: Skills,
                 fetch_url: Callable[[str], str] | None = None):
        self.store = store
        self._fetch_url = fetch_url or _http_get

    # ── plain CRUD doors — thin, `skills.py` already does the work ────────

    def create(self, **kwargs) -> tuple[bool, str]:
        return self.store.create(**kwargs)

    def edit(self, slug: str, **kwargs) -> tuple[bool, str]:
        return self.store.update(slug, **kwargs)

    def delete(self, slug: str, *, actor: str = "user") -> tuple[bool, str]:
        return self.store.delete(slug, actor=actor)

    def enable(self, slug: str, *, actor: str = "user") -> tuple[bool, str]:
        return self.store.enable(slug, actor=actor)

    def disable(self, slug: str, *, actor: str = "user") -> tuple[bool, str]:
        return self.store.disable(slug, actor=actor)

    def list(self) -> list[dict[str, Any]]:
        return self.store.rows()

    def show(self, slug: str) -> dict[str, Any] | None:
        parsed = self.store.get(slug)
        if parsed is None:
            return None
        return {
            "slug": slug,
            "name": parsed.vori.get("name") or parsed.native.get("name") or slug,
            "use_when": str(parsed.native.get("description") or ""),
            "enabled": parsed.vori.get("enabled", True),
            "body": parsed.body,
            "native": dict(parsed.native),
            "vori": dict(parsed.vori),
        }

    # ── install — the three doors, SK-5/SK-13 ──────────────────────────────

    def install(self, *, text: str | None = None, url: str | None = None,
                path: str | Path | None = None,
                use_when: str | None = None,
                products: list[str] | None = None,
                enabled: bool = True,
                actor: str = "user") -> dict[str, Any]:
        """One of `text=`, `url=`, or `path=` names the source. Returns
        `{"status": "installed", "slug", "name"}` once written, or
        `{"status": "proposed", "name", "proposed_use_when"}` — nothing
        written yet — when the source has no use-when and `use_when=` was
        not given; call again with `use_when=` set (the accepted or edited
        proposal) to finish.
        """
        given = [s for s in (text, url, path) if s is not None]
        if len(given) != 1:
            raise ValueError("install needs exactly one of text=, url=, or path=")

        resources: dict[str, str] = {}
        source_meta: dict[str, Any] | None = None
        if text is not None:
            source_text = text
        elif url is not None:
            source_text = self._fetch_url(url)
            source_meta = {"kind": "file", "url": url}
        else:
            p = Path(path)
            if p.is_dir():
                skill_file = p / "SKILL.md"
                if not skill_file.is_file():
                    raise ValueError(f"{p} has no SKILL.md")
                source_text = skill_file.read_text(encoding="utf-8")
                resources = {
                    str(r.relative_to(p)): r.read_text(encoding="utf-8")
                    for r in sorted(p.rglob("*"))
                    if r.is_file() and r != skill_file
                }
            else:
                source_text = p.read_text(encoding="utf-8")
            source_meta = {"kind": "file", "url": str(p)}

        order, raw, native, body = _split_source(source_text)
        name = native.get("name") or _title_from_body(body) or "untitled-skill"
        existing_use_when = native.get("description")
        has_use_when = isinstance(existing_use_when, str) and existing_use_when.strip()

        if not has_use_when and use_when is None:
            return {
                "status": "proposed",
                "name": name,
                "proposed_use_when": _propose_use_when(name, body),
            }

        native_updates: dict[str, Any] = {}
        if "name" not in native:
            native_updates["name"] = name
        if not has_use_when:
            native_updates["description"] = (use_when or "").strip()

        return self._write_new(
            order=order, raw=raw, native=native, native_updates=native_updates,
            body=body, resources=resources, name=name, products=products,
            enabled=enabled, source=source_meta, actor=actor, reason="skill-install")

    # ── export — SK-6/SK-14 ─────────────────────────────────────────────────

    def export(self, slug: str) -> tuple[str, bytes] | None:
        """`(filename, bytes)` — `<slug>.md` when the skill has no resource
        files beside `SKILL.md`, `<slug>.zip` of the whole directory when it
        does. `None` when there is no such skill. Always the *native* form
        (`claude_skills.native_text`, no `vori:` block) — an export hands the
        other machine exactly what the CLI itself reads, nothing of vori's
        own bookkeeping.
        """
        parsed = self.store.get(slug)
        if parsed is None:
            return None
        native_bytes = claude_skills.native_text(parsed).encode("utf-8")
        skill_path = ext_index.path_for(skills_area.KIND, slug)
        base = skill_path.parent
        resources = [p for p in sorted(base.rglob("*"))
                     if p.is_file() and p != skill_path]
        if not resources:
            return f"{slug}.md", native_bytes
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f"{slug}/SKILL.md", native_bytes)
            for p in resources:
                zf.writestr(f"{slug}/{p.relative_to(base)}", p.read_bytes())
        return f"{slug}.zip", buf.getvalue()

    # ── scan / adopt — decision 11 ──────────────────────────────────────────

    def scan(self, roots: Iterable[str | Path]) -> list[dict[str, Any]]:
        """Every `<root>/.claude/skills/*/SKILL.md` under the given roots —
        ordinarily `Work.artifact_paths()`'s values, passed in by the
        caller rather than looked up here. Reads only; never writes to a
        found skill, never touches the vault."""
        found: list[dict[str, Any]] = []
        for root in roots:
            skills_dir = Path(root) / ".claude" / "skills"
            if not skills_dir.is_dir():
                continue
            for skill_file in sorted(skills_dir.glob("*/SKILL.md")):
                try:
                    parsed = skills_area.parse(skill_file.read_text(encoding="utf-8"))
                except ValueError:
                    continue  # unreadable — skipped, not fatal to the scan
                slug = skill_file.parent.name
                found.append({
                    "repo": str(root),
                    "path": str(skill_file.parent),
                    "slug": slug,
                    "name": parsed.native.get("name") or slug,
                    "use_when": str(parsed.native.get("description") or ""),
                })
        return found

    def adopt(self, *, repo: str | Path, slug: str,
              actor: str = "user") -> tuple[bool, str]:
        """Copy one skill `scan()` found — `<repo>/.claude/skills/<slug>/`
        — into the managed vault store, verbatim, under a fresh envelope.
        The source directory is read and nothing else; from here on the
        vault copy is the one that changes, never this one."""
        src_dir = Path(repo) / ".claude" / "skills" / slug
        src_file = src_dir / "SKILL.md"
        if not src_file.is_file():
            return False, f"no skill {slug!r} found under {src_dir}"

        text = src_file.read_text(encoding="utf-8")
        resources = {
            str(r.relative_to(src_dir)): r.read_text(encoding="utf-8")
            for r in sorted(src_dir.rglob("*"))
            if r.is_file() and r != src_file
        }
        order, raw, native, body = _split_source(text)
        name = native.get("name") or slug

        result = self._write_new(
            order=order, raw=raw, native=native, native_updates={},
            body=body, resources=resources, name=name, products=None,
            enabled=True, source={"kind": "repo", "url": str(src_dir)},
            actor=actor, reason="skill-adopt")
        return True, result["slug"]

    # ── shared write path ────────────────────────────────────────────────

    def _write_new(self, *, order: list[str], raw: dict[str, str],
                    native: dict[str, Any], native_updates: dict[str, Any],
                    body: str, resources: dict[str, str], name: str,
                    products: list[str] | None, enabled: bool,
                    source: dict[str, Any] | None, actor: str,
                    reason: str) -> dict[str, Any]:
        slug = envelope.new_slug(name, self.store.list_slugs())
        now = utcnow()
        vori = {
            "schema_version": envelope.EXT_SCHEMA, "kind": skills_area.KIND,
            "slug": slug, "name": name, "enabled": enabled, "system": False,
            "products": list(products or []), "source": source,
            "auto_update": "inherit", "created": now, "updated": now,
        }
        merged_native = dict(native)
        merged_native.update(native_updates)
        problems = skills_area.validate(merged_native, vori)
        if problems:
            raise SkillRefused(problems)

        text = skills_area.render(order=order, raw=raw,
                                  native_updates=native_updates, vori=vori, body=body)
        rel_dir = f"extensions/skills/{slug}"
        items = [(f"{rel_dir}/SKILL.md", text)]
        items += [(f"{rel_dir}/{rel}", content) for rel, content in resources.items()]
        verb = reason.replace("skill-", "")
        self.store.writer.write_sync(
            items, actor=actor, reason=reason, summary=f"{actor}: {verb} skill {slug}")
        return {"status": "installed", "slug": slug, "name": name}
