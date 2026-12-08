"""platform-independence T1.8 — the phrase-cache key carries the backend id.

§2.7, FR-6: a phrase synthesised by one backend must never be served once a
different backend is active. The check that matters is the NEGATIVE one —
same phrase, same voice, same speed, different `CFG.TTS_BACKEND` — must MISS
the cache. A test that only proves a same-backend hit is not evidence here;
it would pass identically against the pre-T1.8 key, which had no backend
segment at all and would happily hand kokoro_onnx a file kokoro_torch wrote.

    python scripts/test_mouth_phrase_cache_backend.py
"""
from __future__ import annotations

import os
import pathlib
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.mouth import Mouth  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe phrase-cache key carries the backend id (T1.8, §2.7, FR-6)\033[0m\n")

    m = Mouth()
    text = "Still searching."

    original_backend = CFG.TTS_BACKEND
    original_cache_dir = Mouth._DISK_CACHE
    tmp = tempfile.mkdtemp(prefix="vori-tts-cache-test-")
    Mouth._DISK_CACHE = tmp
    try:
        CFG.TTS_BACKEND = "kokoro_torch"
        path_a = m._disk_path(text)

        CFG.TTS_BACKEND = "kokoro_onnx"
        path_b = m._disk_path(text)

        # The negative case: same text, same voice, same speed, only the
        # backend id differs. Against the pre-T1.8 key (`<voice>/<hash>.npy`,
        # no backend in it at all) path_a and path_b are byte-identical —
        # this check goes red on that key, which is the point.
        check(path_a != path_b,
              "same phrase, different backend id -> different cache path "
              "(a backend switch MISSES, it never replays the other backend's audio)")
        check(os.path.dirname(path_a) != os.path.dirname(path_b),
              "the directories themselves differ, not just incidental hash noise")
        check("kokoro_torch" in path_a.split(os.sep) and "kokoro_onnx" in path_b.split(os.sep),
              "the backend id is a real path segment, not folded into the hash where a collision could hide it")

        # The scenario `prime()` actually faces: a phrase written to disk by
        # one backend must not be found once a different backend is active.
        import numpy as np

        CFG.TTS_BACKEND = "kokoro_torch"
        write_path = m._disk_path(text)
        os.makedirs(os.path.dirname(write_path), exist_ok=True)
        np.save(write_path, np.zeros(4, dtype=np.float32))
        check(os.path.exists(write_path), "setup: the kokoro_torch write landed where expected")

        CFG.TTS_BACKEND = "kokoro_onnx"
        read_path = m._disk_path(text)
        check(not os.path.exists(read_path),
              "a phrase primed under kokoro_torch is NOT found on disk once kokoro_onnx is active "
              "(this is the check that would have caught the bug: a stale-backend disk hit)")

        # And the positive case, once, so a regression that makes every
        # lookup miss (e.g. a stray uuid in the key) is caught too.
        CFG.TTS_BACKEND = "kokoro_torch"
        check(os.path.exists(m._disk_path(text)),
              "the SAME backend still finds its own file — this isn't just breaking every lookup")
    finally:
        CFG.TTS_BACKEND = original_backend
        Mouth._DISK_CACHE = original_cache_dir
        shutil.rmtree(tmp, ignore_errors=True)

    n = 6
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
