"""The Vocabulary area module (Extensions design §4.2, implementation task
47 `vocabdef`).

A vocabulary entry is `extensions/vocabulary/<slug>.yaml`: the common
envelope (task 1) plus the fields the design names beyond it —

| field | what it is |
|---|---|
| `written` | the canonical spelling |
| `spoken` | a respelling for the synthesiser (`"vor-ee"`) |
| `hear` | the mis-transcriptions the recogniser actually produces |
| `bias` | relative strength for the transcriber prompt (a number, default 1.0) |
| `priority` | ordering under the prompt's character budget (default 5) |
| `note` | free prose |

A `.yaml` item has no body, the same discipline `surfaces.py` follows.

**This module owns the entry itself — CRUD, validation, seeding, the shared
index and façade registrations.** What an entry actually *does* is two
other tasks': rendering it into the transcriber's `initial_prompt` and
firing its correction map (`vocabinbound`, task 48), and substituting
`spoken` at synthesis time (`vocaboutbound`, task 49). This module is read,
never imported, by both.
**Two validations are the design's, not a user's** (VO-8), because a
correction map silently rewrites what they said:
- an alias in `hear` shorter than `MIN_ALIAS_LEN` characters is **refused**
  outright — too much of English collides below that length, so `create`/
  `update` raise before anything is written.
- an alias that is a common English word gets the **warn-never-block**
  treatment: it is written anyway (the user's choice wins), and every read of the
  entry carries a fresh `warnings` line so the screen can show the
  triangle and the offer to narrow it. Warnings are computed, never stored
  — the same discipline `surfaces.py` uses for `problems`/`phone_fit`.

The common-word list (`_COMMON_ENGLISH_WORDS`) is a curated few hundred
entries, not a dictionary lookup — VO-6 says outright that the whole
feature is a bias, not a guarantee, and this check inherits that: good
enough to catch the obvious case, never a promise of completeness.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from ..storage.schema import utcnow
from . import envelope
from . import index as ext_index
from . import last_used
from . import REQUIRED_ROW_KEYS, register_area

KIND = "vocab"

#: VO-8: too much of English collides below this length.
MIN_ALIAS_LEN = 4

#: What an area-only field defaults to when a fixture or a partial patch
#: omits it — used to fill out a row for `list()`/`get()`, never to decide
#: what a create/update actually persists.
_AREA_DEFAULTS: dict[str, Any] = {
    "written": "", "spoken": "", "hear": [], "bias": 1.0, "priority": 5,
    "note": "",
}

#: A curated few hundred common English words (VO-8's "common English
#: word" check). Deliberately not a system dictionary lookup: this ships
#: with vori and must behave the same on every machine, dictionary
#: installed or not, and the feature it guards is itself a bias rather
#: than a guarantee (VO-6) — this list only needs to be good enough to
#: catch the obvious case.
_COMMON_ENGLISH_WORDS: frozenset[str] = frozenset({
    "this", "that", "with", "from", "they", "have", "more", "will", "your",
    "when", "what", "were", "there", "their", "would", "about", "which",
    "other", "into", "than", "then", "them", "some", "could", "time",
    "very", "even", "back", "good", "much", "only", "over", "think",
    "also", "after", "first", "well", "work", "such", "make", "most",
    "know", "take", "year", "come", "give", "most", "day", "part", "made",
    "live", "where", "before", "must", "right", "because", "does", "each",
    "just", "those", "people", "world", "still", "house", "night",
    "being", "both", "life", "water", "place", "thing", "without",
    "again", "small", "found", "thought", "went", "sound", "below", "saw",
    "something", "animal", "point", "mother", "father", "area", "along",
    "keep", "food", "always", "help", "next", "follow", "want", "show",
    "kind", "need", "near", "city", "tree", "cross", "farm", "hard",
    "hold", "side", "plant", "class", "west", "past", "later", "letter",
    "mile", "river", "form", "three", "head", "stand", "page", "should",
    "country", "study", "learn", "cover", "four", "between", "state",
    "never", "last", "door", "sure", "become", "ship", "across", "today",
    "during", "short", "better", "best", "however", "hours", "black",
    "product", "happen", "knew", "several", "given", "land", "different",
    "home", "move", "try", "hand", "picture", "change", "play", "spell",
    "air", "away", "high", "every", "add", "school", "grow", "america",
    "answer", "table", "chair", "value", "field", "record", "database",
    "server", "client", "system", "network", "engine", "search", "cloud",
    "voice", "audio", "video", "photo", "camera", "music", "movie",
    "phone", "email", "message", "chat", "team", "group", "user", "admin",
    "login", "account", "profile", "setting", "option", "feature",
    "update", "version", "release", "build", "code", "script", "file",
    "folder", "document", "report", "chart", "graph", "data", "text",
    "image", "icon", "button", "menu", "screen", "window", "site", "link",
    "domain", "host", "port", "route", "path", "token", "secret",
    "password", "session", "cookie", "cache", "memory", "storage", "disk",
    "drive", "backup", "restore", "sync", "export", "import", "upload",
    "download", "share", "invite", "friend", "contact", "calendar",
    "event", "meeting", "call", "note", "task", "project", "plan", "goal",
    "target", "budget", "cost", "price", "sale", "order", "cart", "shop",
    "store", "market", "brand", "company", "business", "office", "staff",
    "boss", "worker", "customer", "partner", "vendor", "supplier",
    "book", "story", "fact", "month", "right", "reason", "morning",
    "level", "member", "power", "hour", "game", "line", "president",
    "child", "world", "week", "case", "week", "issue", "side", "law",
    "car", "art", "war", "party", "result", "history", "moment", "guy",
    "force", "education", "job", "word", "friend", "father", "money",
    "true", "false", "open", "close", "start", "stop", "pause", "resume",
})


# ── where the bytes live ─────────────────────────────────────────────────

def _dir() -> Path:
    return storage_paths.vault() / "extensions" / "vocabulary"


def _rel_path(slug: str) -> str:
    return f"extensions/vocabulary/{slug}.yaml"


def _abs_path(slug: str) -> Path:
    return storage_paths.vault() / _rel_path(slug)


def _files() -> list[Path]:
    d = _dir()
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.yaml") if p.is_file())


def _mtime(path: Path) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _read_raw(slug: str) -> dict[str, Any] | None:
    p = _abs_path(slug)
    if not p.is_file():
        return None
    try:
        env, _body = envelope.read(p)
    except (envelope.EnvelopeRefused, OSError):
        return None
    return env


# ── the warn-never-block check (VO-8) ───────────────────────────────────

def alias_warnings(hear: Any) -> list[str]:
    """`hear` → the common-English-word warnings for it. Never blocks —
    the length refusal lives in `_validate_area_fields`, which runs at
    write time; this runs both there (to decide what to say alongside a
    successful write) and on every read, so a warning is never stale."""
    if not isinstance(hear, list):
        return []
    out: list[str] = []
    for alias in hear:
        if not isinstance(alias, str):
            continue
        a = alias.strip().lower()
        if a and a in _COMMON_ENGLISH_WORDS:
            out.append(
                f"{alias!r} is a common English word — every time it is "
                f"heard it will be corrected, not just when it means this "
                f"entry. Consider narrowing it.")
    return out


# ── reading ──────────────────────────────────────────────────────────────

def _row(env: dict[str, Any], path: Path) -> dict[str, Any]:
    """One vocabulary entry as every screen and the shared index read it:
    the full envelope and the derived facts (§2.2, §2.9)."""
    row = dict(env)
    row["kind"] = KIND
    row.setdefault("enabled", True)
    row.setdefault("system", False)
    row.setdefault("products", [])
    row.setdefault("source", None)
    row.setdefault("auto_update", "inherit")
    row.setdefault("use_when", "")
    row["modified"] = envelope.is_modified(env, "")
    row["update_available"] = False  # no update machinery yet (task 44+)
    row["updated_at"] = _mtime(path)
    row["last_used_at"] = last_used.get(KIND, str(row.get("slug") or ""))
    for field, default in _AREA_DEFAULTS.items():
        row.setdefault(field, list(default) if isinstance(default, list) else default)
    row["warnings"] = alias_warnings(row.get("hear"))
    return row


def list_vocab() -> list[dict[str, Any]]:
    """Every vocabulary entry on disk, in slug order. A file that fails to
    read is skipped rather than taking the whole list down."""
    out: list[dict[str, Any]] = []
    for p in _files():
        try:
            env, _body = envelope.read(p)
        except (envelope.EnvelopeRefused, OSError):
            continue
        out.append(_row(env, p))
    return out


def get_vocab(slug: str) -> dict[str, Any] | None:
    env = _read_raw(slug)
    if env is None:
        return None
    return _row(env, _abs_path(slug))


# ── validation ───────────────────────────────────────────────────────────

def _validate_area_fields(env: dict[str, Any]) -> list[str]:
    """Area-specific problems that block the write. The common-word check
    is deliberately absent here — it is a warning, never a problem (VO-8)."""
    problems: list[str] = []

    for field in ("written", "spoken"):
        val = env.get(field, "")
        if not isinstance(val, str) or not val.strip():
            problems.append(f"{field}: required")

    hear = env.get("hear", [])
    if not isinstance(hear, list) or not all(isinstance(h, str) for h in hear):
        problems.append("hear: must be a list of text aliases")
    else:
        for alias in hear:
            a = alias.strip()
            if not a:
                problems.append("hear: an alias cannot be empty")
            elif len(a) < MIN_ALIAS_LEN:
                problems.append(
                    f"hear: {alias!r} is only {len(a)} characters — an "
                    f"alias needs at least {MIN_ALIAS_LEN}, too much of "
                    f"English collides below that")

    bias = env.get("bias", 1.0)
    if isinstance(bias, bool) or not isinstance(bias, (int, float)):
        problems.append("bias: must be a number")
    elif bias <= 0:
        problems.append("bias: must be greater than zero")

    priority = env.get("priority", 5)
    if isinstance(priority, bool) or not isinstance(priority, int):
        problems.append("priority: must be a whole number")

    note = env.get("note", "")
    if not isinstance(note, str):
        problems.append("note: must be text")

    return problems


def _stamped(env: dict[str, Any], *, created: str | None) -> dict[str, Any]:
    out = dict(env)
    out["schema_version"] = envelope.EXT_SCHEMA
    now = utcnow()
    out["created"] = created or now
    out["updated"] = now
    return out


# ── CRUD (`ext vocab add|edit|remove|list`) ─────────────────────────────

def create_vocab(fields: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """`fields`: `written` (required), `spoken`, `hear`, `bias`, `priority`,
    `note`, `name` (defaults to `written`), `use_when`, `slug` (optional —
    derived from `name`/`written` when absent), `enabled`, `system`,
    `products`. Returns the created row, `warnings` included — a common-word
    alias never blocks the write (VO-8)."""
    written = str(fields.get("written") or "").strip()
    name = str(fields.get("name") or written).strip()
    if not name:
        raise HandlerError("invalid", "written: required")

    slug = fields.get("slug") or ""
    existing_slugs = {str(r.get("slug")) for r in list_vocab()}
    if slug:
        if not envelope.SLUG_RE.match(slug):
            raise HandlerError(
                "invalid",
                f"slug: {slug!r} must be lowercase letters, digits and "
                f"hyphens, at most {envelope.SLUG_MAX} characters")
        if slug in existing_slugs:
            raise HandlerError(
                "conflict", f"a vocabulary entry slugged {slug!r} already exists")
    else:
        slug = envelope.new_slug(name, existing_slugs)

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": name,
        "use_when": str(fields.get("use_when") or ""),
        "enabled": bool(fields.get("enabled", True)),
        "system": bool(fields.get("system", False)),
        "products": list(fields.get("products") or []),
        "written": written,
        "spoken": str(fields.get("spoken") or ""),
        "hear": list(fields.get("hear") or []),
        "bias": fields.get("bias", 1.0),
        "priority": fields.get("priority", 5),
        "note": str(fields.get("note") or ""),
    }

    area_problems = _validate_area_fields(env)
    stamped = _stamped(env, created=None)
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="vocab: add", summary=f"vocab: add {slug}")
    row = get_vocab(slug)
    assert row is not None
    return row


def update_vocab(slug: str, patch: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """Merges `patch` over the stored envelope. `slug` in the patch is
    always refused — it is the item's identity, encoded in the path."""
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no vocab:{slug}")

    if "slug" in patch and str(patch["slug"]) != slug:
        raise HandlerError(
            "invalid", "slug: cannot be changed once created — it is the "
            "item's identity")

    new_env = dict(env)
    for key, value in patch.items():
        if key in ("slug", "kind", "schema_version", "created", "updated"):
            continue
        new_env[key] = value

    if "name" in patch or "written" in patch:
        new_name = str(new_env.get("name") or new_env.get("written") or "").strip()
        if not new_name:
            raise HandlerError("invalid", "written: required")
        new_env["name"] = new_name

    area_problems = _validate_area_fields(new_env)
    stamped = _stamped(new_env, created=env.get("created"))
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="vocab: edit", summary=f"vocab: edit {slug}")
    row = get_vocab(slug)
    assert row is not None
    return row


