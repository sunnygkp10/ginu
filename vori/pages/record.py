"""The render job (htmlpad design §14.2 build steps 2 to 6, task 3B.6).

`RenderQueue(mouth, busy)` runs recordings one at a time on one worker
thread. For each: plan the narration, then for each sentence **wait until
`busy()` is false** and call `mouth.render_sentence`, then `assemble` and
`store.save_recording`. A render therefore never delays a live reply by
more than the one sentence already in flight, and a failure of any
sentence fails the job with that sentence's text in the reason; nothing
partial is saved (the store writes only after the whole assembly).

The session builds one with `busy = lambda: mouth.is_speaking or
turn_active`. A job is described by a plain dict, readable with `status`,
and handed to the optional `on_done` once it is `done` or `failed`.
"""
from __future__ import annotations

import itertools
import queue
import threading
import time
from typing import Callable

from ..config import CFG
from . import narration, store, timeline

POLL_S = 0.25


class RenderQueue:
    def __init__(self, mouth, busy: Callable[[], bool], *,
                 poll_s: float = POLL_S, log: Callable[[str], None] | None = None):
        self._mouth = mouth
        self._busy = busy
        self._poll = poll_s
        self._log = log or (lambda _m: None)
        self._q: queue.Queue = queue.Queue()
        self._jobs: dict[int, dict] = {}
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="page-render", daemon=True)
        self._thread.start()

    # ---- public --------------------------------------------------------
    def submit(self, page_id: str, version: int, narration_md: str, *,
               titles: dict | None = None, on_done: Callable[[dict], None] | None = None) -> int:
        """Queue a render; returns the job number."""
        n = next(self._ids)
        job = {"job": n, "page": page_id, "version": version, "state": "queued",
               "reason": "", "done": 0, "total": 0, "recorded": None}
        with self._lock:
            self._jobs[n] = job
        self._q.put((n, narration_md, titles or {}, on_done))
        return n

    def status(self, job: int) -> dict | None:
        with self._lock:
            j = self._jobs.get(job)
            return dict(j) if j else None

    def wait(self, job: int, timeout: float = 30.0) -> dict | None:
        """Block until the job finishes (for tests and `--wait` callers)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            s = self.status(job)
            if s is None or s["state"] in ("done", "failed"):
                return s
            time.sleep(0.01)
        return self.status(job)

    def close(self) -> None:
        self._closed.set()
        self._q.put(None)

    # ---- worker --------------------------------------------------------
    def _set(self, n: int, **kw) -> dict:
        with self._lock:
            self._jobs[n].update(kw)
            return dict(self._jobs[n])

    def _run(self) -> None:
        while not self._closed.is_set():
            item = self._q.get()
            if item is None:
                return
            n, md, titles, on_done = item
            try:
                self._render(n, md, titles)
            except Exception as e:      # noqa: BLE001 — a job never kills the worker
                self._set(n, state="failed", reason=str(e) or type(e).__name__)
                self._log(f"page render {n} failed: {e}")
            if on_done is not None:
                try:
                    on_done(self.status(n))
                except Exception as e:  # noqa: BLE001
                    self._log(f"page render callback failed: {e}")

    def _wait_quiet(self) -> None:
        while self._busy():
            if self._closed.is_set():
                raise RuntimeError("render cancelled: the session is closing")
            time.sleep(self._poll)

    def _render(self, n: int, md: str, titles: dict) -> None:
        job = self._set(n, state="running")
        secs = [(s.id, narration.plan(s)) for s in narration.parse(md)]
        total = sum(len(p) for _, p in secs)
        if total == 0:
            raise RuntimeError("the narration has no sentences to record")
        self._set(n, total=total)
        rendered: list[tuple] = []
        for _, planned in secs:
            for p in planned:
                self._wait_quiet()
                try:
                    got = self._mouth.render_sentence(p.text)
                except Exception as e:  # noqa: BLE001
                    raise RuntimeError(f"could not render {p.text[:80]!r}: {e}") from e
                if got is None:
                    raise RuntimeError(f"could not render {p.text[:80]!r}: no audio")
                rendered.append(got)
                self._set(n, done=len(rendered))
        it = iter(rendered)
        rate = int(CFG.TTS_SAMPLE_RATE)
        meta = {"voice": CFG.KOKORO_VOICE, "speed": CFG.SPEECH_SPEED,
                "backend": type(getattr(self._mouth, "_tts", None)).__name__}
        pcm, tl = timeline.assemble(secs, lambda _text: next(it), rate,
                                    titles=titles, meta=meta)
        rec = store.save_recording(job["page"], job["version"], pcm, rate, tl, md)
        self._set(n, state="done", recorded=rec)
