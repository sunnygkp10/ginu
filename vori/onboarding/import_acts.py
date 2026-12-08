"""The three import acts — scan, import, revert (onboarding design §4.2).

They live beside `acts.py` rather than in it for one reason: a scan and
an import are the only onboarding acts that take real time, and every
one of them has to answer the connection immediately and report through
the slice afterwards. An act handler runs on the connection's reader
thread; reading forty files or opening a git repository on it would
freeze the socket for every other screen.

So each of these answers `ok` at once, does the work on a thread, and
publishes `onboarding.scan` / `onboarding.import` as it goes. The page
reads state, never a return value.
"""
from __future__ import annotations

import os
import threading
from typing import Any

from . import acts, importer, record, scan


def _publish(session: Any) -> None:
    acts.publish(session)


def _set_scan(session: Any, **fields: Any) -> None:
    state = dict(getattr(session, "_onboarding_scan", None) or
                 {"state": "idle", "groups": []})
    state.update(fields)
    session._onboarding_scan = state
    _publish(session)


def _set_import(session: Any, **fields: Any) -> None:
    state = dict(getattr(session, "_onboarding_import", None) or
                 {"state": "idle", "done": 0, "total": 0, "errors": []})
    state.update(fields)
    session._onboarding_import = state
    _publish(session)


def _homes() -> dict[str, str]:
    from .. import cli_discovery
    return {c.id: c.home() for c in cli_discovery.CLIS}


def _memory(session: Any) -> Any:
    return getattr(session, "_memory", None)


# ── scan ─────────────────────────────────────────────────────────────────

def _clean_roots(raw: Any) -> tuple[list[str], list[str]]:
    """(the folders that exist, the ones that don't).

    A root is a folder someone pointed at — a typed path in a browser tab
    or the native picker. A path that is not a directory is reported back
    rather than silently dropped: a typo that scans nothing and says
    nothing is worse than one that says "that is not a folder".
    """
    good, bad = [], []
    for entry in (raw or []):
        path = os.path.realpath(os.path.expanduser(str(entry).strip()))
        if not path or path in good:
            continue
        (good if os.path.isdir(path) else bad).append(path)
    return good, bad


def scan_act(session: Any, params: dict | None = None) -> tuple[bool, str]:
    """`onboarding_scan {roots}` — look, and report through the slice."""
    params = params or {}
    roots, missing = _clean_roots(params.get("roots"))
    if getattr(session, "_onboarding_scanning", False):
        return True, "already scanning"

    rec = record.load() or record.FirstRunRecord()
    rec.scan_roots = roots
    try:
        record.save(rec)
    except OSError:
        pass        # a scan that cannot be remembered is still a scan

    session._onboarding_scanning = True
    _set_scan(session, state="running", groups=[], roots=roots,
              missing=missing, error="")

    def _work() -> None:
        try:
            system = _memory(session)
            known = importer.known_from_index(
                getattr(system, "index", None)) if system else {}
            slug_for = (importer.slug_for_work(session._work)
                        if getattr(session, "_work", None) is not None else None)
            items = scan.scan(_homes(), roots, known=known, slug_for=slug_for)
            session._onboarding_items = {i.id: i for i in items}
            _set_scan(session, state="done", groups=scan.groups(items),
                      roots=roots, missing=missing, error="")
        except Exception as e:      # noqa: BLE001 — a failed scan is a line
            session._onboarding_items = {}   # on the screen, not a crash
            _set_scan(session, state="error", groups=[], roots=roots,
                      missing=missing, error=importer._one_line(e))
        finally:
            session._onboarding_scanning = False

    threading.Thread(target=_work, name="onboarding-scan", daemon=True).start()
    if missing:
        return True, f"scanning — {len(missing)} of the folders given is not one"
    return True, "scanning"


# ── import ───────────────────────────────────────────────────────────────

