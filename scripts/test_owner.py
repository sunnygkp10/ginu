#!/usr/bin/env python3
"""Owner verification: the print's whole lifecycle, and the abstain rule.

Two layers, deliberately separated. The `OwnerPrint` checks run on synthetic
unit vectors — they test the state machine (guided install, verify, persist,
legacy and unreadable files, the lockout-guard threshold, reset) and none of them need the encoder. The encoder
checks then test only the plumbing this module adds around Resemblyzer: the
shim holds, embeddings come back unit-norm and deterministic, and everything
that makes an embedding meaningless returns None. Whether GE2E separates two
human voices is Resemblyzer's published claim, not something a test against
synthetic audio could honestly measure — the one real measurement we have
(recordings/, same source 0.88, different source 0.57) is in the commit that
picked OWNER_THRESHOLD.

    .venv/bin/python scripts/test_owner.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-owner-"), "home")

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402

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


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="vori-owner-test-")
    path = os.path.join(tmp, "owner.json")

    # -- the print's state machine, no encoder involved ----------------------
    p = owner.OwnerPrint(path=path)
    check("starts with no print", p.status == owner.PRINT_NONE and not p.confident)
    ok, score = p.verify(unit(1))
    check("verify with nothing stored refuses without crashing",
          ok is False and score == 0.0)
    check("verify(None) abstains the same way", p.verify(None) == (False, 0.0))

    me = unit(1)
    p.install(me, n=5, loo_median=0.9)
    check("a guided install is recorded and confident",
          p.status == owner.PRINT_RECORDED and p.confident and p.samples == 5)
    ok, score = p.verify(me)
    check("the recorded voice verifies against itself",
          ok and score > 0.99, f"score={score:.3f}")
    ok, score = p.verify(unit(2))
    check("an unrelated embedding does not verify",
          not ok, f"score={score:.3f} vs threshold {p.threshold():.2f}")
    check("the file carries the guided marker and the enrolment's median",
          '"guided": true' in open(path).read()
          and '"loo_median": 0.9' in open(path).read())

    # Persistence: a new instance on the same path is the same owner.
    p2 = owner.OwnerPrint(path=path)
    check("the print survives a restart",
          p2.status == owner.PRINT_RECORDED and p2.samples == 5
          and p2.recorded_at is not None)
    ok, _ = p2.verify(me)
    check("and still verifies the owner", ok)

    # Lockout guard (review §4): a loose print gates loosely.
    check("threshold is OWNER_THRESHOLD for a tight print",
          abs(p2.threshold() - CFG.OWNER_THRESHOLD) < 1e-6, f"{p2.threshold()}")
    p.install(me, n=5, loo_median=0.78)
    check("threshold is loo_median - margin for a loose print",
          abs(p.threshold() - (0.78 - CFG.OWNER_LOO_MARGIN)) < 1e-4,
          f"{p.threshold()}")

    # Corruption: never fatal, never silently re-enrolled — set aside.
    with open(path, "w") as f:
        f.write("{not json")
    p3 = owner.OwnerPrint(path=path)
    aside = [n for n in os.listdir(tmp) if n.startswith("owner.json.bad-")]
    check("a corrupt print file reads as unreadable, not confident",
          p3.status == owner.PRINT_UNREADABLE and not p3.confident)
    check("...and is set aside as owner.json.bad-<date>, not overwritten",
          not os.path.exists(path) and len(aside) == 1, f"{os.listdir(tmp)}")
    with open(path, "w") as f:
        f.write('{"embedding": [0, 0, 0], "n": 5, "guided": true}')
    p4 = owner.OwnerPrint(path=path)
    check("a zero-norm embedding is unreadable too (review §2.4)",
          p4.status == owner.PRINT_UNREADABLE and not os.path.exists(path))
    saved_incognito = CFG.INCOGNITO
    CFG.INCOGNITO = True
    try:
        with open(path, "w") as f:
            f.write("{not json")
        p5 = owner.OwnerPrint(path=path)
        check("incognito: an unreadable file is reported but not renamed",
              p5.status == owner.PRINT_UNREADABLE and os.path.exists(path))
        try:
            p5.install(me, n=5, loo_median=0.9)
            installed = True
        except OSError:
            installed = False
        check("incognito: a guided print cannot be saved", not installed)
    finally:
        CFG.INCOGNITO = saved_incognito
    os.remove(path)

    # Legacy: a print without the guided marker is never trusted, never moved.
    legacy = '{"embedding": %s, "n": 56}' % (me.tolist(),)
    with open(path, "w") as f:
        f.write(legacy)
    p6 = owner.OwnerPrint(path=path)
    check("a print without the guided marker is legacy, not confident",
          p6.status == owner.PRINT_LEGACY and not p6.confident
          and p6.verify(me) == (False, 0.0))
    check("...and its file is left exactly as it was",
          open(path).read() == legacy)

    p2.reset()
    check("reset forgets the print and the file",
          p2.status == owner.PRINT_NONE and not os.path.exists(path))

    # -- the barge path: a rejection must be seen, never just swallowed ------
    # `_is_own_voice` is what the real deafness bug ran through: while the
    # print was misgated, this branch returned True (treat it as our own
    # echo) and the interruption vanished before an utterance ever existed to
    # log anything about it. The fix isn't "reject correctly" — a threshold
    # can always be wrong — it's that a wrong rejection now has to show up
    # somewhere the owner can see it, at normal verbosity, not buried at DEBUG.
    from vori.session import VoiceSession

    saved_verify = CFG.OWNER_VERIFY
    real_embed = owner.embed
    CFG.OWNER_VERIFY = True
    try:
        embeddings: dict[int, np.ndarray] = {}
        owner.embed = lambda audio, _sr: embeddings.get(id(audio))

        owner_vec, stranger_vec = unit(51), unit(52)
        clip_len = int(CFG.SAMPLE_RATE * 2.5)

        sess = VoiceSession(no_ears=True)
        sess._owner = owner.OwnerPrint(path=os.path.join(tmp, "owner-session.json"))
        sess._owner.install(owner_vec, n=5, loo_median=0.95)

        before_lines = len(sess.ui.lines)
        stranger_clip = np.zeros(clip_len, dtype=np.float32)
        embeddings[id(stranger_clip)] = stranger_vec
        treated_as_echo = sess._is_own_voice(stranger_clip)
        check("a recorded print refuses a mismatched barge (suppresses it)",
              treated_as_echo is True)

        added = sess.ui.lines[before_lines:]
        visible = [text for _, text in added if "not the owner" in text]
        check("...and the refusal is visible at normal verbosity — not DEBUG-only",
              bool(visible), f"lines recorded: {added!r}")

        legacy_path = os.path.join(tmp, "owner-legacy.json")
        with open(legacy_path, "w") as f:
            f.write('{"embedding": %s, "n": 56}' % (owner_vec.tolist(),))
        sess._owner = owner.OwnerPrint(path=legacy_path)
        check("a legacy print never refuses a barge, even with detection forced on",
              sess._is_own_voice(stranger_clip) is not True)
    finally:
        owner.embed = real_embed
        CFG.OWNER_VERIFY = saved_verify

    # -- embed(): everything meaningless is None, never a guess --------------
    sr = CFG.SAMPLE_RATE
    check("embed(None) is None", owner.embed(None, sr) is None)
    check("too-short audio abstains",
          owner.embed(np.zeros(int(sr * 0.05), dtype=np.float32), sr) is None)
    check("a sample rate the pipeline never produces abstains",
          owner.embed(np.zeros(sr, dtype=np.float32), 44100) is None)

    # -- the encoder, if this machine can load it ----------------------------
    rng = np.random.default_rng(7)
    speechish = rng.standard_normal(sr).astype(np.float32) * 0.1
    vec = owner.embed(speechish, sr)
    if vec is None:
        print("      (encoder unavailable — plumbing checks skipped, which is"
              " itself the degraded path working)")
    else:
        check("embeddings are 256-d unit vectors",
              vec.shape == (256,)
              and abs(float(np.linalg.norm(vec)) - 1.0) < 1e-4)
        vec2 = owner.embed(speechish, sr)
        check("the same audio embeds to the same vector",
              owner.similarity(vec, vec2) > 0.999)

    print()
    if all(_results):
        print(f"  \033[1mowner verification: {len(_results)} checks\033[0m")
        return 0
    print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m")
    return 1


if __name__ == "__main__":
    sys.exit(main())