def delete_vocab(slug: str, *, writer, actor: str) -> None:
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no vocab:{slug}")
    writer.write_sync([(_rel_path(slug), None)], actor=actor,
                      reason="vocab: remove", summary=f"vocab: remove {slug}")
    last_used.clear(KIND, slug)


# ── seeding: the vori worked example (VO-5) ─────────────────────────────

def ensure_vori_example(vault_path: Path | None = None) -> list[str]:
    """Write `extensions/vocabulary/vori.yaml` if no vocabulary entry with
    that slug exists yet, and return the vault paths written (`[]` when it
    was already there). Called from `vault.create()` (§6.2's first run),
    the same shape `agents.ensure_system_agents` already takes — this
    module owns the fields, `vori/storage/vault.py` owns the commit.

    The aliases are not invented (VO-5): they are spellings `vori/wake.py`
    records the recogniser really producing. `source` is stamped `vori` so
    a later hand-edit reads as `modified` rather than as nothing (§2.2.2's
    three-valued rule).
    """
    root = vault_path or storage_paths.vault()
    slug = "vori"
    rel = _rel_path(slug)
    path = root / rel
    if path.exists():
        return []

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": "vori",
        "use_when": "",
        "enabled": True,
        "system": False,
        "products": [],
        "written": "vori",
        "spoken": "vor-ee",
        "hear": ["vory", "vorey", "wori", "warri", "vari"],
        "bias": 1.0,
        "priority": 5,
        "note": "Whisper has never heard the word — this is the worked "
                "example every fresh vault ships with. Add your own "
                "product's words the same way.",
    }
    problems = _validate_area_fields(env)
    if problems:
        raise HandlerError("invalid", "; ".join(problems))
    stamped = _stamped(env, created=None)
    stamped["source"] = {
        "kind": "vori",
        "origin_hash": envelope.hash_pair(stamped, ""),
        "origin_schema": envelope.EXT_SCHEMA,
        "installed_at": stamped["updated"],
    }
    problems = envelope.validate_common(stamped)
    if problems:
        raise HandlerError("invalid", "; ".join(problems))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(envelope.render(stamped, "", "yaml"), encoding="utf-8")
    return [rel]


