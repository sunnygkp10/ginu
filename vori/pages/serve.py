"""Serving a stored page's HTML (htmlpad design §10.4, task 1.7).

Two doors, both reading only the store, both by id and version:

- **Desk:** `GET /page/<id>/<version>` on the state server
  (`state/server.py` hands the route here). The body is the fragment as
  `text/plain` with `nosniff` and a `default-src 'none'; sandbox` policy,
  so the URL opened directly in a tab shows source text and runs nothing.
  Anything that is not exactly `p-<8 hex>/<1-999>` is a bare 404.
- **Phone:** the `page.html` query over the data channel every client
  already has, the way `scratch.image` serves pixels. The reply carries the
  fragment as numbered string chunks, each its own key of the reply dict —
  `{"n": 3, "0": "…", "1": "…", "2": "…"}` — because `parts.split_reply`
  splits a reply by key and cannot split one long string (assumption A12).

The HTML never rides in the scratchpad slice or a conversation line.
"""
from __future__ import annotations

import re

from . import store

PREFIX = "/page/"
ROUTE = re.compile(r"^(p-[0-9a-f]{8})/([1-9][0-9]{0,2})$")
#: Characters per chunk. A reply part is 8 KB (`state/parts.PART_MAX`);
#: JSON escaping can grow markup, so a chunk stays well under it.
CHUNK = 2048
#: The same policy stored images are served with (`state/server.py`).
CSP = "default-src 'none'; sandbox"


def http_body(route: str) -> bytes | None:
    """The fragment for `/page/<id>/<version>` as UTF-8, or None (a 404
    that does not say why)."""
    if not route.startswith(PREFIX):
        return None
    m = ROUTE.match(route[len(PREFIX):])
    if not m:
        return None
    try:
        return store.load(m.group(1), int(m.group(2))).encode("utf-8")
    except store.PageMissing:
        return None


#: A recorded version's two video assets (the scene cut's player,
#: vori-web/src/pages/video): `/page/<id>/<version>/scenes` and `/audio`.
ASSET = re.compile(r"^(p-[0-9a-f]{8})/([1-9][0-9]{0,2})/(scenes|audio)$")
MIME = {"scenes": "application/json", "audio": "audio/flac"}


def asset(route: str):
    """`(mime, path)` for a video asset route, or None (a bare 404).
    The scene document can be re-cut for the same version, the audio
    cannot; the caller sets caching from the kind."""
    if not route.startswith(PREFIX):
        return None
    m = ASSET.match(route[len(PREFIX):])
    if not m:
        return None
    page_id, version, kind = m.group(1), int(m.group(2)), m.group(3)
    try:
        path = (store.scenes_file if kind == "scenes" else store.audio_file)(page_id, version)
    except store.PageMissing:
        return None
    return kind, MIME[kind], path


_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def byte_range(header: str | None, size: int):
    """`(start, end)` inclusive for a single-range `Range` header, None for
    no header (the whole body), or "bad" for one that cannot be served
    (a 416). Media elements seek with these; Safari plays nothing from a
    server that does not answer them."""
    if not header:
        return None
    m = _RANGE.match(header.strip())
    if not m or (not m.group(1) and not m.group(2)) or size <= 0:
        return "bad"
    if not m.group(1):                      # the last N bytes
        n = int(m.group(2))
        if n <= 0:
            return "bad"
        return max(size - n, 0), size - 1
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else size - 1
    if start >= size or end < start:
        return "bad"
    return start, min(end, size - 1)


def chunked(text: str, size: int = CHUNK) -> dict:
    parts = [text[i:i + size] for i in range(0, len(text), size)] or [""]
    out: dict = {"n": len(parts)}
    for i, part in enumerate(parts):
        out[str(i)] = part
    return out


def register(reg) -> None:
    """`page.html` on the state registry — the phone's door."""
    from pydantic import BaseModel

    from ..state.registry import HandlerError

    class PageParams(BaseModel):
        id: str
        version: int = 1

    @reg.query("page.html", params=PageParams)
    def page_html(p: PageParams):
        try:
            return chunked(store.load(p.id, p.version))
        except store.PageMissing:
            raise HandlerError("not_found", "no such page")
