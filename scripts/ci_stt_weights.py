"""CI helper: fetch the speech-to-text weights the offline suite needs.

The Linux job in .github/workflows/platform-ci.yml runs on a fresh runner
with no weights, so the handful of tests that need a real stt/ct2 model
(test_wake_prompt, test_stt_ct2, test_transport_seam, test_asr_budget,
test_inference_backends, the Whisper half of test_remote_audio) fail
there. This fetches exactly that model and nothing else, through the
app's own fetcher (`vori.inference.weights.prefetch`), into a directory the
workflow caches.

  ci_stt_weights.py key     print the cache key for the model identity
  ci_stt_weights.py fetch   fetch into $VORI_HOME (a no-op when cached)

The key is a hash of the model's repo, file names, sizes and sha256s as
`weights.py` records them, so a model bump changes the key and the old
cache simply stops being restored -- nobody has to remember to edit the
workflow. `fetch` also writes the tier into `$VORI_HOME/local.json` so
the app resolves `small` (~486 MB) rather than its no-measurement default
of `turbo` (~1.6 GB); `run_offline_tests.py` copies that file, and links
the models tree, into each seeded test's sandboxed home.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori.inference import tier as tier_mod  # noqa: E402
from vori.inference import weights  # noqa: E402

TIER = tier_mod.SMALL


def _rows() -> list[tuple[str, str, int]]:
    repo = weights._CT2_HF_REPO[TIER]
    return sorted((f"{repo}/{name}", sha, size)
                  for name, size, sha in weights._CT2_FILES[TIER])


def key() -> str:
    digest = hashlib.sha256(json.dumps(_rows()).encode()).hexdigest()[:16]
    return f"stt-ct2-{TIER}-{digest}"


def fetch() -> None:
    if not os.environ.get("VORI_HOME"):
        sys.exit("ci_stt_weights: VORI_HOME must be set (it is the cache root)")
    if tier_mod.read() is None:
        tier_mod._persist(tier_mod.TierState(
            tier=TIER, reason=tier_mod.REASON_NO_MEASUREMENT,
            target="", accelerated=False, measured_s=None,
            measured_at=time.time(), trigger=tier_mod.TRIGGER_FIRST_BOOT))
    weights.prefetch(include_fallback=True)
    missing = [name for name, size, _sha in weights._CT2_FILES[TIER]
               if not (weights._weight_path("stt", "ct2", TIER, name).is_file()
                       and weights._weight_path("stt", "ct2", TIER, name)
                       .stat().st_size == size)]
    if missing:
        sys.exit(f"ci_stt_weights: not on disk after prefetch: {missing} "
                 "(is faster_whisper installed? the fetch is gated on it)")
    print(f"stt/ct2/{TIER} weights ready under {os.environ['VORI_HOME']}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) == 2 else ""
    if cmd == "key":
        print(key())
    elif cmd == "fetch":
        fetch()
    else:
        sys.exit(__doc__)
