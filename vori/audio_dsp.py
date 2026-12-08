"""Audio-block helpers shared by every playback leg.

`normalize_sentence` is one loudness stage upstream of every sink: before it,
loudness was recovered by two separate flat +9 dB
stages (`REMOTE_REPLY_GAIN_DB` in `vori/remote/audio.py`, `LOCAL_REPLY_GAIN_DB`
in `vori/mouth.py`), each guessing at Kokoro's headroom from one measured
sentence and each pushed through a memoryless per-sample tanh knee when a
loud passage arrived — which is waveshaping (distortion), not limiting, and
whatever it recovered was locked to the shape of that one measurement, not
the sentence actually being said. Both stages are gone; this is the one
place loudness gets set, upstream of every sink (`vori/mouth.py`'s
`_synth_loop`, before the play queue splits toward the Mac's own speaker,
`RemoteSink` or `BrowserSink`), per sentence, because Kokoro hands sentences
over whole — a look-ahead limiter needs the entire buffer in hand, which is
exactly what a per-block stage never had.
"""
from __future__ import annotations

import math

import numpy as np

# The numbers: speech
# normalised to about -14 dBFS RMS (roughly -14 LUFS for speech), peaks
# held at -1 dBFS. -1 dBFS is given in the fix as the literal linear value
# 0.89 (20*log10(0.89) = -1.01 dB) rather than derived, so the ceiling used
# here is that number, not a recomputed one.
#
# Raised to -10.0 for loudness (over the remote phone leg — and a car stereo,
# whose own knob can always be
# turned down, so there's no reason to hold the source back — at full
# volume, wanted clearly louder; `/volume` past 1.0 couldn't give it
# without clipping, see MAX_OUTPUT_GAIN below and Mouth._apply_gain). This
# is the ONE loudness stage every leg shares (see the module docstring),
# so the raise reaches all of them the same way, not just one route.
# -10 was picked by measuring, not assuming: real Kokoro sentences run
# through `normalize_sentence` at a few candidate targets (script run, not
# committed) show the ACHIEVED post-limiter RMS falling well short of the
# nominal target — a real sentence's crest factor (pre-limiter peak-to-RMS,
# ~20+ dB measured) is much wider than the synthetic test fixture below's, so
# the look-ahead limiter is doing real, continuous work, not just catching
# brief syllable spikes. At -14 (old) three real sentences landed at
# -15.3/-14.8/-16.4 dBFS actual; pushed to -10 they land at roughly
# -13.9/-13.0/-15.9 — a genuine ~1.4-1.9 dB gain. Past -10 the curve goes flat
# fast (at -6 the same three sentences only reach -13.4/-12.6/-15.8 — another 4
# nominal dB bought under 0.3 dB of real loudness) because the ceiling is
# already governing most of the sentence, not just its peaks; every dB past
# here is spent on deeper reduction, not on level anyone can hear. -10 sits
# right at that elbow: essentially all of what -14's headroom was leaving on
# the table, without asking the limiter to fight a losing battle for nothing. See
# _RELEASE_MS below for the limiter-side half of "carry it cleanly."
TARGET_RMS_DBFS = -10.0
TARGET_RMS = 10.0 ** (TARGET_RMS_DBFS / 20.0)
PEAK_CEILING = 0.89

# `Mouth._apply_gain`'s ceiling on CFG.OUTPUT_VOLUME (the `/volume` knob),
# applied AFTER normalize_sentence has already spent the limiter's headroom
# getting the sentence to TARGET_RMS_DBFS under PEAK_CEILING. A block
# leaving normalize_sentence never peaks above PEAK_CEILING, so a flat
# multiply is safe exactly up to the point that would put that peak back at
# 1.0 — beyond it, the ONLY way to add gain without clipping is a second
# limiting stage, and running one here, per ~43 ms block with no look-ahead
# (see the module docstring on why a per-block stage can't be a real
# limiter), would be exactly the memoryless-tanh waveshaping this file
# exists to replace. So `/volume` is capped here instead of distorted:
# above this multiplier the knob stops adding level rather than adding
# clipping. This is what made OUTPUT_VOLUME 2.0 distort.
MAX_OUTPUT_GAIN = 1.0 / PEAK_CEILING

