"""The service-notice fetch, cache and trigger (service-notice plan, task 2).

Driven through the real `Fetcher` with `urlopen` replaced where the shape
of the request matters, and through a fake Fetcher where only the outcome
does — the same two seams the update-check tests use.

    python scripts/test_notices_check.py
"""

from __future__ import annotations

import json
import os
import pathlib
import random
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

FAILS: list[str] = []
NOW = datetime(2026, 10, 6, 12, 0, 0, tzinfo=timezone.utc)


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def notice(**kw) -> dict:
    base = {"id": "relay-load", "severity": "warning",
            "title": "Phone connections are slow", "body": "Desktop is fine.",
            "starts": "2026-10-06T00:00:00Z", "ends": "2026-10-07T00:00:00Z"}
    base.update(kw)
    return base


def doc(*notices, schema=1) -> str:
    return json.dumps({"schema": schema, "notices": list(notices)})


class Recorder:
    """Stands in for `urlopen` and keeps the Request it was handed."""

    def __init__(self, body=None, *, raises=None, status=200):
        self.body, self.raises, self.status = body, raises, status
        self.requests: list = []
        self.reads: list = []

    def __call__(self, req, timeout=None):
        self.requests.append((req, timeout))
        if self.raises is not None:
            raise self.raises
        rec = self

        class _R:
            status = rec.status

            def read(self, n=-1):
                rec.reads.append(n)
                data = (rec.body or "").encode("utf-8")
                return data if n < 0 else data[:n]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return _R()


class Using:
    def __init__(self, rec):
        self.rec = rec

    def __enter__(self):
        self.real = urllib.request.urlopen
        urllib.request.urlopen = self.rec
        return self.rec

    def __exit__(self, *a):
        urllib.request.urlopen = self.real
        return False


def http(code: int):
    return urllib.error.HTTPError("https://x/releases/notice.json", code,
                                  "x", {}, None)


def run(chk, *, body=None, raises=None, status=200):
    with Using(Recorder(body, raises=raises, status=status)):
        return chk.run_check(now=NOW)


def local(home: pathlib.Path) -> dict:
    p = home / "local.json"
    return json.loads(p.read_text()) if p.exists() else {}


def request_shape(chk) -> None:
    rec = Recorder(doc(notice()))
    with Using(rec):
        chk.run_check(now=NOW)
    req, timeout = rec.requests[0]
    url = req.full_url
    check(url == f"{CFG.RELEASES_BASE_URL}/releases/notice.json",
          "the URL is one static object on the releases host")
    check("?" not in url and req.data is None and req.get_method() == "GET",
          "a plain GET: no query, no body")
    headers = {k.lower(): v for k, v in req.header_items()}
    check(headers == {"user-agent": "vori-update-check"},
          "the header set is exactly the update check's: one fixed User-Agent")
    from vori import __version__
    blob = url + json.dumps(headers)
    check(__version__ not in blob and sys.platform not in blob
          and "arm64" not in blob and "aarch64" not in blob,
          "no vori version, OS or architecture in the request")
    check(timeout == 5 and len(rec.requests) == 1,
          "five seconds, one attempt, no retry")
    check(rec.reads and rec.reads[0] == 32 * 1024 + 1,
          "the read is capped at 32 KB (+1 to detect an overrun)")

    from vori.updates import check as upd
    rec2 = Recorder("{}")
    with Using(rec2):
        upd.Fetcher().get(upd.MANIFEST_URL, upd.TIMEOUT_S)
    check(rec2.reads[0] == upd.MAX_BYTES + 1,
          "the update check's own cap is unchanged by the widening")


def outcomes(chk, home: pathlib.Path) -> None:
    out = run(chk, body=doc(notice()))
    check(out["outcome"] == "started" and "1" in out["detail"],
          "a good fetch reports how many notices are live")
    rec = local(home).get("service_notice", {})
    check([x["id"] for x in rec.get("list", [])] == ["relay-load"],
          "…and caches the validated list under service_notice in local.json")
    check(bool(rec.get("checked_at")), "…with when it was checked")
    check([x["id"] for x in chk.cached(NOW)] == ["relay-load"],
          "an offline restart reads the cache back")
    before = (home / "local.json").read_bytes()

    failures = {
        "500": dict(raises=http(500)),
        "403": dict(raises=http(403)),
        "timeout": dict(raises=TimeoutError()),
        "dns": dict(raises=urllib.error.URLError("nodename nor servname")),
        "garbage": dict(body="<html>captive portal</html>"),
        "schema 2": dict(body=doc(notice(), schema=2)),
        "array": dict(body="[]"),
        "oversize": dict(body=doc(notice(body="x" * 40_000))),
        "not utf-8": None,
    }
    for name, kw in failures.items():
        if kw is None:
            continue
        out = run(chk, **kw)
        check(out["outcome"] == "skipped",
              f"{name}: settles as skipped, never error")
        check((home / "local.json").read_bytes() == before,
              f"{name}: the cache is left exactly as it was")

    # a notice that expired while offline is not shown from the cache
    later = datetime(2026, 10, 7, 0, 0, 0, tzinfo=timezone.utc)
    check(chk.cached(later) == [], "an expired cached notice is never shown")
    early = datetime(2026, 10, 5, 0, 0, 0, tzinfo=timezone.utc)
    check(chk.cached(early) == [], "…nor one that has not started")

    out = run(chk, body=doc())
    check(out["outcome"] == "started"
          and local(home)["service_notice"]["list"] == [],
          "a successful fetch with an empty list clears the cache")
    run(chk, body=doc(notice()))
    out = run(chk, raises=http(404))
    check(out["outcome"] == "started"
          and local(home)["service_notice"]["list"] == [],
          "a 404 means no notice file: it clears, it is not a failure")
    run(chk, body=doc(notice()))
    out = run(chk, body=doc(notice(ends="2026-10-06T11:00:00Z")))
    check(local(home)["service_notice"]["list"] == [],
          "a fetched notice that has already ended is not cached")
    check(out["outcome"] == "started", "…and that is still a good fetch")


