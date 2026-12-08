"""Does the bundled AEC3 actually cancel? Offline, with no audio device.

`_apm.available()` answers "is a canceller loadable", which is the question
the selector needs and not the one a build needs: a component that imports
and then subtracts nothing would pass it. This runs the real wrapper
(`_apm.open`, the same `_Adapter` the duplex units call) over a synthetic
room — a far-end signal convolved through an impulse response and delayed,
as a speaker into a microphone would deliver it — and measures how far the
cleaned capture sits below the raw one once the filter has converged. It
then plays a near-end talker over the same echo, so a component that
"cancels" by muting everything fails too.

It proves the algorithm and the binding on this CPU, nothing about a room:
no device, no driver, no real acoustic path. `self_check` on the machine is
still the measurement that decides (FR-18).

    python -m vori.platform._apm.selftest                  # whatever BINDINGS finds
    python -m vori.platform._apm.selftest --module PATH    # a freshly built _bundled

Exit 0 when it cancels, 3 when it loads but does not, 4 when no canceller
is loadable at all.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time

import numpy as np

EXIT_OK = 0
EXIT_NOT_CANCELLING = 3
EXIT_NO_CANCELLER = 4

#: AEC3 on a linear synthetic echo reaches 25 dB or more on the machines it
#: was measured on. 15 dB leaves room
#: for a slower CPU path without admitting a filter that has not converged.
MIN_ERLE_DB = 15.0
#: The near-end talker may lose a little to the canceller's suppressor
#: during double talk; losing more than this means it is being muted.
MAX_NEAR_LOSS_DB = 10.0

RATE = 48_000
_BUNDLED = "vori.platform._apm._bundled"


def load_module(path: str) -> None:
    """Install the extension at `path` as `vori.platform._apm._bundled`, so
    `_apm.BINDINGS` finds it first exactly as it would in a built tree."""
    spec = importlib.util.spec_from_file_location(_BUNDLED, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"{path} is not a loadable extension module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.modules[_BUNDLED] = module


def _room(seconds: float, rng) -> tuple[np.ndarray, np.ndarray]:
    """A far-end signal and the echo of it a microphone 30 ms away hears."""
    n = int(RATE * seconds)
    far = rng.standard_normal(n).astype(np.float32) * 0.2
    # Syllable-rate gating, so the filter sees onsets, not stationary noise.
    t = np.arange(n) / RATE
    far *= ((np.sin(2 * np.pi * 3 * t) > 0) * 0.8 + 0.2).astype(np.float32)
    taps = np.zeros(2400, dtype=np.float32)
    taps[0], taps[480], taps[1200] = 0.6, 0.3, -0.15
    taps += (rng.standard_normal(2400) * 0.01
             * np.exp(-np.arange(2400) / 400)).astype(np.float32)
    delay = int(0.030 * RATE)
    echo = np.convolve(far, taps)[:n].astype(np.float32)
    echo = np.concatenate([np.zeros(delay, np.float32), echo[:-delay]])
    return far, echo


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x.astype(np.float64))))) if len(x) else 0.0


def measure(seconds: float = 8.0, seed: int = 1) -> dict:
    """Run the room through `_apm.open` and report what it did.

    Raises `_apm.APMUnavailable` when there is no canceller to run.
    """
    from . import open as apm_open

    rng = np.random.default_rng(seed)
    frame = RATE // 100
    far, echo = _room(seconds, rng)
    n = len(far)
    near = np.zeros(n, np.float32)
    # A near-end talker in the last 1.5 s, over the echo (double talk).
    talk = slice(n - int(1.5 * RATE), n)
    tt = np.arange(talk.stop - talk.start) / RATE
    near[talk] = (0.15 * np.sin(2 * np.pi * 220 * tt)
                  * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * tt))).astype(np.float32)
    capture = echo + near + rng.standard_normal(n).astype(np.float32) * 0.001

    aec = apm_open(RATE, frame)
    try:
        aec.set_stream_delay_ms(30)
        out = np.empty(n, np.float32)
        started = time.perf_counter()
        for i in range(0, n - frame + 1, frame):
            aec.process_render(far[i:i + frame])
            out[i:i + frame] = aec.process_capture(capture[i:i + frame])
        elapsed = time.perf_counter() - started
    finally:
        aec.close()

    # Echo only, after convergence and before the talker starts.
    echo_only = slice(n - int(4.5 * RATE), talk.start)
    erle = 20 * np.log10(_rms(capture[echo_only]) / max(_rms(out[echo_only]), 1e-9))
    # What survives of the talker: the output during double talk, against
    # the talker alone (the residual echo in it only makes this kinder).
    near_loss = 20 * np.log10(_rms(near[talk]) / max(_rms(out[talk]), 1e-9))
    module = sys.modules.get(_BUNDLED)
    return {
        "erle_db": round(float(erle), 2),
        "near_loss_db": round(float(near_loss), 2),
        "realtime_factor": round(elapsed / seconds, 4),
        "component": getattr(module, "UPSTREAM", None) if module else None,
        "cancels": bool(erle >= MIN_ERLE_DB and near_loss <= MAX_NEAR_LOSS_DB),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--module", help="a built _bundled extension to test")
    args = parser.parse_args(argv)
    from . import APMUnavailable, available

    try:
        if args.module:
            load_module(args.module)
    except Exception as e:
        print(f"AEC3 self-test: {args.module} does not load: {e!r}", file=sys.stderr)
        return EXIT_NO_CANCELLER
    ok = available()
    if not ok:
        print(f"AEC3 self-test: {ok.reason}", file=sys.stderr)
        return EXIT_NO_CANCELLER
    try:
        result = measure()
    except APMUnavailable as e:
        print(f"AEC3 self-test: {e}", file=sys.stderr)
        return EXIT_NO_CANCELLER
    print(json.dumps(result))
    if not result["cancels"]:
        print(f"AEC3 self-test: loaded but not cancelling (need ERLE >= "
              f"{MIN_ERLE_DB} dB and near-end loss <= {MAX_NEAR_LOSS_DB} dB)",
              file=sys.stderr)
        return EXIT_NOT_CANCELLING
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
