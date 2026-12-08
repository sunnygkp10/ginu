"""state/10 — the settings writer: asked-for and learned, never blurred.

    python scripts/test_state_settings.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.rate import SpeechRate  # noqa: E402
from vori.rhythm import Rhythm, Sample  # noqa: E402
from vori.state import runtime, settingspen  # noqa: E402
from vori.volume import OutputVolume  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe settings writer (state/10)\033[0m\n")
    runtime.reset()
    settingspen.reset_for_tests()
    rt = runtime.get()

    with tempfile.TemporaryDirectory() as td:
        # a speed change lands in the slice AND on disk through one call
        rate = SpeechRate(path=os.path.join(td, "speed.json"))
        rate.set_absolute(1.4)
        data, _ = rt.snapshot("settings")
        check(data["speed"]["current"] == 1.4,
              "an instructed speed change reaches the slice")
        check(data["speed"]["min"] == CFG.SPEECH_SPEED_MIN
              and data["voice"] == CFG.KOKORO_VOICE,
              "the seed carries bounds and the voice")
        check(data["provenance"]["speed"] == "instructable"
              and data["provenance"]["adaptive.pause_floor_ms"] == "adaptive",
              "provenance labels asked-for vs learned")

        # a volume change lands in the slice AND on disk through one call —
        # the same shape as speed above, deliberately: OutputVolume follows
        # SpeechRate's persistence pattern exactly.
        volume = OutputVolume(path=os.path.join(td, "volume.json"))
        volume.set_absolute(0.6)
        data, _ = rt.snapshot("settings")
        check(data["volume"]["current"] == 0.6,
              "an instructed volume change reaches the slice")
        check(data["volume"]["min"] == CFG.OUTPUT_VOLUME_MIN
              and data["volume"]["max"] == CFG.OUTPUT_VOLUME_MAX,
              "the seed carries volume's bounds")
        check(data["provenance"]["volume"] == "instructable",
              "provenance marks volume asked-for, not learned")

        # the learned floor lands as adaptive state
        r = Rhythm(prior_path=os.path.join(td, "rhythm.json"))
        # enough accepted samples with real gaps for a recompute
        for _ in range(CFG.RHYTHM_MIN_GAPS):
            tok = r.offer(Sample(gaps_ms=[240.0, 512.0, 736.0, 420.0],
                                 voiced_ms=3000.0, total_ms=4900.0))
            r.accept(tok)
        data, _ = rt.snapshot("settings")
        check(data["adaptive"]["pause_floor_ms"] >= CFG.RHYTHM_MIN_FLOOR_MS,
              f"the learned floor is visible "
              f"({data['adaptive']['pause_floor_ms']} ms)")

        # workercap: seeded from CFG, and a change lands without disturbing
        # the rest of the slice
        data, _ = rt.snapshot("settings")
        check(data["worker_cap"]["current"] == CFG.WORKER_CAP
              and data["worker_cap"]["default"] == CFG.WORKER_CAP_DEFAULT,
              "the seed carries the worker cap and its default")
        settingspen.note_worker_cap(8)
        data, _ = rt.snapshot("settings")
        check(data["worker_cap"]["current"] == 8,
              "a worker cap change reaches the slice")
        check(data["provenance"]["worker_cap"] == "instructable",
              "provenance marks the worker cap asked-for, not learned")

        # flags
        settingspen.note_flag("diagnostics", True)
        settingspen.note_flag("ui.components", True)
        data, _ = rt.snapshot("settings")
        check(data["diagnostics"] is True and data["ui"]["components"] is True,
              "flag changes land (diagnostics, ui.components)")
        check(any(k["keys"] == "ctrl-G" for k in data["keyboard"])
              and any(not k["advertised"] for k in data["keyboard"]),
              "the keyboard map carries bound-vs-advertised")

    CFG.STATE_STORE = False
    runtime.reset()
    settingspen.reset_for_tests()
    n = 12
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
