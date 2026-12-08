"""Reading the service-notice file (service-notice plan, "The file").

A pure function and nothing else: text and a clock in, a list of live
notices out. No network, no disk, no state — which is what lets every
rule below be pinned by a test that never opens a socket.

The file is the operator's one channel to every installed Ginu without a
release, so the rules lean toward *saying nothing*:

- A document this build cannot read — bad JSON, not an object, an unknown
  `schema`, over 32 KB — raises `NoticeFileInvalid`. The caller treats it
  as a failed fetch and changes nothing; it is never a reason to clear a
  notice already showing.
- A single notice that is malformed is dropped on its own. One bad entry
  does not silence the others.
- **`ends` is required.** Nothing open-ended exists, so a notice the
  operator forgot dies by itself. A notice shows only while
  `starts <= now < ends`.
- An unknown `severity` degrades to `info` rather than vanishing: a future
  level should not silence a notice on an old build.
- Text is plain text. It is truncated, never rejected, and never
  interpreted — the renderer shows it literally.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

#: The `schema` number this build understands.
SCHEMA = 1

#: Nothing larger than this is a notice file.
MAX_FILE_BYTES = 32 * 1024

TITLE_MAX = 80
BODY_MAX = 280
MAX_NOTICES = 3

SEVERITIES = ("info", "warning", "outage")


class NoticeFileInvalid(ValueError):
    """The document as a whole could not be read or believed."""


def _time(value: Any) -> datetime | None:
    """An aware ISO-8601 instant, or None. A time with no zone is refused
    rather than guessed at: the operator's evening and a user's evening
    are different hours."""
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _text(value: Any, cap: int) -> str:
    return " ".join(value.split())[:cap] if isinstance(value, str) else ""


def _https_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    u = urlparse(value)
    return value if u.scheme == "https" and u.netloc else ""


def _one(raw: Any, now: datetime) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    nid = _text(raw.get("id"), 120)
    title = _text(raw.get("title"), TITLE_MAX)
    starts_raw, ends_raw = raw.get("starts"), raw.get("ends")
    starts, ends = _time(starts_raw), _time(ends_raw)
    if not (nid and title and starts and ends):
        return None
    if ends <= starts or not (starts <= now < ends):
        return None
    severity = raw.get("severity")
    out = {
        "id": nid,
        "severity": severity if severity in SEVERITIES else "info",
        "title": title,
        "body": _text(raw.get("body"), BODY_MAX),
        "starts": starts_raw.strip(),
        "ends": ends_raw.strip(),
    }
    url = _https_url(raw.get("url"))
    if url:
        out["url"] = url
    return out


def parse_notices(text: str, now: datetime) -> list[dict[str, Any]]:
    """The notices live at `now`, soonest-ending first, at most three.

    `now` is the local clock; a skewed clock is the user's problem and
    `ends` bounds the damage. A naive `now` is read as UTC."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise NoticeFileInvalid(f"the notice file is larger than {MAX_FILE_BYTES} bytes")
    try:
        data = json.loads(text)
    except ValueError as e:
        raise NoticeFileInvalid("the notice file is not valid JSON") from e
    if not isinstance(data, dict):
        raise NoticeFileInvalid("the notice file is not a JSON object")
    if data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool):
        raise NoticeFileInvalid(
            f"the notice file says schema {data.get('schema')!r}; "
            f"this build understands {SCHEMA}")
    raw = data.get("notices")
    if not isinstance(raw, list):
        raise NoticeFileInvalid("the notice file carries no notices list")

    seen: set[str] = set()
    live: list[dict[str, Any]] = []
    for item in raw:
        got = _one(item, now)
        if got is None or got["id"] in seen:
            continue
        seen.add(got["id"])
        live.append(got)
    live.sort(key=lambda x: _time(x["ends"]))
    return live[:MAX_NOTICES]


def revalidate(items: Any, now: datetime) -> list[dict[str, Any]]:
    """Notices read back from the local cache, held to the same rules as
    a fresh fetch. The cache survives a restart and the clock does not
    stop, so what was live when it was written may have ended since."""
    if not isinstance(items, list):
        return []
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    live = [x for x in (_one(i, now) for i in items) if x is not None]
    live.sort(key=lambda x: _time(x["ends"]))
    return live[:MAX_NOTICES]
