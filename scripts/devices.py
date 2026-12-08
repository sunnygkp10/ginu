#!/usr/bin/env python3
"""List audio devices, and warn about the AirPods trap.

    .venv/bin/python scripts/devices.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vori.config import CFG  # noqa: E402


def main() -> int:
    import sounddevice as sd

    default_in, default_out = sd.default.device
    devices = sd.query_devices()

    print("\n\033[1mInputs\033[0m")
    for i, d in enumerate(devices):
        if d["max_input_channels"] > 0:
            mark = " \033[36m← default\033[0m" if i == default_in else ""
            print(f"  [{i}] {d['name']}{mark}")

    print("\n\033[1mOutputs\033[0m")
    for i, d in enumerate(devices):
        if d["max_output_channels"] > 0:
            mark = " \033[36m← default\033[0m" if i == default_out else ""
            print(f"  [{i}] {d['name']}{mark}")

    # The trap: same wireless headset on both sides.
    in_name = devices[default_in]["name"] if default_in is not None else ""
    out_name = devices[default_out]["name"] if default_out is not None else ""
    if in_name and in_name == out_name:
        builtin = next(
            (i for i, d in enumerate(devices)
             if d["max_input_channels"] > 0 and "macbook" in d["name"].lower()),
            None,
        )
        print(f"""
\033[33m  Heads up.\033[0m Your default mic and speaker are both "{in_name}".

  While a wireless headset's mic is open, macOS puts the whole device into
  call-quality mode — and this design holds the mic open for the entire session
  so barge-in works. Kokoro would play through a degraded codec the whole time,
  which is precisely what you don't want when judging it by ear.

  Split them. The headset still plays into your ears, so the built-in mic can't
  hear it — the echo path stays closed and playback stays full quality:
""")
        if builtin is not None:
            print(f"    export VORI_INPUT_DEVICE=\"{devices[builtin]['name']}\"")
        print(f"    export VORI_OUTPUT_DEVICE=\"{out_name}\"\n")
        print("  Wired earphones sidestep it entirely.\n")
    else:
        print(f"""
  Current config:
    input  : {CFG.INPUT_DEVICE or f'system default ({in_name})'}
    output : {CFG.OUTPUT_DEVICE or f'system default ({out_name})'}
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