# How long the limiter looks ahead of a sample before letting it get loud,
# and how long it holds the reduction after one, in milliseconds. Together
# they turn `soft_limit`'s old problem — a knee that has to react the
# instant a sample arrives, and so has to shape EVERY loud sample, sentence
# after sentence, in the same fixed way — into an envelope: the buffer is
# already whole by the time this runs, so the exact reduction a peak needs
# is known before any sample of it is written, and it only has to apply to
# the peak's own short window rather than to the sentence's overall level.
_LOOKAHEAD_MS = 5.0
# Shortened from 60.0 with the -14 -> -10 dBFS move above, measured rather
# than guessed (same sweep as TARGET_RMS_DBFS). At -10, real
# sentences need reduction almost continuously, not just on brief spikes —
# a real 'loud' sentence spends over a third of its length below gain 0.9
# even at the old 60 ms release. Releasing faster lets the gain climb back
# toward the target in the gaps between syllables instead of sitting low
# across them, which is what makes limiting read as dense rather than
# lost: the same measured sentences gained ~0.2-0.4 dB of real RMS at 40 ms
# versus 60 ms, for one to two more distinct reduction events per sentence
# — a small, safe trade. The sweep also checked 25/15/10/5 ms: each buys
# a little more RMS but the event count rises much faster past 40 ms (more
# than double by 5 ms), which is what audible pumping actually is —
# frequent, choppy gain movement — so 40 ms is the point taken, not the
# floor available. _LOOKAHEAD_MS stays at 5.0 unchanged: it governs how
# gracefully the gain ramps INTO a reduction (avoiding a click), which
# doesn't get harder just because reductions are more frequent.
_RELEASE_MS = 40.0

# Bumped whenever the normalisation constants above change in a way that
# would make previously-cached audio (Mouth._disk_path's tts-cache, and
# vori/acks.py's ACK_DIR) wrong at the new target. Folded into both cache
# keys so a change here invalidates old clips the same way a vocabulary
# revision already does — see Mouth._disk_path. 2 as of the earlier
# TARGET_RMS_DBFS -14 -> -10 move: every clip either cache is holding was
# synthesised at the old, quieter target and must re-synthesise rather than
# keep playing at the old level forever.
NORMALIZE_VERSION = 2


def normalize_sentence(
    audio: np.ndarray, sample_rate: int,
) -> tuple[np.ndarray, dict[str, float]]:
    """Normalise one whole Kokoro sentence to `TARGET_RMS` RMS, with a
    look-ahead peak limiter holding it under `PEAK_CEILING`.

    Flat gain first, to the RMS target — computed from THIS sentence's own
    measured level, not a fixed dB assumed to fit every sentence. Then a
    limiter: wherever the RMS-targeted signal would sit over the ceiling,
    the exact gain reduction needed is already known (the whole buffer is
    in hand), so a sliding minimum over a short window around each sample
    — `_LOOKAHEAD_MS` ahead, `_RELEASE_MS` behind — turns that into a smooth
    envelope instead of a per-sample knee. A brief loud syllable pulls the
    gain down only around itself; the rest of the sentence keeps the RMS
    target, which is what lets a real sentence land close to both numbers
    at once instead of trading one for the other the way a single flat
    scale (or the old memoryless tanh) has to.

    `np.clip` at the very end is the never-fires safety net `soft_limit`
    already was for the two stages this replaces — numerical slack only;
    the limiter above is what actually keeps the signal under the ceiling.
    Returns the normalised audio and a dict of pre-gain and post-limiter
    peak/RMS plus the limiter's reduction in dB, for a durable per-utterance
    row (fix 4).
    """
    x = np.asarray(audio, dtype=np.float32)
    if x.size == 0:
        return x, {"pre_peak": 0.0, "pre_rms": 0.0,
                    "post_peak": 0.0, "post_rms": 0.0, "reduction_db": 0.0}
    pre_peak = float(np.max(np.abs(x)))
    pre_rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
    if pre_rms < 1e-6:
        # Silence (or near enough): there is no level to recover, and
        # dividing by ~0 would only drag the noise floor up toward the
        # ceiling for no audible gain. Leave it alone.
        out = np.clip(x, -1.0, 1.0).astype(np.float32)
        return out, {"pre_peak": pre_peak, "pre_rms": pre_rms,
                     "post_peak": pre_peak, "post_rms": pre_rms,
                     "reduction_db": 0.0}

    target_gain = TARGET_RMS / pre_rms
    y = x * target_gain

    abs_y = np.abs(y)
    needed = np.ones_like(abs_y)
    over = abs_y > PEAK_CEILING
    needed[over] = PEAK_CEILING / abs_y[over]

    lookahead = max(1, int(sample_rate * _LOOKAHEAD_MS / 1000))
    release = max(1, int(sample_rate * _RELEASE_MS / 1000))
    window = lookahead + release + 1
    if window >= needed.size:
        # Shorter than one window (a very short sentence, or a single
        # block from a test): the whole buffer IS the look-ahead, so one
        # flat reduction covers it.
        gain_env = np.full_like(needed, float(np.min(needed)))
    else:
        padded = np.pad(needed, (release, lookahead), mode="edge")
        windows = np.lib.stride_tricks.sliding_window_view(padded, window)
        gain_env = windows.min(axis=1)

    out = np.clip(y * gain_env, -1.0, 1.0).astype(np.float32)
    post_peak = float(np.max(np.abs(out)))
    post_rms = float(np.sqrt(np.mean(out.astype(np.float64) ** 2)))
    min_gain = float(np.min(gain_env))
    reduction_db = -20.0 * math.log10(min_gain) if min_gain < 1.0 else 0.0
    return out, {"pre_peak": pre_peak, "pre_rms": pre_rms,
                 "post_peak": post_peak, "post_rms": post_rms,
                 "reduction_db": reduction_db}
