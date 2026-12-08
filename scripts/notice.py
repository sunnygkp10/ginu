#!/usr/bin/env python3
"""Publish, clear or look at the service notice every installed Ginu reads.

    scripts/notice.py publish [FILE] [--dry-run] [--yes] [--distribution-id ID]
    scripts/notice.py clear           [--dry-run] [--yes] [--distribution-id ID]
    scripts/notice.py show

The notice is one small static object, `releases/notice.json`, on the same
bucket and CloudFront distribution as the update manifest. Installs fetch it at
launch and every half hour (`vori/notices/check.py`); there is no admin panel.
The source of truth is `ops/notice.json` in this repo, so every notice has
history and review.

`publish` validates with the **same parser the app uses**, then holds the file
to the operator-only limits the app does not need: `ends` at most 14 days past
`starts`, nothing already ended, no truncation (a title over 80 characters or a
body over 280 is an error here, where the app would silently cut it), an https
`url`, a known severity, at most three notices, and an id never used before.
Ids are never reused because dismissal is per id: an edited notice under an old
id would stay hidden on every install that already closed it. It prints the
diff against the live file and the card exactly as the app will draw it, then
needs `--yes` or an interactive yes. Publishing is outward-facing.

`clear` uploads `{"schema":1,"notices":[]}` rather than deleting the object, so
there is no 404 ambiguity.

Objects are uploaded with `Cache-Control: max-age=60`, then
`/releases/notice.json` is invalidated. `/releases/*` otherwise has a one-year
immutable cache and the short-TTL exception is not provided (release-runbook),
so without the invalidation a change would be invisible. Even then installs poll
every 30 minutes, so nothing is instant.

`--dry-run` touches nothing: it prints the key, headers and invalidation path it
would use.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(HERE))

from vori.notices import parse  # noqa: E402

KEY = "releases/notice.json"
INVALIDATE = "/releases/notice.json"
CACHE_CONTROL = "max-age=60"
SOURCE = REPO_ROOT / "ops" / "notice.json"
HISTORY = REPO_ROOT / "ops" / "notice-ids.txt"
MAX_DAYS = 14
EMPTY = {"schema": 1, "notices": []}
LAG = ("Not instant: the invalidation takes a minute or two, then installs pick it up "
       "within up to 30 minutes (they poll every half hour, with a little jitter).")


class NoticeError(RuntimeError):
    """A refusal, in words."""


# ── publishing ───────────────────────────────────────────────────────────

class AwsPublisher:
    """The release tooling's own bucket, profile and `aws()` helper, so there
    is one way to reach it."""

    def __init__(self, distribution_id: str | None):
        self.distribution_id = distribution_id

    def preflight(self) -> None:
        if not self.distribution_id:
            raise NoticeError(
                "no CloudFront distribution id, so the object could not be "
                "invalidated and the change would be invisible for a year. "
                "Pass --distribution-id or set VORI_DISTRIBUTION_ID.")

    def put(self, key: str, path: Path, cache_control: str) -> None:
        import release_upload as ru
        ru.aws("s3", "cp", str(path), f"s3://{ru.bucket()}/{key}", "--only-show-errors",
               "--cache-control", cache_control, "--content-type", "application/json")

    def invalidate(self, paths: list[str]) -> None:
        self.preflight()
        import release_upload as ru
        ru.aws("cloudfront", "create-invalidation", "--distribution-id",
               self.distribution_id, "--paths", *paths)

    def describe(self) -> str:
        import release_upload as ru
        return f"s3://{ru.bucket()}/{KEY}"


# ── validation ───────────────────────────────────────────────────────────

def _used_ids(history: Path) -> set[str]:
    try:
        return {ln.strip() for ln in history.read_text().splitlines() if ln.strip()}
    except OSError:
        return set()


def validate(text: str, history: Path, now: datetime) -> list[dict]:
    """The notices as the app will see them, or `NoticeError`. Stricter than
    the app on purpose."""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise NoticeError(f"not valid JSON: {e}") from e
    if not isinstance(data, dict) or data.get("schema") != parse.SCHEMA \
            or not isinstance(data.get("notices"), list):
        raise NoticeError(f'expected {{"schema": {parse.SCHEMA}, "notices": [...]}}')
    raw = data["notices"]
    if len(raw) > parse.MAX_NOTICES:
        raise NoticeError(f"{len(raw)} notices; at most {parse.MAX_NOTICES} are ever shown")
    used = _used_ids(history)
    seen: set[str] = set()
    out: list[dict] = []
    for i, r in enumerate(raw):
        where = f"notice {i + 1}"
        if not isinstance(r, dict):
            raise NoticeError(f"{where} is not an object")
        nid = r.get("id")
        if not isinstance(nid, str) or not nid.strip():
            raise NoticeError(f"{where} has no id")
        where = f"notice {nid!r}"
        if nid in seen:
            raise NoticeError(f"{where}: the id appears twice in this file")
        seen.add(nid)
        if nid in used:
            raise NoticeError(
                f"{where}: this id has already been used. Ids are never reused — "
                "a closed notice stays closed on every install that closed it. "
                "Give the edited notice a new id.")
        if r.get("severity") not in parse.SEVERITIES:
            raise NoticeError(f"{where}: severity must be one of {', '.join(parse.SEVERITIES)}")
        title, body = r.get("title"), r.get("body", "")
        if not isinstance(title, str) or not title.strip():
            raise NoticeError(f"{where}: no title")
        if len(title) > parse.TITLE_MAX:
            raise NoticeError(f"{where}: title is {len(title)} characters; the limit is {parse.TITLE_MAX}")
        if not isinstance(body, str) or len(body) > parse.BODY_MAX:
            raise NoticeError(f"{where}: body must be text of at most {parse.BODY_MAX} characters")
        if "url" in r and not parse._https_url(r["url"]):
            raise NoticeError(f"{where}: url must be an https link")
        starts, ends = parse._time(r.get("starts")), parse._time(r.get("ends"))
        if starts is None:
            raise NoticeError(f"{where}: starts must be an ISO-8601 time with a zone, like 2026-10-06T18:00:00Z")
        if ends is None:
            raise NoticeError(f"{where}: ends is required, as an ISO-8601 time with a zone. "
                              "Nothing is open-ended: a forgotten notice must die by itself.")
        if ends <= starts:
            raise NoticeError(f"{where}: ends must be after starts")
        if ends - starts > timedelta(days=MAX_DAYS):
            raise NoticeError(f"{where}: runs {(ends - starts).days} days; the limit is {MAX_DAYS}")
        if ends <= now:
            raise NoticeError(f"{where}: has already ended")
        # the app's own parser has the last word on what it would show
        shown = parse._one(r, starts)
        if shown is None:
            raise NoticeError(f"{where}: the app would drop this notice")
        out.append(shown)
    return out


def card(n: dict) -> str:
    lines = [f"  SERVICE NOTICE · {n['severity'].upper()} · from: ginu.ai",
             f"  {n['title']}"]
    if n.get("body"):
        lines.append(f"  {n['body']}")
    if n.get("url"):
        lines.append(f"  details → {n['url']}")
    lines.append(f"  (shows {n['starts']} → {n['ends']}"
                 + ("; also a banner on Home" if n["severity"] == "outage" else "") + ")")
    return "\n".join(lines)


def _ids(text: str | None) -> set[str] | None:
    if text is None:
        return None
    try:
        return {str(n.get("id")) for n in json.loads(text).get("notices", [])}
    except (ValueError, AttributeError):
        return None


def diff(live_text: str | None, new_ids: list[str]) -> str:
    live = _ids(live_text)
    if live is None:
        return "  live file not readable from here, so no diff"
    added = [i for i in new_ids if i not in live]
    removed = sorted(live - set(new_ids))
    lines = [f"  + {i}" for i in added] + [f"  - {i}" for i in removed]
    return "\n".join(lines) if lines else "  no change in ids"


def live_text() -> str | None:
    """The live file, fetched exactly as the app does. None when unreadable;
    an empty string when there is no file (a 404)."""
    from vori.notices import check
    try:
        got = check.Fetcher().get(check.URL, check.TIMEOUT_S,
                                  max_bytes=parse.MAX_FILE_BYTES, missing_ok=True)
    except Exception:  # noqa: BLE001
        return None
    return json.dumps(EMPTY) if got is None else got


# ── commands ─────────────────────────────────────────────────────────────

def _push(text: str, args, publisher, confirm, history: Path, ids: list[str]) -> int:
    preflight = getattr(publisher, "preflight", None)
    print(f"\n  upload   {publisher.describe()}  (Cache-Control: {CACHE_CONTROL})")
    print(f"  then     invalidate {INVALIDATE}")
    if args.dry_run:
        print("\n  --dry-run: nothing uploaded, nothing invalidated.")
        return 0
    if preflight:
        preflight()
    if not args.yes and not confirm("\nPublish this to every install? [y/N] "):
        print("  not published.")
        return 1
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "notice.json"
        f.write_text(text, encoding="utf-8")
        publisher.put(KEY, f, CACHE_CONTROL)
    publisher.invalidate([INVALIDATE])
    if ids:
        history.parent.mkdir(parents=True, exist_ok=True)
        with history.open("a", encoding="utf-8") as h:
            h.write("".join(i + "\n" for i in ids))
    print("  done. " + LAG)
    return 0


def cmd_publish(args, publisher, now, history, fetch_live, confirm) -> int:
    path = Path(args.file) if args.file else SOURCE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise NoticeError(f"cannot read {path}: {e}") from e
    shown = validate(text, history, now)
    print(f"{path}: {len(shown)} notice(s) valid.\n")
    for n in shown:
        print(card(n) + "\n")
    print("diff against the live file:")
    print(diff(fetch_live(), [n["id"] for n in shown]))
    return _push(text, args, publisher, confirm, history, [n["id"] for n in shown])


def cmd_clear(args, publisher, now, history, fetch_live, confirm) -> int:
    print("Clearing: every install stops showing notices at its next check.")
    print("diff against the live file:")
    print(diff(fetch_live(), []))
    return _push(json.dumps(EMPTY), args, publisher, confirm, history, [])


def cmd_show(args, publisher, now, history, fetch_live, confirm) -> int:
    text = fetch_live()
    if text is None:
        print("not readable from here (network or server error); an install would change nothing.")
        return 0
    try:
        live = parse.parse_notices(text, now)
    except parse.NoticeFileInvalid as e:
        print(f"an install would ignore this file: {e}")
        return 0
    if not live:
        print("no notice live: an install would show nothing.")
        return 0
    for n in live:
        print(card(n) + "\n")
    return 0


def main(argv: list[str] | None = None, *, publisher=None,
         now: datetime | None = None, history: Path = HISTORY,
         fetch_live: Callable[[], str | None] = live_text,
         confirm: Callable[[str], bool] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("publish", "clear"):
        s = sub.add_parser(name)
        if name == "publish":
            s.add_argument("file", nargs="?", help=f"default {SOURCE.relative_to(REPO_ROOT)}")
        s.add_argument("--dry-run", action="store_true")
        s.add_argument("--yes", action="store_true", help="skip the interactive confirm")
        s.add_argument("--distribution-id", default=None)
    sub.add_parser("show")
    args = p.parse_args(argv)

    import os
    publisher = publisher or AwsPublisher(
        getattr(args, "distribution_id", None) or os.environ.get("VORI_DISTRIBUTION_ID"))
    now = now or datetime.now(timezone.utc)
    confirm = confirm or (lambda prompt: input(prompt).strip().lower() in ("y", "yes"))
    fn = {"publish": cmd_publish, "clear": cmd_clear, "show": cmd_show}[args.cmd]
    try:
        return fn(args, publisher, now, history, fetch_live, confirm)
    except NoticeError as e:
        print(f"refused: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
