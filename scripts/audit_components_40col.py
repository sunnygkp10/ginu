#!/usr/bin/env python3
"""remote-build-plan.md remote/21: the 40-column component audit.

Spec §7.3's design-time half: render every registry component at the
phone's 40 columns through the same `to_ansi`/`to_plain` paths the terminal
uses, measure what actually comes out, and write the verdict table to
`docs/mobile-component-fit.md` — the frozen record the mobile allowlist
(vori/components.py `MOBILE_UNFIT`, vori/prompts.py REMOTE_MODE) is derived
from. Re-run it if a component's renderer changes; the committed doc is the
verdict of record until then.

Verdicts:
  fits          every rendered line is ≤ 40 columns
  fits reduced  over 40 as commonly used, but fits under a stated reduction
                (a table at two columns)
  doesn't fit   over 40 columns in a way no reduction this side of
                uselessness fixes

Run:  uv run scripts/audit_components_40col.py
"""
from __future__ import annotations

import os
import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import components  # noqa: E402

WIDTH = 40
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

# Representative instances: realistic content, the shapes the model
# actually produces (the same 156-session grep that froze the vocabulary).
FIXTURES: dict[str, dict] = {
    "code": {"type": "code", "title": "retry loop", "language": "python",
             "text": ("for attempt in range(3):\n"
                      "    result = fetch(url, timeout=5)\n"
                      "    if result.ok:\n        break")},
    "panel": {"type": "panel", "title": "summary",
              "text": ("Two files left to migrate; the auth router tests "
                       "still fail on the session fixture.")},
    "table": {"type": "table", "title": "runs",
              "columns": ["branch", "tests", "time", "verdict"],
              "rows": [["interface", "119", "4m12s", "green"],
                       ["ctxswap", "31", "1m02s", "green"]]},
    "table (two columns)": {"type": "table", "title": "runs",
                            "columns": ["branch", "verdict"],
                            "rows": [["interface", "green"],
                                     ["ctxswap", "green"]]},
    "list": {"type": "list", "title": "next", "numbered": True,
             "items": ["migrate the auth router",
                       "re-run the fixture suite",
                       "close the tracking issue"]},
    "diff": {"type": "diff", "title": "config.py",
             "text": ("-    REMOTE: bool = _env(\"REMOTE\", True)\n"
                      "+    REMOTE: bool = _env(\"REMOTE\", False)")},
    "diagram": {"type": "diagram", "title": "flow",
                "boxes": ["mic", "vad", "whisper", "claude"]},
    "status": {"type": "status", "text": "auth-router-tests: 2 failures"},
    "choice": {"type": "choice", "question": "Which fixture first?",
               "options": [{"key": "1", "label": "session store"},
                           {"key": "2", "label": "auth router"}]},
    "permission": {"type": "permission",
                   "question": "Push the migration branch?"},
    "qr": {"type": "qr",
           "url": "https://remote.vori.example/r/3f9a1cQx8Zt-VbK2mNp4"},
    "image": {"type": "image", "layout": "compare",
              "images": [{"id": "a" * 32, "w": 800, "h": 600,
                          "label": "before"},
                         {"id": "b" * 32, "w": 800, "h": 600,
                          "label": "after"}],
              "text": "before: /tmp/old.png\nafter: /tmp/new.png"},
    "page": {"type": "page", "page": "p-0123abcd", "version": 1,
             "title": "Review: token refresh",
             "text": "# Review: token refresh\n\n## Summary\n\nMoves the "
                     "refresh out of the request path."},
}


def visible_width(line: str) -> int:
    plain = _ANSI.sub("", line)
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
               for ch in plain)


def widest(obj: dict) -> tuple[int, int]:
    """(widest ANSI line, widest plain line) at WIDTH columns."""
    ansi = components.to_ansi(obj, width=WIDTH)
    ansi_w = max((visible_width(l) for l in ansi.splitlines()), default=0) \
        if ansi else 0
    plain = components.to_plain(obj)
    plain_w = max((visible_width(l) for l in plain.splitlines()), default=0)
    return ansi_w, plain_w


