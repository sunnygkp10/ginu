"""The operator's notice script (service-notice plan, task 6).

A fake publisher, as `release.py`'s tests use: nothing here touches AWS.

    python scripts/test_notice_publish.py
"""

from __future__ import annotations

import io
import json
import pathlib
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import notice as N  # noqa: E402

FAILS: list[str] = []
NOW = datetime(2026, 10, 6, 12, 0, 0, tzinfo=timezone.utc)


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class FakePublisher:
    def __init__(self):
        self.calls: list = []

    def put(self, key, path, cache_control):
        self.calls.append(("put", key, cache_control, pathlib.Path(path).read_text()))

    def invalidate(self, paths):
        self.calls.append(("invalidate", list(paths)))

    def describe(self):
        return "fake"


def notice(**kw):
    base = {"id": "2026-10-06-relay-load", "severity": "warning",
            "title": "Phone connections are slow",
            "body": "Desktop is fine. Reconnecting can take a minute.",
            "starts": "2026-10-06T18:00:00Z", "ends": "2026-10-07T06:00:00Z"}
    base.update(kw)
    return base


def write(d: pathlib.Path, *notices, schema=1) -> pathlib.Path:
    p = d / "notice.json"
    p.write_text(json.dumps({"schema": schema, "notices": list(notices)}))
    return p


def run(argv, *, pub=None, d, live=None, answer="n"):
    pub = pub or FakePublisher()
    out = io.StringIO()
    with redirect_stdout(out):
        rc = N.main(argv, publisher=pub, now=NOW, history=d / "ids.txt",
                    fetch_live=lambda: live, confirm=lambda prompt: answer == "y")
    return rc, pub, out.getvalue()


def refusals(d):
    cases = {
        "an unreadable file": lambda p: p.write_text("{nope"),
        "an unknown schema": lambda p: write(d, notice(), schema=2),
        "a missing end": lambda p: write(d, {k: v for k, v in notice().items() if k != "ends"}),
        "ends not after starts": lambda p: write(d, notice(ends="2026-10-06T18:00:00Z")),
        "more than 14 days": lambda p: write(d, notice(ends="2026-10-21T18:00:01Z")),
        "already ended": lambda p: write(d, notice(starts="2026-10-05T00:00:00Z",
                                                  ends="2026-10-06T11:00:00Z")),
        "an over-long title": lambda p: write(d, notice(title="t" * 81)),
        "an over-long body": lambda p: write(d, notice(body="b" * 281)),
        "an http url": lambda p: write(d, notice(url="http://ginu.ai/status")),
        "an unknown severity": lambda p: write(d, notice(severity="catastrophe")),
        "a blank id": lambda p: write(d, notice(id=" ")),
        "a duplicate id in the file": lambda p: write(d, notice(), notice()),
        "four notices": lambda p: write(d, *[notice(id=f"n{i}") for i in range(4)]),
    }
    for name, make in cases.items():
        p = d / "notice.json"
        make(p)
        rc, pub, out = run(["publish", str(p), "--yes"], d=d)
        check(rc != 0 and pub.calls == [], f"refuses {name}, uploads nothing")
    (d / "ids.txt").write_text("2026-10-06-relay-load\n")
    p = write(d, notice())
    rc, pub, out = run(["publish", str(p), "--yes"], d=d)
    check(rc != 0 and pub.calls == [] and "already been used" in out + "",
          "refuses an id that was used before")
    (d / "ids.txt").unlink()


def main_() -> int:
    with tempfile.TemporaryDirectory() as td:
        d = pathlib.Path(td)
        refusals(d)

        p = write(d, notice(url="https://ginu.ai/status"))
        rc, pub, out = run(["publish", str(p), "--dry-run"], d=d)
        check(rc == 0 and pub.calls == [], "--dry-run uploads nothing")
        check("releases/notice.json" in out and "max-age=60" in out
              and "/releases/notice.json" in out,
              "…but prints the key, the cache header and the invalidation path")
        check("Phone connections are slow" in out and "SERVICE NOTICE" in out
              and "ginu.ai" in out, "…and the card exactly as the app will render it")
        check(not (d / "ids.txt").exists(), "…and records no id as used")

        rc, pub, out = run(["publish", str(p)], d=d, answer="n")
        check(rc != 0 and pub.calls == [], "no --yes and a 'no' at the prompt: nothing goes up")

        rc, pub, out = run(["publish", str(p)], d=d, answer="y")
        kinds = [c[0] for c in pub.calls]
        check(kinds == ["put", "invalidate"], "an interactive yes uploads, then invalidates, in that order")
        put = pub.calls[0]
        check(put[1] == "releases/notice.json" and put[2] == "max-age=60",
              "…to the one key, with Cache-Control: max-age=60")
        check(json.loads(put[3])["notices"][0]["id"] == "2026-10-06-relay-load",
              "…the file as written")
        check(pub.calls[1][1] == ["/releases/notice.json"], "…invalidating exactly that path")
        check("up to 30 minutes" in out or "30 minutes" in out,
              "…and says it is not instant")
        check((d / "ids.txt").read_text().split() == ["2026-10-06-relay-load"],
              "…and remembers the id as used")

        rc, pub, out = run(["publish", str(p), "--yes"], d=d)
        check(rc != 0 and pub.calls == [], "publishing the same id again is refused")

        # diff against what is live
        live = json.dumps({"schema": 1, "notices": [notice(id="old-one")]})
        p2 = write(d, notice(id="new-one"))
        rc, pub, out = run(["publish", str(p2), "--dry-run"], d=d, live=live)
        check("+ new-one" in out and "- old-one" in out, "the diff names ids added and removed")
        rc, pub, out = run(["publish", str(p2), "--dry-run"], d=d, live=None)
        check("not readable" in out or "no live file" in out, "…and says so when the live file cannot be read")

        # clear
        rc, pub, out = run(["clear", "--yes"], d=d)
        check([c[0] for c in pub.calls] == ["put", "invalidate"]
              and json.loads(pub.calls[0][3]) == {"schema": 1, "notices": []},
              "clear uploads the empty list (not a delete), then invalidates")
        rc, pub, out = run(["clear", "--dry-run"], d=d)
        check(pub.calls == [], "clear --dry-run uploads nothing")

        # show
        live = json.dumps({"schema": 1, "notices": [notice(starts="2026-10-06T00:00:00Z")]})
        rc, pub, out = run(["show"], d=d, live=live)
        check(rc == 0 and "Phone connections are slow" in out and pub.calls == [],
              "show renders the live file as the app would, and publishes nothing")
        rc, pub, out = run(["show"], d=d, live=None)
        check(rc == 0 and "no notice" in out.lower() or "not readable" in out.lower(),
              "show says plainly when there is nothing to read")

        # no distribution id: the real publisher refuses before touching S3
        real = N.AwsPublisher(distribution_id=None)
        try:
            real.invalidate(["/releases/notice.json"])
            ok = False
        except N.NoticeError:
            ok = True
        check(ok, "the real publisher refuses to invalidate without a distribution id")

    # the starter file is valid and empty
    starter = HERE.parent / "ops" / "notice.json"
    check(starter.exists() and json.loads(starter.read_text()) == {"schema": 1, "notices": []},
          "ops/notice.json is the empty-list starter")
    print(f"\n  {len(FAILS)} FAILED\n" if FAILS else "\n  all passed\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main_())
