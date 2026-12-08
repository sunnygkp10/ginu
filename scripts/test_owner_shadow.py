#!/usr/bin/env python3
"""OWNER_SHADOW (tasks 1-3).

Shadow mode's whole job is to watch a score without ever being allowed to
act on it — the report's point is that a real gate has run for a whole
project's worth of drop-log history (2368 rows) without once judging a
speaker, and the obvious shortcut (OWNER_THRESHOLD=-1 while logging) fails
specifically because `verify` returning True still reinforces, walking the
centroid onto whatever is in the room. So the properties worth locking down
here aren't "does it score voices correctly" — `test_owner.py` already
covers the print and the encoder — they're the ones a shortcut could
quietly violate:

- with no print, shadow logs nothing and never enrols one
- a row lands per committed utterance against a guided print
- accept/reject never happens while shadow is on and detection is off,
  no matter how stranger-like the incoming score is
- the print file provably does not change — local OR remote
- the parallel embed (§3.2 task 2) is actually consumed by `_check_owner`,
  not silently recomputed — proven by making the two paths disagree and
  checking which answer wins
- a remote utterance is scored against the print, tagged remote
- no print is ever deleted on session start, however old its file
  (owner-detection spec T1 — this used to assert the opposite)

    .venv/bin/python scripts/test_owner_shadow.py
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-ownershadow-"), "home")

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes  # noqa: E402  — hermetic mic, per-mic plan T6
_owner_fakes.pin_unkeyed_mic()

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"      {detail}")


def unit(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(256).astype(np.float32)
    return v / np.linalg.norm(v)


REMOTE = Transport(source=None, sink=None, text=lambda s: None, display=None)


def resolved_future(value):
    fut: concurrent.futures.Future = concurrent.futures.Future()
    fut.set_result(value)
    return fut


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="vori-owner-shadow-test-")

    # -- owner.log_shadow(): the row itself, never audio, respects incognito -
    saved_path = CFG.OWNER_SHADOW_LOG_PATH
    saved_incognito = CFG.INCOGNITO
    log_path = os.path.join(tmp, "owner-log.jsonl")
    CFG.OWNER_SHADOW_LOG_PATH = log_path
    try:
        owner.log_shadow(2.5, 0.81, "local")
        owner.log_shadow(1.1, 0.42, "remote")
        with open(log_path) as f:
            rows = [json.loads(line) for line in f]
        check("log_shadow appends one row per call", len(rows) == 2, f"{rows}")
        r = rows[0]
        check("a row has no audio in it, only the fields the report names",
              set(r) == {"ts", "voiced_seconds", "score", "audio_path",
                         "accept_070", "accept_060", "mic", "mic_label",
                         "print_mic", "mode"},
              f"{sorted(r)}")
        check("the verdict is computed at the real 0.70/0.60 thresholds",
              r["accept_070"] == (0.81 >= CFG.OWNER_THRESHOLD)
              and r["accept_060"] == (0.81 >= CFG.OWNER_GATE_THRESHOLD))
        check("audio_path is recorded per row",
              rows[0]["audio_path"] == "local" and rows[1]["audio_path"] == "remote")

        CFG.INCOGNITO = True
        owner.log_shadow(3.0, 0.9, "local")
        with open(log_path) as f:
            after = sum(1 for _ in f)
        check("incognito suppresses the write entirely", after == 2, f"rows={after}")
    finally:
        CFG.OWNER_SHADOW_LOG_PATH = saved_path
        CFG.INCOGNITO = saved_incognito

    # -- Session._owner_shadow: score a guided print, log — never write -----
    from vori.session import VoiceSession

    logged: list[tuple] = []
    real_log_shadow = owner.log_shadow
    owner.log_shadow = lambda *a, **kw: logged.append(a)
    sess = None
    try:
        sess = VoiceSession(no_ears=True)
        none_path = os.path.join(tmp, "owner-a.json")
        sess._owner = owner.OwnerPrint(path=none_path)
        # LocalTransport by construction (session.py:386) — the ordinary
        # "session at a MacBook" case.
        check("a fresh session is LocalTransport by default",
              isinstance(sess._active_transport, LocalTransport))

        clip_len = int(CFG.SAMPLE_RATE * 2.5)
        clip = np.zeros(clip_len, dtype=np.float32)
        owner_vec = unit(1)

        for _ in range(5):
            sess._owner_shadow(clip, owner_vec)
        check("no print: shadow never enrols one and logs nothing",
              not logged and not os.path.exists(none_path)
              and sess._owner.status == owner.PRINT_NONE, f"{logged}")

        guided_path = os.path.join(tmp, "owner-guided.json")
        sess._owner = owner.OwnerPrint(path=guided_path)
        sess._owner.install(owner_vec, n=5, loo_median=0.95)
        frozen_bytes = open(guided_path, "rb").read()
        frozen_mtime = os.path.getmtime(guided_path)
        logged.clear()
        sess._owner_shadow(clip, owner_vec)
        check("guided print: exactly one row per committed utterance",
              len(logged) == 1, f"{logged}")
        voiced_seconds, score, audio_path = logged[0]
        check("the row carries voiced seconds, a real score, and the path",
              abs(voiced_seconds - clip_len / CFG.SAMPLE_RATE) < 1e-6
              and score > 0.99 and audio_path == "local",
              f"{logged[0]}")

        logged.clear()
        for vec in (owner_vec, owner_vec, unit(99)):   # matches AND a stranger
            sess._owner_shadow(clip, vec)
        sess._active_transport = REMOTE
        sess._owner_shadow(clip, owner_vec)
        sess._active_transport = LocalTransport(sess)
        check("a mismatched local utterance and a remote one are scored and logged",
              len(logged) == 4 and logged[-1][2] == "remote", f"{logged}")
        check("...and the print file provably does not change, matched or not",
              open(guided_path, "rb").read() == frozen_bytes
              and os.path.getmtime(guided_path) == frozen_mtime)

        # -- shadow never gates, end to end through _check_owner ------------
        saved_verify = CFG.OWNER_VERIFY
        saved_shadow = CFG.OWNER_SHADOW
        CFG.OWNER_VERIFY = False
        CFG.OWNER_SHADOW = True
        real_embed = owner.embed
        try:
            owner.embed = lambda *a, **k: unit(7)  # a "stranger" score
            accept, why = sess._check_owner(clip)
            check("OWNER_SHADOW alone never rejects — the switch decides that",
                  accept is True and why == "open", f"{(accept, why)}")
        finally:
            owner.embed = real_embed
            CFG.OWNER_VERIFY = saved_verify
            CFG.OWNER_SHADOW = saved_shadow

        # -- §3.2 task 2: _check_owner actually joins the parallel future ---
        saved_verify = CFG.OWNER_VERIFY
        CFG.OWNER_VERIFY = True
        real_embed = owner.embed
        try:
            sess._owner_open = False
            match_print = owner.OwnerPrint(path=os.path.join(tmp, "owner-match.json"))
            match_print.install(owner_vec, n=5, loo_median=0.95)
            sess._owner = match_print

            # If `_check_owner` ignored the future and re-embedded serially,
            # it would get WRONG_VEC here and reject. It must not: passing
            # the future is what makes this accept.
            owner.embed = lambda *a, **k: unit(666)  # "WRONG_VEC" — would reject
            accept, why = sess._check_owner(
                clip, embed_future=resolved_future(owner_vec))
            check("_check_owner joins the future rather than re-embedding serially",
                  accept is True, f"{(accept, why)}")

            # And the reverse: no future given falls back to embedding right
            # there, exactly as before this task existed.
            owner.embed = lambda *a, **k: owner_vec
            accept2, why2 = sess._check_owner(clip, embed_future=None)
            check("no future given: falls back to embedding serially, same answer",
                  (accept2, why2) == (accept, why), f"{(accept, why)} vs {(accept2, why2)}")
        finally:
            owner.embed = real_embed
            CFG.OWNER_VERIFY = saved_verify

        # -- Ears.submit_owner_embed: same score as the direct call ---------
        ears = Ears(on_utterance=lambda *a, **k: None,
                     is_output_active=lambda: False, is_busy=lambda: False)
        rng = np.random.default_rng(13)
        speechish = (rng.standard_normal(CFG.SAMPLE_RATE).astype(np.float32) * 0.1)
        serial = owner.embed(speechish, CFG.SAMPLE_RATE)
        if serial is None:
            print("      (encoder unavailable — parallel-embed check skipped, "
                  "same degraded path scripts/test_owner.py already covers)")
        else:
            fut = ears.submit_owner_embed(speechish)
            parallel = fut.result(timeout=10)
            check("the parallel embed yields the same score as the serial path",
                  parallel is not None and owner.similarity(serial, parallel) > 0.999,
                  f"similarity={None if parallel is None else owner.similarity(serial, parallel)}")
    finally:
        owner.log_shadow = real_log_shadow

    # -- session start never deletes a print (spec T1) ----------------------
    # Shadow used to forget any print older than a cut-off on launch and
    # re-enrol silently. Gone: a print survives every restart, shadow on or
    # off, however old its file — guided or legacy.
    saved_shadow = CFG.OWNER_SHADOW
    saved_print_path = CFG.OWNER_PRINT_PATH
    try:
        old = datetime(2026, 8, 17).timestamp()
        stale_path = os.path.join(tmp, "owner-stale.json")
        owner.OwnerPrint(path=stale_path).install(unit(2), n=5, loo_median=0.9)
        os.utime(stale_path, (old, old))
        before = open(stale_path, "rb").read()

        CFG.OWNER_PRINT_PATH = stale_path
        CFG.OWNER_SHADOW = True
        for _ in range(2):
            stale_sess = VoiceSession(no_ears=True)
        check("an old guided print survives two session starts with shadow on",
              os.path.exists(stale_path)
              and open(stale_path, "rb").read() == before
              and stale_sess._owner.status == owner.PRINT_RECORDED,
              f"status={stale_sess._owner.status}")

        legacy_path = os.path.join(tmp, "owner-legacy.json")
        with open(legacy_path, "w") as fh:
            fh.write('{"embedding": %s, "n": 56}' % (unit(3).tolist(),))
        os.utime(legacy_path, (old, old))
        legacy_before = open(legacy_path, "rb").read()
        CFG.OWNER_PRINT_PATH = legacy_path
        legacy_sess = VoiceSession(no_ears=True)
        check("an old legacy print is left alone too — not deleted, not used",
              open(legacy_path, "rb").read() == legacy_before
              and legacy_sess._owner.status == owner.PRINT_LEGACY)
    finally:
        CFG.OWNER_SHADOW = saved_shadow
        CFG.OWNER_PRINT_PATH = saved_print_path

    print()
    if all(_results):
        print(f"  \033[1mowner shadow: {len(_results)} checks\033[0m")
        return 0
    print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m")
    return 1


if __name__ == "__main__":
    sys.exit(main())