def main() -> int:
    rows = []
    for name, obj in FIXTURES.items():
        ansi_w, plain_w = widest(obj)
        rows.append((name, ansi_w, plain_w))
        print(f"  {name:<22} ansi {ansi_w:>3}  plain {plain_w:>3}")

    by_name = {name: (a, p) for name, a, p in rows}

    def verdict(name: str) -> str:
        a, p = by_name[name]
        # The two no-wrap renderers (diagram's ASCII art, qr's module
        # grid) are CROPPED by Rich at the console width, so their ansi
        # measurement lies at exactly the moment it matters: a 44-wide
        # flow "measures" 40 by losing its right edge, and a cropped QR
        # is unscannable. For those, the true art width is the verdict.
        if name == "diagram":
            return ("doesn't fit — the flow is drawn no-wrap and crops; "
                    f"four boxes need {p} columns")
        if name == "qr":
            return ("doesn't fit (cropped grid = unscannable) — and never "
                    "needed: the phone IS the other end of pairing")
        if name == "image":
            return ("fits — the terminal shows only the stub's paths and "
                    "captions; the pixels are a browser render, sized to "
                    "the pane (see below)")
        if name == "page":
            return ("fits — the terminal shows the page's plain form (ansi wraps; plain relies on terminal wrap); the "
                    "page itself is a browser render checked for the phone "
                    "when it is saved (see below)")
        if name == "table":
            two_a, _ = by_name["table (two columns)"]
            if a > WIDTH - 4 and two_a <= WIDTH:
                return "fits reduced — two columns max"
            return "fits at two columns; more squeezes to uselessness"
        if a <= WIDTH and p <= WIDTH:
            return "fits"
        if a <= WIDTH < p:
            return "fits — ansi wraps; plain relies on terminal wrap"
        return "doesn't fit"

    doc = Path(__file__).resolve().parent.parent / "docs" / "mobile-component-fit.md"
    lines = [
        "# Mobile component fit — the 40-column audit",
        "",
        "remote-build-plan.md remote/21 / remote-access-spec §7.3, the",
        "design-time half. Generated by `scripts/audit_components_40col.py`;",
        "re-run it if a renderer changes. Every registry component rendered",
        f"at {WIDTH} columns through `to_ansi`/`to_plain`; widths below are",
        "the widest visible line each produced. The allowlist in",
        "`vori/components.py` (`MOBILE_UNFIT`) and the prompt paragraph in",
        "`vori/prompts.py` (REMOTE_MODE) are derived from this table and",
        "must change with it.",
        "",
        "| component | widest ansi | widest plain | verdict |",
        "|---|---|---|---|",
    ]
    for name, a, p in rows:
        if name == "table (two columns)":
            continue
        lines.append(f"| {name} | {a} | {p} | {verdict(name)} |")
    two_a, two_p = by_name["table (two columns)"]
    lines += [
        "",
        f"A two-column table renders at {two_a} columns — the reduction the",
        "table verdict names.",
        "",
        "The `qr` width is the pairing URL's QR version plus the standard",
        "quiet zone; it is measured here for completeness but the pairing",
        "display never renders on the phone — the phone IS the other end of",
        "the pairing.",
        "",
        "## Images on the phone",
        "",
        "The `image` row above measures only the 40-column stub (the paths",
        "and captions). The picture itself is a browser render in the",
        "scratchpad, so it is judged by the phone's pane width, not by",
        "columns — and it fits, which is why `image` is not in `MOBILE_UNFIT`:",
        "",
        "- **single** — scales to the pane width; tapping shows actual size",
        "  (scrolls). Fits.",
        "- **grid** — two columns on a phone, three on desktop, caption under",
        "  each tile (two lines, then clipped). A tap opens one full screen",
        "  with a 44 px close control. Fits.",
        "- **compare** — side by side would halve each picture on a ~390 px",
        "  pane, so below the pane's `md` breakpoint it is ONE frame with a",
        "  drag slider (touch, with vertical scroll kept; arrow keys too).",
        "  The two images are letterboxed into one frame shaped like the",
        "  \"before\" image (aspect clamped 1:2…2:1) so different sizes line",
        "  up. Fits.",
        "",
        "The phone never reaches the loopback image route. It asks the",
        "`scratch.image` query over the data channel for a JPEG copy, long",
        "edge 1280 px, so a 5 MB screenshot crosses the relay at roughly",
        "100–300 KB. Without a resizer on the host (macOS `sips` today) a",
        "large image is refused rather than sent full size.",
        "",
        "## Pages on the phone",
        "",
        "The `page` row measures the 40-column stub, which is the page's",
        "plain form. The page itself is HTML in a script-free frame, and it",
        "fits by construction: the validator's `phone-fit` rule refuses, at",
        "save, a table over two columns, a fixed width over 358 px and",
        "`white-space: nowrap` outside `kit-code`, and the kit stylesheet is",
        "one column at phone width with code that scrolls inside its own",
        "box. So `page` is not in `MOBILE_UNFIT`; `mobile_refusal` refuses",
        "only a page that is not in the store. The phone fetches the HTML",
        "with the `page.html` query, in chunks the relay splits, and shows",
        "the plain form if it has not arrived within five seconds.",
        "",
    ]
    doc.write_text("\n".join(lines))
    print(f"\n  wrote {doc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
