#!/usr/bin/env python3
"""Background silent, manual reports (§2.5, §14.1).

This is the design's one stated deviation from FR-5, and it is stated
rather than smuggled: FR-5 read literally ("a failed or slow check SHALL
be invisible") would also silence the on-demand button, leaving a person
pressing **Check now** and getting nothing — a UI that looks broken. So:

  - a **background** check that fails is invisible, exactly as FR-5 says:
    no `check_error`, no `ui.event`, no speech, no toast, and the cache
    on disk untouched;
  - a **user-initiated** check that fails sets `check_error` and nothing
    else — still not spoken, still no modal, still no boot effect.

Both paths are driven here independently, against the same failure, so
the difference is observed rather than argued.

    python scripts/test_updates_silence.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


MANIFEST = {
    "schema": 1, "channel": "stable", "latest": "99.0.0",
    "releases": [{
        "version": "99.0.0", "pub_date": "2026-09-22T09:14:03Z",
        "notes": "### Fixed\n\n- A thing.",
        "platforms": {"darwin-aarch64": {
            "min_os": "14.0",
            "update": {"url": "/r/x.tar.gz", "sha256": "1ab7",
                       "size": 806115220, "signature": "untrusted …"}}},
    }],
}


class Answer:
    """Stands in for `urlopen`: a body, or an exception."""

    def __init__(self, body=None, raises=None):
        self.body, self.raises = body, raises

    def __call__(self, req, timeout=None):
        if self.raises is not None:
            raise self.raises
        body = self.body

        class _R:
            status = 200

            def read(self, n=-1):
                return body.encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return _R()


class Screen:
    """Every way this module could become visible, in one place."""

    def __init__(self) -> None:
        self.events: list = []

    def __enter__(self):
        from vori import ui
        self._real = ui.event
        ui.event = lambda kind, text, level=1, **kw: self.events.append(
            (kind, text, level))
        return self

    def __exit__(self, *a):
        from vori import ui
        ui.event = self._real
        return False


def _run(answer, **kw):
    from vori.updates import check as chk

    real = urllib.request.urlopen
    urllib.request.urlopen = answer
    try:
        return chk.run_check(**kw)
    finally:
        urllib.request.urlopen = real


def main() -> int:
    print("\n\033[1mbackground silent, manual reports (§2.5)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        home = pathlib.Path(td) / "vori-home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        was_diag = CFG.DIAGNOSTICS
        CFG.DIAGNOSTICS = False

        from vori.state import runtime
        from vori.updates import check as _chk
        from vori.updates import pen

        # The manifest below carries only a darwin artefact; state the
        # machine rather than inherit it, or a Linux host is rightly told
        # there is no update for it and every "finds the update" check fails.
        from unittest import mock
        _key = mock.patch.object(_chk, "platform_key", lambda: "darwin-aarch64")
        _key.start()

        runtime.reset()
        pen.reset_for_tests()
        runtime.get()

        try:
            # A good check first, so there is a found update to protect.
            _run(Answer(json.dumps(MANIFEST)))
            local = home / "local.json"
            before = local.read_bytes()
            check(pen.view()["available"] is True,
                  "a good check finds the update")

            failure = urllib.error.URLError("nodename nor servname provided")

            # ── the background path ──────────────────────────────────────
            with Screen() as screen:
                out = _run(Answer(raises=failure))
            v = pen.view()
            check(v["check_error"] is None,
                  "a failed BACKGROUND check sets no check_error")
            check(screen.events == [],
                  "…and puts nothing on screen: no ui.event at all")
            check(out["outcome"] == "skipped",
                  "…and reports skipped, so no trigger row turns red")
            check(local.read_bytes() == before,
                  "…and leaves the cache byte-identical")
            check(v["latest"] == "99.0.0" and v["available"] is True,
                  "…and leaves the found update standing")

            # ── the user-initiated path, same failure ────────────────────
            with Screen() as screen:
                out = _run(Answer(raises=failure), force=True)
            v = pen.view()
            check(bool(v["check_error"]),
                  "the SAME failure, user-initiated, sets check_error")
            check("reach" in v["check_error"],
                  f"…in words a person can read ({v['check_error']!r})")
            check(screen.events == [],
                  "…and still puts nothing on screen — not spoken, no toast")
            check(local.read_bytes() == before,
                  "…and still leaves the cache alone")
            check(v["latest"] == "99.0.0" and v["available"] is True,
                  "…and still leaves the found update standing")

            # A later success clears it, so the sentence is about now.
            _run(Answer(json.dumps(MANIFEST)), force=True)
            check(pen.view()["check_error"] is None,
                  "a later success clears the error")

            # Diagnostics on is the one place a failure is allowed a line,
            # and it is a debug line, never a notice.
            CFG.DIAGNOSTICS = True
            with Screen() as screen:
                _run(Answer(raises=failure))
            CFG.DIAGNOSTICS = False
            from vori import ui
            check(bool(screen.events)
                  and all(e[2] == ui.DEBUG for e in screen.events),
                  "with diagnostics on it logs at debug level, and only there")

            # Nothing in the package can speak or ask for attention. Read
            # as code, not as text: every file here documents in prose the
            # thing it must not do, so a substring search would convict
            # the docstrings and nothing else.
            import ast

            pkg = pathlib.Path(__file__).resolve().parent.parent / "vori" / "updates"
            names: set[str] = set()
            for p in sorted(pkg.glob("*.py")):
                for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                    if isinstance(node, ast.Name):
                        names.add(node.id)
                    elif isinstance(node, ast.Attribute):
                        names.add(node.attr)
                    elif isinstance(node, ast.alias):
                        names.add(node.name.split(".")[-1])
                        if node.asname:
                            names.add(node.asname)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        names.update(node.module.split("."))
            check(not (names & {"Mouth", "mouth", "say"}),
                  "the package never reaches for the Mouth")
            check(not (names & {"outbound", "attention", "push", "poke"}),
                  "…and never files an attention entry")
        finally:
            _key.stop()
            CFG.DIAGNOSTICS = was_diag
            pen.reset_for_tests()
            runtime.reset()
            os.environ.pop("VORI_HOME", None)

    CFG.STATE_STORE = False
    n = 15
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
