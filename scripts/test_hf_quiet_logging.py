#!/usr/bin/env python3
"""sttfetch bugfix — huggingface_hub's own logging stays off the terminal.

A real Windows install saw an "unauthenticated requests" notice from
huggingface_hub print straight to the terminal during onboarding's
"warming up" stage — the library's own logger, propagating to Python's
root logger, which has a last-resort handler that writes anything at
WARNING or above to stderr by default.

`vori.inference.backends._hf.quiet_hub_logging()` mutes it: a handler that
forwards to the machine channel instead, and `propagate = False` to cut the
walk to root. Guards:

  - a warning logged on `huggingface_hub` (or a sub-logger of it, the real
    shape `huggingface_hub.file_download` etc. log under) reaches the
    machine channel
  - it does NOT reach the root logger's handlers (nothing prints to
    stderr/stdout as a side effect of logging on that name)
  - calling it twice is a no-op (idempotent, matching `_ort.runtime()`'s
    own guard)

That mute still missed one message on a real Windows install: "Warning:
You are sending unauthenticated requests to the HF Hub. Please set a
HF_TOKEN…", printed straight to the terminal during onboarding's "warming
up" stage. `huggingface_hub==1.27.0` (the pinned version) puts it there
itself — an anonymous `resolve` response from huggingface.co carries an
`X-HF-Warning` header, and the library's own `_warn_on_warning_headers`
(`huggingface_hub/utils/_http.py`) logs it verbatim via `logging.getLogger
("huggingface_hub.utils._http")`, a plain `logger.warning()` call, not
`warnings.warn` and not `print`. It escapes the mute above because nothing
on the Windows/Linux weight-fetch path ever calls it: `weights.py` never
imports `huggingface_hub` (T3 forbids it at runtime), so it never had a
door to that logger — and even calling `quiet_hub_logging()` there
wouldn't have been enough, since `huggingface_hub`'s own `_configure_
library_root_logger()` unconditionally attaches its own `StreamHandler`
straight onto `"huggingface_hub"` the moment `faster_whisper` imports it,
regardless of anything already muted.

`vori.inference.weights._quiet_unauthenticated_warning()` fixes that at
the fetch site: a `logging.Filter` on the exact originating logger, which
`Logger.handle()` checks before a record ever gets to walk up to a
parent's handlers — so it holds regardless of whether huggingface_hub's
own handler gets attached before this runs, after, or never. Guards:

  - the exact notice, logged on its real channel
    (`huggingface_hub.utils._http`), never reaches a handler
  - a different, real message on that same logger still gets through —
    this is a targeted drop, not a muted logger
  - calling it twice is a no-op

Run:  python scripts/test_hf_quiet_logging.py
"""
from __future__ import annotations

import io
import logging
import pathlib
import sys
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def _check_weights_fetch_site() -> None:
    """The one message `quiet_hub_logging()` above never sees, dropped at
    its real channel by `weights._quiet_unauthenticated_warning()`."""
    from vori.inference import weights as weights_mod

    # A handler on the originating logger itself, not root: `Logger.handle()`
    # checks this logger's own filter before `callHandlers` ever runs, on
    # this logger's own handlers first and only then a parent's — so this
    # sits exactly where the real notice is emitted, and it is not at the
    # mercy of `"huggingface_hub"`'s `propagate` flag, which the earlier
    # check above has already flipped to `False` in this same process.
    logger = logging.getLogger(weights_mod._HF_UNAUTH_LOGGER)
    captured = io.StringIO()
    handler = logging.StreamHandler(captured)
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)

    try:
        weights_mod._quiet_unauthenticated_warning()

        logger.warning(
            "Warning: You are sending unauthenticated requests to the HF "
            "Hub. Please set a HF_TOKEN to enable higher rate limits and "
            "faster downloads.")
        check("the real notice, on its real channel "
              f"({weights_mod._HF_UNAUTH_LOGGER}), never reaches a handler",
              captured.getvalue() == "",
              repr(captured.getvalue()))

        logger.warning("HTTPSConnectionPool: Max retries exceeded")
        check("a real transfer error on the same logger is not swallowed",
              "Max retries exceeded" in captured.getvalue(),
              repr(captured.getvalue()))

        print("\ncalling weights.py's mute again is a no-op")
        before = len(logger.filters)
        weights_mod._quiet_unauthenticated_warning()
        after = len(logger.filters)
        check("no second filter was added", before == after,
              f"{before} -> {after}")
    finally:
        logger.removeHandler(handler)


def main() -> int:
    from vori.inference.backends import _hf

    # A from-scratch root handler, the same shape logging's own last-resort
    # stderr handler has, so this test does not depend on whatever handlers
    # happen to be configured in this process already.
    root = logging.getLogger()
    captured_root = io.StringIO()
    root_handler = logging.StreamHandler(captured_root)
    root.addHandler(root_handler)
    root.setLevel(logging.WARNING)

    try:
        records = []
        with mock.patch("vori.storage.machine.record",
                        side_effect=lambda kind, text, **kw: records.append(text)):
            _hf.quiet_hub_logging()

            logger = logging.getLogger("huggingface_hub.file_download")
            logger.warning("unauthenticated requests are rate limited")

        check("the warning reached the machine channel",
              any("unauthenticated requests" in r for r in records),
              str(records))
        check("…tagged with its source",
              any(r.startswith("[huggingface_hub]") for r in records),
              str(records))
        check("nothing reached the root logger's own handler "
              "(the terminal, in a real process)",
              captured_root.getvalue() == "",
              repr(captured_root.getvalue()))

        print("\ncalling it again is a no-op")
        before = len(logging.getLogger("huggingface_hub").handlers)
        _hf.quiet_hub_logging()
        after = len(logging.getLogger("huggingface_hub").handlers)
        check("no second handler was added", before == after,
              f"{before} -> {after}")
    finally:
        root.removeHandler(root_handler)

    print()
    _check_weights_fetch_site()

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
