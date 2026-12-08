"""Surfaces lifecycle verbs and sample-data generation (Extensions design
§3.6.2, §3.6.7, implementation task 23 `surfaceverbs`), built on task 19's
store (`vori/extensions/surfaces.py`).

`ext surface create|edit|delete|enable|disable|list|show` are thin doors
onto `surfaces.py` — that CRUD, and the save-time check it already runs
(task 21), are built and tested (`surfacedef`). This module adds the two
things that are not plain CRUD:

**Sample generation** (SU-20, §3.6.7). *vori* writes `sample`, never the
caller: `create()` generates one from whatever `inputs` the surface is
given, and `edit()` regenerates it whenever the patch changes `inputs` —
"in the same conversational move that changed the schema," per the design,
because a schema and its sample are authored together. The sample is a
stored artifact, not a throwaway (§3.6.7): the live preview, the
mobile-fit check, and a later migration's before/after comparison all
render against it, so it has to actually satisfy the schema it came from —
every declared field gets a value of its declared type, and an `array`
gets more than one item so a repeat has something to repeat over.

**Export** (§2.6 rule 1, rule 2). "Surfaces have no resources" — no
directory, nothing beside the one file — so a single-item export is always
plain YAML: the envelope with `source`, `created` and `updated` stripped,
re-rendered through the same `envelope.render` the store writes with. Two
exports of an unmodified surface are byte-identical, because nothing about
the export depends on when it was run.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..state.registry import HandlerError
from . import envelope
from . import index as ext_index
from . import surfaces
from . import surfaces_host

__all__ = ["SurfaceVerbs", "generate_sample", "render_preview"]

KIND = surfaces.KIND

#: The same type vocabulary `surfaces_check._SAMPLE_TYPES` checks a sample
#: against, plus `surfaces_fill`'s extra map spellings — a value this
#: module generates is never a mismatch with the checks that read it back.
_LIST_TYPES: frozenset[str] = frozenset({"array", "list"})
_MAP_TYPES: frozenset[str] = frozenset({"object", "map", "dict", "record"})

#: How many items a generated array carries — enough that a `{% for %}`
#: actually repeats, without a preview scrolling forever.
_SAMPLE_LIST_LEN = 2


def _is_field_spec(spec: Mapping[str, Any]) -> bool:
    """Tells apart the two shapes `of` may take: a field spec on its own
    (an array of scalars or of arrays, `{"type": "string"}`) from a map of
    field name to spec (an array of objects, or an object's own shape,
    `{"title": {"type": "string"}}` — the fixture task 19's test uses). A
    declared field is never literally named `type`, which is what makes
    this check safe."""
    return isinstance(spec.get("type"), str) and bool(spec.get("type"))


def _sample_scalar(name: str, type_name: str) -> Any:
    label = name.replace("_", " ").replace("-", " ").strip() or "value"
    if type_name in ("number", "integer", "int"):
        return 42
    if type_name in ("boolean", "bool"):
        return True
    if type_name == "url":
        return "https://example.com"
    if type_name == "date":
        return "2026-01-15"
    return f"Example {label}"


def _sample_item(name: str, of: Any) -> Any:
    if isinstance(of, Mapping):
        return _sample_value(name, of) if _is_field_spec(of) else generate_sample(of)
    return _sample_scalar(name, "string")


def _sample_value(name: str, spec: Any) -> Any:
    if not isinstance(spec, Mapping):
        return ""
    type_name = str(spec.get("type") or "").strip().lower()
    if type_name in _LIST_TYPES:
        of = spec.get("of")
        return [_sample_item(name, of) for _ in range(_SAMPLE_LIST_LEN)]
    if type_name in _MAP_TYPES:
        of = spec.get("of")
        return generate_sample(of) if isinstance(of, Mapping) else {}
    return _sample_scalar(name, type_name)


def generate_sample(inputs: Any) -> dict[str, Any]:
    """A JSON value satisfying `inputs` (§3.6.7): every declared field
    present, typed the way it was declared, an array carrying more than
    one item. Not validated against `inputs` afterwards — this is where a
    surface's sample comes from, so it is written correct rather than
    checked (`surfaces_check.problems()` is what catches a *hand-broken*
    sample later; a freshly generated one is never that).

    A field with no usable type (already a save-time `invalid` elsewhere,
    task 19) gets `""` here rather than raising — `create`/`update` call
    this before their own validation runs, and the honest message about a
    missing type should come from there, not from a crash in between.
    """
    if not isinstance(inputs, Mapping):
        return {}
    return {name: _sample_value(name, spec) for name, spec in inputs.items()
             if isinstance(name, str) and name}


class SurfaceVerbs:
    """The `ext surface …` surface. Wraps the caller's `VaultWriter` —
    never owns one, the same convention `surfaces.py`'s own CRUD takes."""

    def __init__(self, *, writer):
        self.writer = writer

    # ── plain CRUD doors — thin, `surfaces.py` already does the work ──────

    def create(self, fields: dict[str, Any], *, actor: str = "user") -> dict[str, Any]:
        merged = dict(fields)
        merged["sample"] = generate_sample(merged.get("inputs") or {})
        return surfaces.create_surface(merged, writer=self.writer, actor=actor)

    def edit(self, slug: str, patch: dict[str, Any], *,
             actor: str = "user") -> dict[str, Any]:
        merged = dict(patch)
        if "inputs" in merged:
            merged["sample"] = generate_sample(merged["inputs"])
        return surfaces.update_surface(slug, merged, writer=self.writer, actor=actor)

    def delete(self, slug: str, *, actor: str = "user") -> None:
        surfaces.delete_surface(slug, writer=self.writer, actor=actor)

    def enable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return surfaces.update_surface(slug, {"enabled": True},
                                       writer=self.writer, actor=actor)

    def disable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return surfaces.update_surface(slug, {"enabled": False},
                                       writer=self.writer, actor=actor)

    def list(self) -> list[dict[str, Any]]:
        return surfaces.list_surfaces()

    def show(self, slug: str) -> dict[str, Any] | None:
        return surfaces.get_surface(slug)

    # ── export — §2.6 rule 1, rule 2 ───────────────────────────────────────

    def export(self, slug: str) -> tuple[str, bytes] | None:
        """`(f"{slug}.yaml", bytes)`, or `None` when there is no such
        surface. Always plain YAML — a surface has no resource files to
        zip (§2.6 rule 2) — and always the envelope with `source`,
        `created` and `updated` stripped (§2.6 rule 1), so exporting the
        same unmodified surface twice produces byte-identical output.
        """
        try:
            path = ext_index.path_for(KIND, slug)
        except ValueError:
            return None
        if not path.is_file():
            return None
        try:
            env, _body = envelope.read(path)
        except (envelope.EnvelopeRefused, OSError):
            return None
        stripped = {k: v for k, v in env.items()
                    if k not in ("source", "created", "updated")}
        text = envelope.render(stripped, "", "yaml")
        return f"{slug}.yaml", text.encode("utf-8")


# ── preview — the Surfaces UI's one render door (task 24 `surfaceui`) ────

def render_preview(*, slug: str = "", name: str = "",
                    inputs: dict[str, Any] | None = None, template: str = "",
                    styles: str = "",
                    data: dict[str, Any] | None = None) -> dict[str, Any]:
    """`{"component": {...}, "warning": str | None}` — the one preview door
    the Surfaces frontend renders through, for both the read-only detail
    screen (`slug` of an existing surface, its own stored `sample` unless
    `data` overrides it) and the designer (a draft that is not saved yet:
    `inputs`/`template`/`styles`, previewed with a freshly generated sample
    unless `data` overrides it). Always the same fill/document pipeline a
    real push takes (task 20/22) — never a client-side render, per the
    design's one-renderer rule.
    """
    if slug:
        row = surfaces.get_surface(slug)
        if row is None:
            raise HandlerError("not_found", f"no surface:{slug}")
        use_data = data if data is not None else (row.get("sample") or {})
        component, warning = surfaces_host.resolve(
            {"surface": slug, "data": use_data})
        return {"component": component, "warning": warning}

    draft_inputs = inputs or {}
    row = {"slug": "", "name": name or "draft", "inputs": draft_inputs,
           "template": template, "styles": styles}
    use_data = data if data is not None else generate_sample(draft_inputs)
    component, warning = surfaces_host.render_draft(row, use_data)
    return {"component": component, "warning": warning}


def register(reg) -> None:
    """`ext.surface_render` — the query the Surfaces detail screen and
    designer preview call. Lives here rather than a new call site because
    `vori/session.py` already calls `verbs.register(reg)` once at boot,
    and `verbs.py` imports this module for `on_ext`'s `surface-*` actions
    (below `on_ext`) — one more `reg.query` beside it costs nothing new to
    wire in.
    """
    from pydantic import BaseModel

    class RenderParams(BaseModel):
        slug: str = ""
        name: str = ""
        inputs: dict[str, Any] = {}
        template: str = ""
        styles: str = ""
        data: dict[str, Any] | None = None

    @reg.query("ext.surface_render", params=RenderParams)
    def ext_surface_render(p: RenderParams):
        return render_preview(slug=p.slug, name=p.name, inputs=p.inputs,
                              template=p.template, styles=p.styles,
                              data=p.data)
