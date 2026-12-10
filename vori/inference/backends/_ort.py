"""The one place onnxruntime is imported, and the one place telemetry dies.

Design §2.4. Not a backend — the leading underscore says so, and
`select.py` never looks at it — but the door every ONNX backend goes
through, so that NFR-8's "telemetry stays disabled on every target" is one
line rather than one line per backend per target.
The line is worth the module. ORT bundles Microsoft's 1DS telemetry SDK,
and its upload worker thread crashes the WHOLE process from C++ — two hard
deaths (SIGABRT in `HttpResponseDecoder`, SIGSEGV in the
SQLite packager), neither of them reachable by a Python `except`, so the
session simply vanished mid-turn with nothing in the log. Nothing in vori
reads that telemetry. The call that turns it off used to sit inside
`turn_model.load()` (`turn_model.py:110`), which meant it protected exactly
one backend and would have had to be remembered again by
`vad_silero_onnx.py` and by every ONNX backend after it.

`disable_telemetry_events()` is process-wide and idempotent, and it is made
once here under a lock, on the first import that asks. A second ONNX
backend arriving later gets the already-quiet runtime for free, which is
the whole point; it does not get a second chance to forget.

The call alone does not stop the uploader thread, which starts with the
import: `vori/__init__.py` sets `ORT_DISABLE_TELEMETRY` for that.

A runtime too old to have the call is not an error — `disable_telemetry_events`
landed in ORT 1.7 and every wheel this project pins is far past it, but a
missing method must not be the thing that stops a turn gate loading. The
`except` is the same one `turn_model.py` had around this call, moved with it.
"""
from __future__ import annotations

import threading

_lock = threading.Lock()
_quiet = False


def runtime():
    """`import onnxruntime`, with telemetry off before it is used.

    Returns the module. Callers hold it for `SessionOptions`,
    `InferenceSession` and the enum values; nothing else in the codebase
    may import onnxruntime (`scripts/check_seam_imports.py`), so this
    function's return value is the runtime, for everyone.
    """
    global _quiet
    import onnxruntime as ort

    if not _quiet:
        with _lock:
            if not _quiet:
                try:
                    ort.disable_telemetry_events()
                except Exception:
                    pass
                _quiet = True
    return ort
