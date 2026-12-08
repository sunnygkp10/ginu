#!/usr/bin/env python3
"""The version check: the request, the comparison, the failures (§2.3-2.4).

Two things are being held to here and they are different kinds of claim.

The **request shape** is a contract with the website's privacy notice
(FR-4): path, IP, SNI and a fixed User-Agent, and nothing else. It is
tested by intercepting `urllib.request.urlopen` and inspecting the real
`Request` object the module built — not by reading the source — because
"no query string, no cookie, no version" is exactly the sort of thing a
later convenience quietly breaks.

The **failure rule** is that a failure is a non-event: nothing raises,
and the cache on disk is byte-identical afterwards.

    python scripts/test_updates_check.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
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
    "schema": 1,
    "channel": "stable",
    "latest": "99.0.0",
    "releases": [
        {
            "version": "99.0.0",
            "pub_date": "2026-09-22T09:14:03Z",
            "retained": True,
            "notes": "### Fixed\n\n- The microphone no longer stays open.",
            "platforms": {
                "darwin-aarch64": {
                    "min_os": "14.0",
                    "installer": {"url": "/releases/99.0.0/vori.dmg",
                                  "format": "dmg", "sha256": "9f2c",
                                  "size": 812739481},
                    "update": {"url": "/releases/99.0.0/vori.app.tar.gz",
                               "sha256": "1ab7", "size": 806115220,
                               "signature": "untrusted comment: …"},
                },
            },
            "unavailable": {
                "linux-x86_64": "Linux is not available yet.",
            },
        },
    ],
}


class Recorder:
    """Stands in for `urlopen` and keeps the Request it was handed."""

    def __init__(self, body: str | None = None, *, raises: Exception | None = None,
                 status: int = 200) -> None:
        self.body, self.raises, self.status = body, raises, status
        self.requests: list = []
        self.calls = 0

    def __call__(self, req, timeout=None):  # noqa: ANN001
        self.calls += 1
        self.requests.append((req, timeout))
        if self.raises is not None:
            raise self.raises
        rec = self

        class _R:
            status = rec.status

            def read(self, n=-1):
                return (rec.body or "").encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return _R()


def request_shape() -> None:
    from vori.updates import check as chk

    rec = Recorder(json.dumps(MANIFEST))
    real = urllib.request.urlopen
    urllib.request.urlopen = rec
    try:
        chk.Fetcher().get(chk.MANIFEST_URL, chk.TIMEOUT_S)
    finally:
        urllib.request.urlopen = real

    req, timeout = rec.requests[0]
    url = req.full_url
    check(url == f"{CFG.RELEASES_BASE_URL}/releases/manifest.json",
          "the URL is the one static object, over HTTPS")
    check("?" not in url, "no query string")
    check(req.get_method() == "GET", "a plain GET")
    check(req.data is None, "no body")
    headers = {k.lower(): v for k, v in req.header_items()}
    check(headers.get("user-agent") == "vori-update-check",
          "a fixed User-Agent: vori-update-check")
    check("cookie" not in headers, "no cookie")
    check(set(headers) == {"user-agent"},
          "…and no other header at all")

    from vori import __version__
    blob = url + json.dumps(headers)
    check(__version__ not in blob, "the request carries no vori version")
    check(sys.platform not in blob and "aarch64" not in blob
          and "arm64" not in blob,
          "…and no OS or architecture")
    check(timeout == 5, "the timeout is 5 seconds")
    check(rec.calls == 1, "one attempt, no retry")


def comparison() -> None:
    from vori.updates import check as chk

    cases = [("0.2.0", "0.1.0", True), ("0.1.0", "0.1.0", False),
             ("0.1.0", "0.2.0", False), ("0.10.0", "0.9.0", True),
             ("1.0.0", "1.0.0-rc.1", True), ("1.0.0-rc.1", "1.0.0", False),
             ("1.0.0-rc.2", "1.0.0-rc.1", True),
             ("1.0.0-rc.10", "1.0.0-rc.9", True)]
    ok = all(chk.is_newer(a, b) is want for a, b, want in cases)
    check(ok, "SemVer precedence, prereleases and all")
    check(chk.is_newer("nightly", "0.1.0") is False
          and chk.is_newer("0.2.0", "") is False,
          "an unparseable version is never evidence of an update")

    got = chk.evaluate(MANIFEST, "0.1.0", key="darwin-aarch64")
    check(got["latest"] == "99.0.0" and got["available"] is True
          and got["size"] == 806115220 and got["min_os"] == "14.0"
          and got["pub_date"] == "2026-09-22T09:14:03Z"
          and "microphone" in got["notes"],
          "a Mac reads the whole answer out of the manifest")
    linux = chk.evaluate(MANIFEST, "0.1.0", key="linux-x86_64")
    check(linux["latest"] == "99.0.0" and linux["available"] is False,
          "a platform with no artefact is told the version, not offered it")
    check(chk.platform_key().count("-") == 1
          and chk.platform_key().split("-")[0] in
          {"darwin", "windows", "linux"},
          "this machine's platform key is computed locally")


def refusals() -> None:
    from vori.updates import check as chk

    def fails(text: str) -> str:
        try:
            chk.parse_manifest(text)
        except chk.CheckFailed as e:
            return str(e)
        return ""

    check("valid JSON" in fails("not json at all"),
          "malformed JSON is refused in words")
    check("schema" in fails(json.dumps({"schema": 99, "latest": "9.9.9",
                                        "releases": []})),
          "a schema number this build does not know is refused, not guessed")
    check(fails(json.dumps({"schema": 1, "releases": []})),
          "a manifest naming no latest version is refused")


def failures_are_non_events(home: pathlib.Path) -> None:
    """The half that matters: nothing raises, the cache is untouched.

    Everything here runs through the real `Fetcher` with `urlopen`
    replaced, so the conversion from a urllib exception into a caught
    `CheckFailed` is exercised rather than assumed."""
    import urllib.error

    from vori.state import runtime
    from vori.updates import check as chk
    from vori.updates import pen

    runtime.reset()
    pen.reset_for_tests()
    runtime.get()

    # A good check first, so there is something on disk to preserve.
    with _urlopen(Recorder(json.dumps(MANIFEST))):
        out = chk.run_check()
    check(out["outcome"] == "started" and "99.0.0" in out["detail"],
          "a good check reports the version it found")
    local = home / "local.json"
    check(local.exists() and json.loads(local.read_text())["app_update"]
          ["last_seen_version"] == "99.0.0",
          "…and caches it under app_update in local.json")
    before = local.read_bytes()
    slice_before = dict(pen.view())
    check(slice_before["available"] is True and slice_before["latest"] == "99.0.0",
          "…and the slice carries the answer")

    bad = [
        ("a non-200", Recorder(raises=urllib.error.HTTPError(
            chk.MANIFEST_URL, 503, "Service Unavailable", {}, None))),
        ("a timeout", Recorder(raises=TimeoutError())),
        ("a DNS failure", Recorder(raises=urllib.error.URLError(
            "nodename nor servname provided"))),
        ("malformed JSON", Recorder("{ not json")),
        ("an unknown schema", Recorder(json.dumps({"schema": 7,
                                                   "latest": "9.9.9",
                                                   "releases": []}))),
    ]
    for name, rec in bad:
        raised = None
        try:
            with _urlopen(rec):
                out = chk.run_check()
        except Exception as e:  # noqa: BLE001
            raised = e
        check(raised is None, f"{name} raises nothing to the caller")
        check(raised is None and out["outcome"] == "skipped",
              f"…{name} settles as skipped, not error")

    check(local.read_bytes() == before,
          "no failed check touched the cache, byte for byte")
    after = dict(pen.view())
    check(after["latest"] == "99.0.0" and after["available"] is True,
          "…and the update the good check found is still standing")
    check(after["check_error"] is None,
          "…and a background failure set no visible error")

    runtime.reset()
    pen.reset_for_tests()


import contextlib  # noqa: E402


@contextlib.contextmanager
def _urlopen(recorder: Recorder):
    """Replace `urllib.request.urlopen` for the duration. The module's own
    `Fetcher` is left entirely alone, so what is under test is the real
    request it builds and the real exceptions it has to survive."""
    real = urllib.request.urlopen
    urllib.request.urlopen = recorder
    try:
        yield recorder
    finally:
        urllib.request.urlopen = real


def main() -> int:
    print("\n\033[1mthe version check (§2.3-2.4)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        home = pathlib.Path(td) / "vori-home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        try:
            request_shape()
            comparison()
            refusals()
            # The manifest above only carries a darwin artefact, so a host
            # that is not a Mac would be (rightly) told there is no update.
            # These checks are about failure handling, not about which
            # machine this is, so the key is stated rather than inherited.
            from unittest import mock
            from vori.updates import check as chk
            with mock.patch.object(chk, "platform_key",
                                   lambda: "darwin-aarch64"):
                failures_are_non_events(home)
        finally:
            os.environ.pop("VORI_HOME", None)

    CFG.STATE_STORE = False
    n = 35
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
