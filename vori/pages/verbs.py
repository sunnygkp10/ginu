"""`taskctl page …` (htmlpad design §6.6, task 1.4 onwards).

One handler, `handle(req, host)`, serves both doors: `taskctl` calls it in
process for the verbs that need no session (`check`, and later `guide` and
`new`), and the session's verb socket calls it for the rest. Every reply
is one JSON object; refusals are a JSON list under `refusals`.

The session is reached only through `Host` — a handful of callables the
session fills in (`vori/session.py`, `_page_host`). That is the "thin hook"
of the user's modular-build decision: nothing page-specific lives in the
session beyond wiring those callables.

| action | who | does |
|---|---|---|
| `check` | builder | validates a fragment, saves nothing |
| `save` | builder | validates, stores, files a `[page ready …]` note for Ginu |
| `save --record` | builder | a recording: takes the narration too, queues the render, files the ready (or failed) note when it ends |
| `list` | anyone | stored pages: id, title, kind, age, steps |
| `get` | Ginu | the plain form of a page, or one anchor's text |
| `show` | Ginu | puts a page in the scratchpad; returns its outline |
| `player` | Ginu | `play`, `pause`, `seek`, `stop`, `status` on a recording |
| `guide` | anyone | the guide, or its `voice` / `build` half |
| `new` | builder | a template to start from (written by taskctl) |
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Callable

from . import check, component, guide, store


@dataclass
class Host:
    """What a running session lends the verbs. Every field may be None:
    the verb then answers what it can, or refuses by name."""
    #: files a note for Ginu on the outbound queue (a page is ready)
    announce: Callable[[str], None] | None = None
    #: the component door (`Session._screen_component`): (placed, why)
    show: Callable[[dict], tuple[bool, str]] | None = None
    #: the turn a page is shown on: (conversation id, seq), either None
    turn: Callable[[], tuple[str | None, int | None]] | None = None
    #: ids of pages on screen now — never pruned
    on_screen: Callable[[], set[str]] | None = None
    #: the recording player (`player.command`), Ginu's door: dict in, dict out
    player: Callable[[dict], dict] | None = None
    #: queues a recording render on the session's RenderQueue:
    #: (page id, version, narration md, scene titles, on_done) → job number
    render: Callable[..., int] | None = None


def _refused(refusals: list) -> dict:
    n = len(refusals)
    return {"ok": False,
            "error": f"{n} refusal{'s' if n != 1 else ''} — fix each and check again",
            "refusals": check.as_json(refusals)}


def _fragment(req: dict) -> str | None:
    frag = req.get("fragment")
    return frag if isinstance(frag, str) else None


def _summary(man: dict) -> dict:
    return {"title": man.get("title"), "kind": man.get("kind"),
            "steps": man.get("steps"), "anchors": man.get("anchors")}


def _check(req: dict) -> dict:
    frag = _fragment(req)
    if frag is None:
        return {"ok": False, "error": "page check wants a fragment (a file or --stdin)"}
    refusals, man = check.validate(frag)
    if refusals:
        return _refused(refusals)
    assert man is not None
    return {"ok": True, **_summary(man), "bytes": len(frag.encode("utf-8"))}


def ready_note(page_id: str, man: dict) -> str:
    """The note a save files for Ginu (design §9 step 4)."""
    steps = man.get("steps") or 0
    return (f'[page ready: "{man.get("title")}" ({page_id}), {steps} '
            f'step{"s" if steps != 1 else ""} — `taskctl page show {page_id}` '
            f'puts it on screen at the next gap, or offer it if the '
            f'conversation has moved on]')


def recorded_note(page_id: str, man: dict, rec: dict) -> str:
    secs = int(round(float(rec.get("duration") or 0)))
    return (f'[page ready: "{man.get("title")}" ({page_id}), recorded '
            f'{secs // 60}:{secs % 60:02d} — `taskctl page show {page_id}` puts it '
            f'on screen paused; then `taskctl page player play` plays it, or '
            f'offer it if the conversation has moved on]')


def render_failed_note(page_id: str, man: dict, reason: str) -> str:
    return (f'[page render failed: "{man.get("title")}" ({page_id}) — '
            f'{(reason or "unknown")[:160]}. The page is saved without audio; '
            f'tell the user the recording could not be made]')


def _save_record(req: dict, host: Host, frag: str, man: dict, page_id: str) -> dict:
    narration_md = req["narration"]

    def done(job: dict | None) -> None:
        if host.announce is None:
            return
        try:
            if job and job.get("state") == "done" and job.get("recorded"):
                host.announce(recorded_note(page_id, man, job["recorded"]))
            else:
                host.announce(render_failed_note(
                    page_id, man, (job or {}).get("reason") or "the render did not finish"))
        except Exception:                   # noqa: BLE001 — a note never costs the render
            pass

    page = check.parse(frag)
    titles = {(sc.get("id") or ""): (sc.get("data-label") or sc.get("id") or "")
              for sc in check._scenes(page)}
    try:
        job = host.render(page_id, 1, narration_md, titles, done)
    except Exception as e:                  # noqa: BLE001
        store.delete(page_id)
        return {"ok": False, "error": f"could not queue the render: {type(e).__name__}: {e}"}
    return {"ok": True, "id": page_id, "version": 1, "status": "rendering",
            "job": job, "steps": man["steps"], "anchors": man["anchors"]}


def _save(req: dict, host: Host) -> dict:
    frag = _fragment(req)
    if frag is None:
        return {"ok": False, "error": "page save wants a fragment (a file or --stdin)"}
    record = bool(req.get("record"))
    narr = req.get("narration") if isinstance(req.get("narration"), str) else None
    refusals, man = check.validate(frag, narr if record else None)
    if refusals:
        out = _refused(refusals)
        if not record and any(r.rule == "narration" and "needs its narration" in r.message
                              for r in refusals):
            out["error"] += (" — a recording is saved with `page save --record --stdin` "
                             "and a JSON bundle {\"html\", \"narration\"}; see `page guide build`")
        return out
    assert man is not None
    if record and man.get("kind") != "recording":
        return {"ok": False, "error": "--record wants an <article data-page=\"recording\"> "
                                      "fragment; this page is " + str(man.get("kind"))}
    if record and host.render is None:
        return {"ok": False, "error": "no host session is rendering — a recording "
                                      "is made by the running Ginu; start it and save again"}
    task = req.get("task") if isinstance(req.get("task"), str) else None
    page_id = store.save(frag, man, task=(task or "").strip()[:60] or None)
    try:
        keep = set(host.on_screen()) if host.on_screen is not None else set()
        store.prune(keep | {page_id})
    except Exception:                       # noqa: BLE001 — cleanup never costs the save
        pass
    if record:
        return _save_record(req, host, frag, man, page_id)
    if host.announce is not None:
        try:
            host.announce(ready_note(page_id, man))
        except Exception:                   # noqa: BLE001 — a note never costs the save
            pass
    return {"ok": True, "id": page_id, "version": 1,
            "anchors": man["anchors"], "steps": man["steps"]}


def _list(_req: dict) -> dict:
    now = time.time()
    rows = [{"id": m.get("id"), "title": m.get("title"), "kind": m.get("kind"),
             "steps": m.get("steps"),
             "age_s": int(now - float(m.get("created") or now))}
            for m in store.list_pages()]
    return {"ok": True, "pages": rows}


def _get(req: dict) -> dict:
    page_id = req.get("id")
    try:
        man = store.manifest(page_id)
        anchor = req.get("anchor")
        if anchor is None:
            return {"ok": True, "id": page_id, "title": man.get("title"),
                    "text": man.get("plain") or ""}
        page = check.parse(store.load(page_id))
    except store.PageMissing:
        return {"ok": False, "error": f"no page {str(page_id)[:20]!r} — "
                                      f"`taskctl page list` names the stored ones"}
    text = check.anchor_text(page, str(anchor))
    if text is None:
        ids = ", ".join(a.id for a in page.anchors)
        return {"ok": False, "error": f"page {page_id} has no anchor "
                                      f"{str(anchor)[:44]!r} — it has {ids}"}
    return {"ok": True, "id": page_id, "anchor": anchor, "text": text}


def _show(req: dict, host: Host) -> dict:
    """Resolve, place, record the turn, and return the outline (design
    §6.6) — so Ginu learns what it can point at in the same call. With no
    browser the conversation stub still lands; that is not a failure."""
    page_id = req.get("id")
    if host.show is None:
        return {"ok": False, "error": "no screen this session"}
    try:
        obj = component.resolve(page_id)
        page = check.parse(store.load(page_id, obj["version"]))
    except store.PageMissing:
        return {"ok": False, "error": f"no page {str(page_id)[:20]!r} — "
                                      f"`taskctl page list` names the stored ones"}
    ok, why = host.show(obj)
    if not ok:
        return {"ok": False, "error": why}
    conv, seq = host.turn() if host.turn is not None else (None, None)
    store.note_shown(obj["page"], conv or None, seq)
    reply = {"ok": True, "status": why, "id": obj["page"], "title": obj["title"],
             "steps": page.steps, "outline": check.outline(page)}
    try:
        rec = store.manifest(obj["page"]).get("recorded")
        if rec:
            # A recording opens paused where it was left (14.3).
            reply["resume_at"] = store.manifest(obj["page"]).get("resume_at") or 0.0
            reply["duration"] = rec.get("duration")
    except store.PageMissing:
        pass
    return reply


def _player(req: dict, host: Host) -> dict:
    if host.player is None:
        return {"ok": False, "error": "no recording player this session"}
    return host.player(req)


def _guide(req: dict) -> dict:
    try:
        section = req.get("section")
        return {"ok": True, "section": section or "all", "text": guide.guide(section)}
    except guide.GuideRefusal as e:
        return {"ok": False, "error": str(e)}


def _new(req: dict) -> dict:
    try:
        return {"ok": True, "template": req.get("template"),
                "fragment": guide.template(str(req.get("template")))}
    except guide.GuideRefusal as e:
        return {"ok": False, "error": str(e)}


#: action → (handler, needs the session)
ACTIONS: dict[str, tuple[Callable[..., dict], bool]] = {
    "check": (lambda req, host: _check(req), False),
    "save": (_save, True),
    "list": (lambda req, host: _list(req), True),
    "get": (lambda req, host: _get(req), True),
    "show": (_show, True),
    "player": (_player, True),
    "guide": (lambda req, host: _guide(req), False),
    "new": (lambda req, host: _new(req), False),
}

LOCAL = frozenset(a for a, (_, needs) in ACTIONS.items() if not needs)


def handle(req: dict, host: Host | None = None) -> dict:
    action = req.get("action")
    entry = ACTIONS.get(action) if isinstance(action, str) else None
    if entry is None:
        return {"ok": False, "error": f"page wants one of {' | '.join(ACTIONS)}"}
    try:
        return entry[0](req, host or Host())
    except Exception as e:                  # noqa: BLE001 — a verb answers, never raises
        return {"ok": False, "error": f"page {action}: {type(e).__name__}: {e}"}


# ── the taskctl side ─────────────────────────────────────────────────────

USAGE = ("page wants: check <file>|--stdin · save <file>|--stdin [--task <label>] · "
         "save --record --stdin (JSON {\"html\",\"narration\"}) | save <html> --narration <md> --record · "
         "list · get <id> [--anchor <id>] · show <id> · guide [voice|build] · "
         "new <template> <file|-> · player play [<id>] [--from <seconds|chapter>] | "
         "pause | seek <seconds|chapter> | stop | status")


def parse_argv(rest: list[str], stdin) -> tuple[dict | None, str | None]:
    """`taskctl page …` argv → a request, or an error sentence. File
    reading happens here, in the caller's process, so a builder in a
    read-only role sends content and never a path."""
    if not rest:
        return None, USAGE
    action, args = rest[0], rest[1:]
    req: dict = {"verb": "page", "action": action}
    if action in ("check", "save"):
        source, task, record, narr_path = None, None, False, None
        it = iter(args)
        for tok in it:
            if tok == "--task":
                task = next(it, None)
                if not task:
                    return None, "--task wants a label"
            elif tok == "--record" and action == "save":
                record = True
            elif tok == "--narration" and action == "save":
                narr_path = next(it, None)
                if not narr_path:
                    return None, "--narration wants a file"
            elif tok == "--stdin" or not tok.startswith("--"):
                if source is not None:
                    return None, f"page {action} takes one file or --stdin"
                source = tok
            else:
                return None, f"unknown flag for page {action}: {tok}"
        if source is None:
            return None, f"page {action} wants a file, or --stdin"
        if narr_path and not record:
            return None, "--narration goes with --record"
        try:
            if source == "--stdin":
                text = stdin.read()
            else:
                with open(source, encoding="utf-8") as f:
                    text = f.read()
            if record and narr_path is None:
                # the bundle form: one JSON object {"html", "narration"}
                try:
                    bundle = json.loads(text)
                except ValueError as e:
                    return None, (f"page save --record wants a JSON bundle "
                                  f"{{\"html\": …, \"narration\": …}} ({e}), or "
                                  f"<html file> --narration <md file>")
                if (not isinstance(bundle, dict) or not isinstance(bundle.get("html"), str)
                        or not isinstance(bundle.get("narration"), str)):
                    return None, ("the bundle must be a JSON object with string "
                                  "\"html\" and \"narration\"")
                req["fragment"], req["narration"] = bundle["html"], bundle["narration"]
            else:
                req["fragment"] = text
                if narr_path:
                    with open(narr_path, encoding="utf-8") as f:
                        req["narration"] = f.read()
        except (OSError, UnicodeDecodeError) as e:
            return None, f"can't read {source}: {e}"
        if record:
            req["record"] = True
        if task:
            req["task"] = task
        return req, None
    if action == "list":
        return (req, None) if not args else (None, "page list takes nothing")
    if action == "guide":
        if len(args) > 1:
            return None, "page guide takes at most one section: voice or build"
        if args:
            req["section"] = args[0]
        return req, None
    if action == "new":
        if len(args) != 2:
            return None, "page new wants <template> <file>, or - to print it"
        req["template"], req["out"] = args
        return req, None
    if action == "player":
        if not args or args[0] not in ("play", "pause", "seek", "stop", "status"):
            return None, "page player wants play | pause | seek | stop | status"
        req["cmd"], rest_ = args[0], args[1:]
        if req["cmd"] == "play":
            it = iter(rest_)
            for tok in it:
                if tok == "--from":
                    req["t"] = next(it, None)
                    if req["t"] is None:
                        return None, "--from wants seconds or a chapter id"
                elif tok.startswith("--"):
                    return None, f"unknown flag for page player play: {tok}"
                elif "id" in req:
                    return None, "page player play takes one page id"
                else:
                    req["id"] = tok
            return req, None
        if req["cmd"] == "seek":
            if len(rest_) != 1:
                return None, "page player seek wants seconds or a chapter id"
            req["t"] = rest_[0]
            return req, None
        return (req, None) if not rest_ else (None, f"page player {req['cmd']} takes nothing")
    if action == "show":
        if len(args) == 1:
            req["id"] = args[0]
            return req, None
        return None, "page show wants one page id"
    if action == "get":
        if len(args) == 1:
            req["id"] = args[0]
            return req, None
        if len(args) == 3 and args[1] == "--anchor":
            req["id"], req["anchor"] = args[0], args[2]
            return req, None
        return None, "page get wants <id> [--anchor <id>]"
    return None, USAGE
