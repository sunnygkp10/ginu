#!/usr/bin/env python3
"""Headless speech benchmark: what this machine selected for speech, and
how fast and how well it transcribes. Windows GPU build tasks W17.

    python scripts/bench_stt_role.py [--clips DIR] [--limit N]
    VORI_BACKENDS=stt=ct2 python scripts/bench_stt_role.py      # the control

No audio device, no session: `select.probe()`, `select.choose(stt)`, one
`budget.warm` pass, then every clip in a folder (default
`scripts/fixtures/audio`) through the selected backend. Prints one JSON
object on stdout:

- `target`, and `gpu`: the accelerator verdicts for this target
  (`_accel.describe` and every cached verdict with its probe timings), or
  each provider's not-here sentence ("not Windows" on a Mac);
- `backend`, `device`, `adapter`, and every `tried` candidate with its
  reason (a GPU that was skipped or demoted shows here);
- the warm-up pass, each clip's pass time, the median, and the pooled word
  error rate where `corpus.json` has reference text (the spike's `_words`
  and `_edits`).

**It never claims a GPU it cannot prove.** For an accelerated backend,
`device` is printed as the backend's own device only when the backend's
`verify_device()` confirms the work is on it (for DirectML: both sessions
name the provider in `get_providers()`); otherwise it reads `unverified`
with what was found. Exit 0 whenever it printed a report.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

DEFAULT_CLIPS = HERE / "fixtures" / "audio"


def _clips(folder: Path, limit: int | None):
    """`(id, audio, reference text or None)` for each 16 kHz 16-bit wav."""
    from vori.inference import budget

    refs: dict[str, str] = {}
    corpus = folder / "corpus.json"
    if corpus.is_file():
        for c in json.loads(corpus.read_text()).get("clips", []):
            refs[c.get("wav", "")] = c.get("text", "")
    n = 0
    for wav in sorted(folder.glob("*.wav")):
        try:
            audio, sr = budget.load_fixture_audio(str(wav))
        except Exception as e:                              # noqa: BLE001
            print(f"skipping {wav.name}: {e}", file=sys.stderr)
            continue
        if sr != 16_000:
            print(f"skipping {wav.name}: {sr} Hz", file=sys.stderr)
            continue
        yield wav.stem, audio, refs.get(wav.name) or None
        n += 1
        if limit is not None and n >= limit:
            return


def _gpu_block(target: str) -> dict:
    from vori.inference.backends import _accel

    desc = _accel.describe(target)
    if not desc:
        return {"not_here": _accel.not_here(target)}
    return {**desc, "verdicts": _accel.verdicts(target)}



_FILLERS = {"uh", "um", "uhm", "hmm", "mm", "er", "ah"}


def _words(s: str) -> list[str]:
    """Lower-cased words for WER, punctuation and filler words dropped."""
    s = s.lower().replace("\u2019", "'")
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    return [w for w in s.split() if w not in _FILLERS]


def _edits(ref: list[str], hyp: list[str]) -> int:
    """Word-level Levenshtein distance."""
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1]


def run(folder: Path, limit: int | None) -> dict:
    from vori.inference import budget, roles, select

    hw = select.probe()
    sel = select.choose(roles.STT)
    out: dict = {
        "target": hw.target,
        "hardware_gpu": hw.gpu,
        "gpu": _gpu_block(hw.target),
        "tried": [{"name": t.name, "why": t.why} for t in sel.tried],
        "overridden": sel.overridden,
    }
    if sel.absent:
        out.update(backend=None, absent=sel.reason)
        return out
    backend = sel.backend
    out["backend"] = sel.id or sel.name
    out["adapter"] = getattr(backend, "adapter", "") or ""

    t0 = time.perf_counter()
    try:
        wr = budget.warm({roles.STT: sel})
        m = wr.measurements.get(roles.STT)
        out["warm_s"] = round(m.measured_s, 3) if m else None
    except roles.AcceleratorFailed as e:
        out["warm_failed"] = e.verdict_reason
    out["warm_wall_s"] = round(time.perf_counter() - t0, 3)

    device = getattr(backend, "device", "")
    if roles.is_accelerated(backend):
        verify = getattr(backend, "verify_device", None)
        ok, found = verify() if verify is not None else (False, "no verify_device()")
        out["device"] = device if ok else "unverified"
        out["device_check"] = found
    else:
        out["device"] = device

    clips, passes = [], []
    ref_words = hyp_words = edits = 0
    for cid, audio, ref in _clips(folder, limit):
        t0 = time.perf_counter()
        try:
            text = backend.transcribe(audio, None)
        except Exception as e:                              # noqa: BLE001
            clips.append({"id": cid, "error": f"{type(e).__name__}: {e}"})
            continue
        took = time.perf_counter() - t0
        passes.append(took)
        row = {"id": cid, "audio_s": round(len(audio) / 16_000, 2),
               "pass_s": round(took, 3), "text": text}
        if ref:
            r, h = _words(ref), _words(text)
            e = _edits(r, h)
            row["wer"] = round(e / max(1, len(r)), 4)
            ref_words += len(r)
            hyp_words += len(h)
            edits += e
        clips.append(row)
    out["clips"] = clips
    out["median_pass_s"] = round(statistics.median(passes), 3) if passes else None
    out["wer"] = round(edits / ref_words, 4) if ref_words else None
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clips", type=Path, default=DEFAULT_CLIPS)
    ap.add_argument("--limit", type=int, default=None,
                    help="transcribe only the first N clips")
    a = ap.parse_args()
    print(json.dumps(run(a.clips, a.limit)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