# ── registration: task 5's index, task 4's façade ───────────────────────

def rows() -> list[dict[str, Any]]:
    """`ext_index.register_kind`'s callback. `vocab` is in `NOT_IN_BLOCK`
    (`index.py` — vocabulary is an ASR layer, not something to route to,
    §4.2), so these rows never render into `EXTENSIONS_MODE`; they still
    back `ext list --kind vocab` and the landing page's count."""
    return list_vocab()


def _facade_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k) for k in REQUIRED_ROW_KEYS}
    out["written"] = row.get("written", "")
    out["spoken"] = row.get("spoken", "")
    out["hear"] = list(row.get("hear") or [])
    out["bias"] = row.get("bias", 1.0)
    out["priority"] = row.get("priority", 5)
    out["note"] = row.get("note", "")
    out["warnings"] = row.get("warnings", [])
    return out


def view() -> dict[str, Any]:
    """The façade's `view()` contribution (task 4): `extensions.vocabulary`
    is a dict, not a list (`{entries, in_prompt, budget_chars, used_chars,
    dropped}` — `vori/state/schema.py:284`), because one thing renders the
    whole prompt, not one thing per entry. This module owns `entries`; the
    other four come from the transcriber bias renderer (`vocab_inbound`,
    task 48), which is the one place that knows the budget and the active
    product's scope. Read through a guarded import and zeroed on any
    failure — the slice is always the right shape, so the screen never has
    to guard a field."""
    entries = [_facade_row(r) for r in list_vocab()]
    budget: dict[str, Any] = {"in_prompt": [], "budget_chars": 0,
                              "used_chars": 0, "dropped": []}
    try:
        from . import vocab_inbound

        eff = vocab_inbound.effective()
        budget = {"in_prompt": eff["included"],
                  "budget_chars": eff["budget_chars"],
                  "used_chars": eff["used_chars"],
                  "dropped": eff["dropped"]}
    except Exception:
        pass
    return {"extensions": {"vocabulary": {"entries": entries, **budget}}}


def register() -> None:
    """Wire this area into the shared index and the façade. Not called at
    import — a module importing `vocab` for its CRUD functions (a test,
    say) must not have a side effect on either shared registry.
    """
    ext_index.register_kind(
        KIND, rows, actions=("add", "edit", "remove", "list"))
    register_area("vocabulary", view)