def neighbours_survive(chk, home: pathlib.Path) -> None:
    p = home / "local.json"
    d = local(home)
    d["app_update"] = {"dismissed_version": "0.9.0"}
    p.write_text(json.dumps(d))
    run(chk, body=doc(notice()))
    check(local(home).get("app_update") == {"dismissed_version": "0.9.0"},
          "writing the cache leaves a neighbour's key alone")


def silence(chk) -> None:
    from vori import ui

    events: list = []
    real = ui.event
    ui.event = lambda kind, text, level=1, **kw: events.append((kind, text))
    try:
        for kw in (dict(raises=http(503)), dict(raises=TimeoutError()),
                   dict(body="garbage"), dict(body=doc(notice()))):
            run(chk, **kw)

        class Boom:
            def get(self, *a, **k):
                raise RuntimeError("a bug, not a network")
        out = chk.run_check(fetcher=Boom(), now=NOW)
        check(out["outcome"] == "skipped",
              "even an unexpected exception is caught and skipped")
    finally:
        ui.event = real
    check(events == [], "no ui.event, speech or toast on any path")

    import inspect
    src = inspect.getsource(chk)
    imports = " ".join(ln for ln in src.splitlines()
                       if ln.lstrip().startswith(("import ", "from ")))
    check("mouth" not in imports.lower() and "transcript" not in imports.lower()
          and "ui.event" not in src and ".say(" not in src,
          "nothing in the module reaches the mouth or the transcript")


def fake_fetcher(chk, home: pathlib.Path) -> None:
    calls: list = []

    class F:
        def get(self, url, timeout_s, max_bytes=None, missing_ok=False):
            calls.append((url, timeout_s, max_bytes, missing_ok))
            return None

    out = chk.run_check(fetcher=F(), now=NOW)
    check(calls == [(chk.URL, 5, 32 * 1024, True)],
          "the injected Fetcher is asked with the cap and 404-is-empty")
    check(out["outcome"] == "started", "None from the Fetcher is a clear")


def jitter_and_schedule(chk) -> None:
    rng = random.Random(1)
    vals = [chk.jitter_s(rng) for _ in range(500)]
    check(all(0 <= v <= 120 for v in vals) and max(vals) > 60 and min(vals) < 60,
          "jitter stays within 0-120 s and actually spreads")

    started: list = []

    class T:
        def __init__(self, delay, fn):
            started.append(delay)
            self.daemon = False

        def start(self):
            started.append("start")

    real = chk._Timer
    chk._Timer = T
    try:
        out = chk.run_scheduled()
        check(out["outcome"] == "started" and started[-1] == "start"
              and 0 <= started[0] <= 120,
              "the periodic callback hands the fetch to a jittered timer "
              "rather than holding the engine thread")
        started.clear()
        chk.launch_check()
        check(chk.LAUNCH_DELAY_S <= started[0] <= chk.LAUNCH_DELAY_S + 120,
              "the launch fetch waits a few seconds plus jitter, off the "
              "boot path")
    finally:
        chk._Timer = real


def registered() -> None:
    from vori import triggers as engine
    from vori.notices import check as chk
    import yaml

    engine.unregister_system_trigger(chk.SLUG)
    chk.register()
    path = (pathlib.Path(os.environ["VORI_HOME"]) / "vault" / "extensions"
            / "triggers" / f"{chk.SLUG}.yaml")
    check(path.exists(), "register() seeds the trigger definition")
    env = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    src = env.get("trigger_source") or {}
    check(src.get("kind") == "schedule" and src.get("interval_s") == 1800
          and src.get("catch_up") is True,
          "…a 30 minute schedule with catch_up")
    check(env.get("system") is True, "…locked")
    cb = engine._system_callbacks.get(chk.SLUG)
    check(cb is not None and cb[1] == "notices",
          "the callback is registered, owned by `notices`")
    check("notices" in (env.get("action") or {}).get("verb", ""),
          "…and its action names its own work")
    engine.unregister_system_trigger(chk.SLUG)

    src_txt = (pathlib.Path(__file__).resolve().parent.parent
               / "vori" / "session.py").read_text(encoding="utf-8")
    check("notices_check.register()" in src_txt
          and src_txt.index("notices_check.register()")
          < src_txt.index("ext_boot.start_triggers()"),
          "vori/session.py registers it before the engine starts")


def main() -> int:
    print("\n\033[1mthe service-notice fetch\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        home = pathlib.Path(td) / "vori-home"
        (home / "vault").mkdir(parents=True)
        os.environ["VORI_HOME"] = str(home)
        was = CFG.TRIGGERS
        CFG.TRIGGERS = True
        was_diag = CFG.DIAGNOSTICS
        CFG.DIAGNOSTICS = False
        try:
            from vori.notices import check as chk
            request_shape(chk)
            outcomes(chk, home)
            neighbours_survive(chk, home)
            silence(chk)
            fake_fetcher(chk, home)
            jitter_and_schedule(chk)
            registered()
        finally:
            CFG.TRIGGERS = was
            CFG.DIAGNOSTICS = was_diag
            os.environ.pop("VORI_HOME", None)
    CFG.STATE_STORE = False
    print(f"\n  {len(FAILS)} FAILED\n" if FAILS else "\n  all passed\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
