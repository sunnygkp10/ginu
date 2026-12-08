#!/usr/bin/env python3
"""extensions/24 — the backend wiring `surfaceui` needed and task 23 left
unfinished: `ext surface create|edit|delete|enable|disable` dispatched
through `on_ext` (`vori/extensions/verbs.py`), and the one preview door
(`ext.surface_render`) the Surfaces detail screen and designer render
through — both a saved surface and an unsaved draft, through the exact
same fill/document pipeline a real push takes.

Guards:
  - `on_ext`'s `surface-create/edit/delete/enable/disable` each reach
    `SurfaceVerbs`, and a create/edit that fails task 21's check comes back
    as a named refusal, not a crash or a silent no-op
  - `on_ext` refuses cleanly when no writer was registered (a session that
    never booted the vault) rather than raising
  - `surface_verbs.render_preview` renders a saved surface with its own
    sample, an override `data`, and a not-yet-saved draft, all through
    `surfaces_host`'s fill/document/degrade path — a broken draft degrades
    to markdown exactly like a broken saved surface does
  - `surfaces.register()` now advertises the five actions, since they are
    actually wired

Run:  python scripts/test_extensions_surface_ui_wiring.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import surface_verbs
        from vori.extensions import surfaces
        from vori.extensions import verbs as ext_verbs
        from vori.extensions.index import _KINDS  # noqa: SLF001 — test-only peek
        from vori.state.registry import Registry
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True, seed=False)
        w = VaultWriter(report.vault)

        # ── on_ext with no writer registered: refuses, never crashes ──────
        print("on_ext refuses surface writes before a writer is registered")
        reply = ext_verbs.on_ext({"action": "surface-create",
                                  "fields": {"name": "Too Early"}})
        check("it fails cleanly", reply.get("ok") is False, reply)
        check("naming the reason", "writer" in reply.get("error", ""), reply)

        # ── wire it, the way vori/session.py does at boot ─────────────────
        reg = Registry()
        ext_verbs.register(reg, writer=w)
        surfaces.register()
        check("surfaces advertises its five actions now",
              _KINDS["surface"].actions
              == ("create", "edit", "delete", "enable", "disable"),
              str(_KINDS["surface"].actions))

        # ── create, through the socket shape a real caller uses ───────────
        print("ext surface create reaches SurfaceVerbs and persists")
        reply = ext_verbs.on_ext({"action": "surface-create", "fields": {
            "name": "Ticket Report", "use_when": "reporting on tickets",
            "inputs": {"headline": {"type": "string", "required": True}},
            "template": "<h1>{{ headline }}</h1>", "styles": "",
        }})
        check("it succeeds", reply.get("ok") is True, reply)
        slug = reply.get("item", {}).get("slug", "")
        check("a slug came back", slug == "ticket-report", slug)
        check("the sample was generated (task 23's own job)",
              bool(reply["item"].get("sample", {}).get("headline")), reply["item"])
        check("it is really on disk", surfaces.get_surface(slug) is not None)

        # ── edit ────────────────────────────────────────────────────────
        print("ext surface edit patches the same item")
        reply = ext_verbs.on_ext({"action": "surface-edit", "slug": slug,
                                  "patch": {"use_when": "showing one ticket"}})
        check("it succeeds", reply.get("ok") is True, reply)
        check("the patch landed",
              reply["item"]["use_when"] == "showing one ticket", reply["item"])

        # ── a validation failure comes back named, not a crash ────────────
        print("a save-time refusal (task 21) surfaces by name, never a 500")
        reply = ext_verbs.on_ext({"action": "surface-edit", "slug": slug,
                                  "patch": {"template": "<script>bad()</script>"}})
        check("it fails", reply.get("ok") is False, reply)
        check("naming the reason",
              "script" in reply.get("error", "").lower(), reply)
        check("and did not touch the saved copy",
              "<script>" not in (surfaces.get_surface(slug) or {}).get("template", ""),
              reply)

        # ── enable/disable/delete ──────────────────────────────────────
        print("enable, disable, delete all reach the store")
        reply = ext_verbs.on_ext({"action": "surface-disable", "slug": slug})
        check("disable succeeds", reply.get("ok") and reply["item"]["enabled"] is False, reply)
        reply = ext_verbs.on_ext({"action": "surface-enable", "slug": slug})
        check("enable succeeds", reply.get("ok") and reply["item"]["enabled"] is True, reply)
        reply = ext_verbs.on_ext({"action": "surface-delete", "slug": slug})
        check("delete succeeds", reply.get("ok") is True, reply)
        check("it is really gone", surfaces.get_surface(slug) is None)

        # ── malformed payloads refuse, never crash ────────────────────────
        print("malformed create/edit payloads refuse cleanly")
        reply = ext_verbs.on_ext({"action": "surface-create", "fields": "not a dict"})
        check("a non-dict fields refuses", reply.get("ok") is False, reply)
        reply = ext_verbs.on_ext({"action": "surface-edit", "slug": "", "patch": {}})
        check("edit with no slug refuses", reply.get("ok") is False, reply)

        # ── the preview door: a saved surface ──────────────────────────────
        print("ext.surface_render renders a saved surface with its own sample")
        ext_verbs.on_ext({"action": "surface-create", "fields": {
            "name": "Ticket Report", "use_when": "reporting on tickets",
            "inputs": {"headline": {"type": "string", "required": True}},
            "template": "<h1>{{ headline }}</h1>", "styles": "",
        }})
        result = surface_verbs.render_preview(slug="ticket-report")
        check("it renders", result["component"]["type"] == "surface", result)
        check("using the stored sample",
              result["component"]["doc"].count("<h1>") == 1, result)
        check("no warning on a clean render", result["warning"] is None, result)

        override = surface_verbs.render_preview(
            slug="ticket-report", data={"headline": "Overridden"})
        check("an explicit data override wins over the stored sample",
              "Overridden" in override["component"]["doc"], override)

        from vori.state.registry import HandlerError
        try:
            surface_verbs.render_preview(slug="no-such-surface")
            check("an unknown slug raises rather than rendering nothing", False)
        except HandlerError as e:
            check("an unknown slug is refused by name",
                  e.code == "not_found" and "no-such-surface" in e.message, str(e))

        # ── the preview door: an unsaved draft ─────────────────────────────
        print("ext.surface_render renders a draft that was never saved")
        draft = surface_verbs.render_preview(
            name="Draft", inputs={"headline": {"type": "string", "required": True}},
            template="<h1>{{ headline }}</h1>", styles="")
        check("it renders", draft["component"]["type"] == "surface", draft)
        check("with a freshly generated sample (nothing hand-fed)",
              "<h1>" in draft["component"]["doc"], draft)
        check("nothing was written to the vault for a draft",
              surfaces.get_surface("") is None and len(surfaces.list_surfaces()) == 1)

        print("a draft that fails to render degrades to markdown, same as a saved one")
        # task 21's mechanical scan never runs on a draft preview (it is a
        # save-time gate) — but the sandboxed fill engine (task 20) still
        # refuses a construct outside the allow-list at compile time (a
        # {% set %}, here), which is enough to exercise the degrade path
        broken_draft = surface_verbs.render_preview(
            name="Broken Draft", inputs={},
            template="{% set x = 1 %}<p>{{ x }}</p>", styles="")
        check("it degrades rather than raising",
              broken_draft["component"]["type"] == "markdown", broken_draft)
        check("carrying a warning", bool(broken_draft["warning"]), broken_draft)

        # ── the list's phone glyph and warning triangle ────────────────────
        print("view()'s facade rows carry problems() and the mobile-fit flag")
        # `SurfaceVerbs.create` always regenerates `sample` (task 23), and
        # the generator's array length (2) never itself overflows the
        # phone's 2-column limit — so this fixture goes through the lower
        # store directly, the same way `test_extensions_surface_push.py`
        # builds its own mobile-fit fixtures, to hand-author a sample that
        # does overflow.
        surfaces.create_surface({
            "name": "Wide Table", "use_when": "never",
            "inputs": {"rows": {"type": "array", "required": True}},
            "template": ("<table><tr>{% for r in rows %}<td>{{ r }}</td>"
                        "{% endfor %}</tr></table>"),
            "styles": "", "sample": {"rows": ["a", "b", "c", "d", "e"]},
        }, writer=w, actor="test")
        facade = surfaces.view()["extensions"]["surfaces"]
        wide = next(r for r in facade if r["slug"] == "wide-table")
        check("a surface that fits carries no problems",
              next(r for r in facade if r["slug"] == "ticket-report")["problems"] == [],
              facade)
        check("a surface that fits reads phone_fit true",
              next(r for r in facade if r["slug"] == "ticket-report")["phone_fit"] is True)
        check("a five-column table is flagged in problems",
              any("phone screen" in p for p in wide["problems"]), wide["problems"])
        check("and phone_fit reads false", wide["phone_fit"] is False, wide)

        print()
        if FAILED:
            print(f"{FAILED} check(s) failed")
            return 1
        print("all good")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
