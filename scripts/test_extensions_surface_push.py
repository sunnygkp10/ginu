#!/usr/bin/env python3
"""extensions/22 — the surface push path (`vori/extensions/surfaces_host.py`
and the `show-component` branch in `vori/workers.py`, Extensions design
§3.6.8, implementation task 22 `surfacesandbox`).

Guards, the design's own failure table:

  - the `show-component` branch produces the right object shape —
    `{"type":"surface","surface","title","text","doc"}` — with the
    surface's `<style>` and its filled markup inside `doc`
  - an unknown (or disabled) slug is REFUSED at the verb socket, naming
    what does exist, before anything renders
  - data that fails the declared schema is REFUSED at the push site,
    naming the field
  - a fill that raises is REWRITTEN to `{"type":"markdown"}` carrying the
    plain form, with a warning riding back to the sender
  - a fill that renders to nothing takes the same rewrite

Plus the two things that only show up once a surface is a component:
`to_plain` prints the plain form (the bottom of the degradation ladder must
never print a JSON dump), and the push-time mobile-fit check measures the
FILLED document rather than the object's shape.

Run:  python scripts/test_extensions_surface_push.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0

TEMPLATE = ('<h1>{{ headline }}</h1>'
            '<ul>{% for t in tickets %}<li>{{ t.title }}</li>{% endfor %}</ul>')
STYLES = "h1 { color: var(--fg); }"


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn) -> str:
    """Run `fn`, returning the `HandlerError` message, or '' if it did not
    raise one."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        return e.message or "(empty message)"
    return ""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import components
        from vori.extensions import surfaces, surfaces_host
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True, seed=False)
        w = VaultWriter(report.vault)

        inputs = {
            "headline": {"type": "string", "required": True},
            "tickets": {"type": "array", "of": {"title": {"type": "string"}}},
        }
        surfaces.create_surface(
            {"name": "Ticket Report", "use_when": "reporting on several tickets",
             "inputs": inputs, "template": TEMPLATE, "styles": STYLES,
             "sample": {"headline": "sample", "tickets": [{"title": "one"}]}},
            writer=w, actor="test")

        data = {"headline": "Overnight", "tickets": [{"title": "one"},
                                                     {"title": "two"}]}

        # ── the shape ───────────────────────────────────────────────────
        print("the resolved push is an ordinary component object")
        obj, warning = surfaces_host.resolve(
            {"type": "surface", "surface": "ticket-report", "data": data})
        check("type is surface", obj["type"] == "surface", obj["type"])
        check("it names the slug it came from", obj["surface"] == "ticket-report")
        check("title falls back to the surface's name",
              obj["title"] == "Ticket Report", obj["title"])
        check("no warning on a clean render", warning is None, str(warning))
        check("the data is drawn", "<li>two</li>" in obj["doc"], obj["doc"])
        check("the headline is drawn", "<h1>Overnight</h1>" in obj["doc"], obj["doc"])
        check("the surface's own styles ride inside doc",
              "<style>" in obj["doc"] and "color: var(--fg)" in obj["doc"], obj["doc"])
        check("doc carries no document chrome — the iframe host adds that",
              "<html" not in obj["doc"].lower()
              and "Content-Security-Policy" not in obj["doc"], obj["doc"])

        print("every push carries the plain form (SU-10)")
        check("the plain form names the fields", "headline: Overnight" in obj["text"],
              obj["text"])
        check("the plain form carries the list content", "title: two" in obj["text"],
              obj["text"])
        check("to_plain prints it rather than a JSON dump",
              "Overnight" in components.to_plain(obj)
              and "{'type'" not in components.to_plain(obj),
              components.to_plain(obj))
        check("an explicit text overrides the generated form",
              surfaces_host.resolve({"type": "surface", "surface": "ticket-report",
                                     "data": data, "text": "two tickets"})[0]["text"]
              == "two tickets")

        print("only declared inputs reach the plain form")
        obj2, _ = surfaces_host.resolve(
            {"type": "surface", "surface": "ticket-report",
             "data": dict(data, secret="do not print me")})
        check("an undeclared field is dropped from the plain form too",
              "do not print me" not in obj2["text"], obj2["text"])

        # ── refusal 1: the slug ─────────────────────────────────────────
        print("an unknown slug is refused before anything renders")
        msg = refused(lambda: surfaces_host.resolve(
            {"type": "surface", "surface": "no-such-thing", "data": {}}))
        check("it refuses", msg != "", "resolved instead of refusing")
        check("the refusal names what was asked for", "no-such-thing" in msg, msg)
        check("and names the surfaces that do exist", "ticket-report" in msg, msg)

        msg = refused(lambda: surfaces_host.resolve({"type": "surface", "data": {}}))
        check("a push naming no surface at all refuses", msg != "")

        # ── refusal 2: the schema ───────────────────────────────────────
        print("data that fails the declared schema is refused at the push site")
        msg = refused(lambda: surfaces_host.resolve(
            {"type": "surface", "surface": "ticket-report", "data": {}}))
        check("a missing required input refuses", msg != "", "rendered instead")
        check("the refusal names the field", "headline" in msg, msg)

        msg = refused(lambda: surfaces_host.resolve(
            {"type": "surface", "surface": "ticket-report",
             "data": {"headline": "x", "tickets": "not a list"}}))
        check("a value of the wrong shape refuses", msg != "")
        check("the refusal names the field and the shape",
              "tickets" in msg and "list" in msg, msg)

        print("a missing optional input is not a refusal")
        obj3, warn3 = surfaces_host.resolve(
            {"type": "surface", "surface": "ticket-report",
             "data": {"headline": "alone"}})
        check("it renders", obj3["type"] == "surface" and warn3 is None)
        check("the loop runs zero times", "<li>" not in obj3["doc"], obj3["doc"])

        # ── degrade 1: the fill raises ──────────────────────────────────
        print("a fill that raises is rewritten to markdown, warning riding back")
        surfaces.create_surface(
            {"name": "Broken", "use_when": "never",
             "inputs": {"headline": {"type": "string"}},
             "template": "{% set x = 1 %}<p>{{ x }}</p>", "styles": "",
             "sample": {"headline": "s"}},
            writer=w, actor="test")
        obj4, warn4 = surfaces_host.resolve(
            {"type": "surface", "surface": "broken", "data": {"headline": "hi"}})
        check("the push lands as markdown", obj4["type"] == "markdown", obj4["type"])
        check("carrying the same content", "headline: hi" in obj4["text"], obj4["text"])
        check("a warning names the surface", warn4 and "broken" in warn4, str(warn4))
        check("and says it was pushed as markdown",
              warn4 and "markdown" in warn4, str(warn4))

        # ── degrade 2: an empty render ──────────────────────────────────
        print("a fill that renders to nothing takes the same path")
        surfaces.create_surface(
            {"name": "Conditional", "use_when": "never",
             "inputs": {"show": {"type": "boolean"}},
             "template": "{% if show %}<p>here</p>{% endif %}", "styles": "",
             "sample": {"show": True}},
            writer=w, actor="test")
        obj5, warn5 = surfaces_host.resolve(
            {"type": "surface", "surface": "conditional", "data": {"show": False}})
        check("the empty render lands as markdown", obj5["type"] == "markdown", obj5["type"])
        check("the warning says it rendered to nothing",
              warn5 and "empty" in warn5, str(warn5))
        obj6, warn6 = surfaces_host.resolve(
            {"type": "surface", "surface": "conditional", "data": {"show": True}})
        check("the same surface renders when there is something to draw",
              obj6["type"] == "surface" and "here" in obj6["doc"], obj6["doc"])
        check("and carries no warning then", warn6 is None, str(warn6))

        # ── refusal 3: a disabled surface ───────────────────────────────
        print("a disabled surface is refused, not silently blank")
        surfaces.update_surface("conditional", {"enabled": False}, writer=w, actor="test")
        msg = refused(lambda: surfaces_host.resolve(
            {"type": "surface", "surface": "conditional", "data": {"show": True}}))
        check("it refuses", msg != "")
        check("and says why", "disabled" in msg, msg)

        # ── a stylesheet may not break out of its own element ───────────
        print("a hand-edited stylesheet cannot escape <style>")
        msg = refused(lambda: surfaces_host.document(
            {"styles": "h1 { color: var(--fg); } </style><img src=x>"}, "<p>x</p>"))
        check("assembling the document refuses", msg != "", "assembled it anyway")
        check("the refusal names the stylesheet", "style" in msg.lower(), msg)

        # ── the verb socket ─────────────────────────────────────────────
        print("the show-component branch routes all of this")
        from vori.workers import VerbServer

        shown: list[dict] = []

        def on_component(o: dict) -> tuple[bool, str]:
            shown.append(o)
            return True, "shown"

        server = VerbServer(None, on_component=on_component)
        reply = server._dispatch({"verb": "show-component", "component": {
            "type": "surface", "surface": "ticket-report", "data": data}})
        check("a good push is ok", reply.get("ok") is True, reply)
        check("what reaches the screen is the RESOLVED object",
              shown and shown[-1]["type"] == "surface" and "doc" in shown[-1],
              str(shown[-1]) if shown else "nothing was shown")
        check("no warning on a clean push", "warning" not in reply, reply)

        reply = server._dispatch({"verb": "show-component", "component": {
            "type": "surface", "surface": "no-such-thing", "data": {}}})
        check("an unknown slug never reaches the screen",
              reply.get("ok") is False and "no-such-thing" in reply.get("error", ""),
              reply)
        check("nothing was pushed for it", len(shown) == 1, str(len(shown)))

        reply = server._dispatch({"verb": "show-component", "component": {
            "type": "surface", "surface": "ticket-report", "data": {}}})
        check("a schema failure never reaches the screen",
              reply.get("ok") is False and "headline" in reply.get("error", ""), reply)

        reply = server._dispatch({"verb": "show-component", "component": {
            "type": "surface", "surface": "broken", "data": {"headline": "hi"}}})
        check("a broken fill still lands", reply.get("ok") is True, reply)
        check("as markdown", shown[-1]["type"] == "markdown", shown[-1]["type"])
        check("with the warning on the reply",
              "broken" in reply.get("warning", ""), reply)

        check("surface is in the closed vocabulary",
              "surface" in components.VOCABULARY)

        # ── push-time mobile fit ────────────────────────────────────────
        print("mobile fit is measured on the filled document, not the shape")
        wide = {"type": "surface", "surface": "x",
                "doc": "<table><tr><th>a</th><th>b</th><th>c</th></tr></table>"}
        why = components.mobile_refusal(wide)
        check("a three-column table is refused on a phone", why is not None, str(why))
        check("the refusal counts the columns", why and "3-column" in why, str(why))

        narrow = {"type": "surface", "surface": "x",
                  "doc": "<table><tr><th>a</th><th>b</th></tr></table>"}
        check("two columns fit", components.mobile_refusal(narrow) is None)

        repeated = {"type": "surface", "surface": "x", "doc": (
            "<ul>"
            "<li><b>a</b><b>b</b><b>c</b><b>d</b></li>"
            "<li><b>a</b><b>b</b><b>c</b><b>d</b></li>"
            "</ul>")}
        why = components.mobile_refusal(repeated)
        check("a repeated block with four things in each is refused",
              why is not None, str(why))
        check("the refusal names the repeated element", why and "<li>" in why, str(why))

        ok_repeat = {"type": "surface", "surface": "x", "doc": (
            "<ul><li><b>a</b><b>b</b></li><li><b>a</b><b>b</b></li></ul>")}
        check("two things in each repeated block fit",
              components.mobile_refusal(ok_repeat) is None,
              str(components.mobile_refusal(ok_repeat)))

        once = {"type": "surface", "surface": "x",
                "doc": "<div><b>a</b><b>b</b><b>c</b><b>d</b><b>e</b></div>"}
        check("one wide block is not a repeated block",
              components.mobile_refusal(once) is None,
              str(components.mobile_refusal(once)))

        check("malformed markup costs a measurement, never a push",
              components.mobile_refusal(
                  {"type": "surface", "doc": "<ul><li><b>a</b></ul>"}) is None)

    print()
    print("FAILED" if FAILED else "all good")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