def import_act(session: Any, params: dict | None = None) -> tuple[bool, str]:
    """`onboarding_import {items}` — write the selection, one commit per
    CLI group, reporting progress through the slice.

    An empty selection is the screen's *Import nothing* and is an `ok`
    answer, not a refusal: choosing to import nothing is a choice, and
    ON-20 makes it one action rather than a skipped step.
    """
    params = params or {}
    wanted = [str(i) for i in (params.get("items") or [])]
    if getattr(session, "_onboarding_importing", False):
        return False, "an import is already running"

    if not wanted:
        _set_import(session, state="done", done=0, total=0, errors=[],
                    ref="", written=0)
        return True, "nothing imported"

    system = _memory(session)
    writer = getattr(system, "writer", None)
    if writer is None:
        return False, ("the vault is not open, so there is nowhere to import "
                       "to — fix the prerequisites first")

    found = getattr(session, "_onboarding_items", None) or {}
    items = [found[i] for i in wanted if i in found]
    unknown = [i for i in wanted if i not in found]
    if not items:
        return False, "those items are not in the last scan — scan again"

    session._onboarding_importing = True
    _set_import(session, state="running", done=0, total=len(items),
                errors=[], ref="", written=0)

    def _work() -> None:
        try:
            result = importer.run(
                items, writer=writer, index=getattr(system, "index", None),
                work=getattr(session, "_work", None),
                progress=lambda d, t, e: _set_import(
                    session, state="running", done=d, total=t, errors=e))
            errors = list(result.errors)
            for i in unknown:
                errors.append({"id": i, "why": "not in the last scan"})
            if result.written:
                _remember_import(result.ref)
            _set_import(session, state="done", done=result.done,
                        total=result.total, errors=errors, ref=result.ref,
                        written=len(result.written))
            _rescan(session)
        except Exception as e:      # noqa: BLE001
            _set_import(session, state="error",
                        errors=[{"id": "", "why": importer._one_line(e)}])
        finally:
            session._onboarding_importing = False

    threading.Thread(target=_work, name="onboarding-import",
                     daemon=True).start()
    return True, f"importing {len(items)} items"


def _remember_import(ref: str) -> None:
    """The record keeps the list of import ids purely so Settings › Data
    can offer them back (§9.6). The notes carry the provenance; this is
    an index for a screen, not a second source of truth."""
    rec = record.load() or record.FirstRunRecord()
    if ref not in rec.imports:
        rec.imports.append(ref)
    try:
        record.save(rec)
    except OSError:
        pass


def _rescan(session: Any) -> None:
    """Refresh the item list after a write, so the screen shows what just
    happened as `imported` rather than still offering it."""
    rec = record.load()
    roots = list(rec.scan_roots) if rec else []
    try:
        system = _memory(session)
        known = importer.known_from_index(getattr(system, "index", None))
        slug_for = (importer.slug_for_work(session._work)
                    if getattr(session, "_work", None) is not None else None)
        items = scan.scan(_homes(), roots, known=known, slug_for=slug_for)
        session._onboarding_items = {i.id: i for i in items}
        _set_scan(session, state="done", groups=scan.groups(items),
                  roots=roots)
    except Exception:       # noqa: BLE001 — the import landed; a stale list
        pass                # is not a reason to report it as failed


# ── revert ───────────────────────────────────────────────────────────────

def revert_act(session: Any, params: dict | None = None) -> tuple[bool, str]:
    """`onboarding_import_revert {ref}` — undo one import as a unit."""
    ref = str((params or {}).get("ref") or "").strip()
    if not ref:
        return False, "name the import to revert"
    system = _memory(session)
    writer = getattr(system, "writer", None)
    index = getattr(system, "index", None)
    if writer is None or index is None:
        return False, "the vault is not open"

    removed, why = importer.revert(ref, writer=writer, index=index)
    if removed:
        rec = record.load()
        if rec and ref in rec.imports:
            rec.imports.remove(ref)
            try:
                record.save(rec)
            except OSError:
                pass
    _rescan(session)
    _publish(session)
    if not removed:
        return False, why
    return True, f"reverted — {removed} notes removed"


# ── registration ─────────────────────────────────────────────────────────

def register(server: Any, session: Any) -> None:
    server.register_act("onboarding_scan", lambda p: scan_act(session, p))
    server.register_act("onboarding_import", lambda p: import_act(session, p))
    server.register_act("onboarding_import_revert",
                        lambda p: revert_act(session, p))
