"""Can this speaker reach this microphone? Measured once, before anything commits.

`SPEAKER_MODE`'s comment in `config.py` sets out the problem exactly right and
then reaches the wrong conclusion. It says deciding from a device name means
guessing — a dock, a display, a virtual device all lie about what they are —
and that guessing wrong costs the session, so it runs the echo canceller always
and eats the cost. That is a sound argument against *names*. It is not an
argument against knowing.

The physical question has a physical test. Play a sound, listen, see whether any
of it comes back. A speaker in a room returns its own output to the microphone;
an earbud in your ear returns nothing measurable. Nothing about that can be
misreported, because it isn't a claim any device makes — it's an observation
about the room the two devices are sitting in.

**Why this cannot be measured later.** The obvious cheaper design is to skip the
probe, start with the canceller on, and learn coupling from the first reply. It
does not work, and the way it fails is the dangerous direction. The canceller's
entire job is to remove our own voice from the mic — so with it running, a real
speaker in a real room measures as returning nothing, exactly like earphones.
Every setup would be classified uncoupled, and the canceller would then be
switched off on the speakers that most needed it. The measurement is only
truthful before the thing it is deciding about exists, which is why this runs
first and stands alone, importing no part of the session.

**Why a silent capture is not an answer either.** The paragraph above is
about measuring through the canceller. There is a second way to measure
nothing, it produces the identical number, and it is much harder to see:
measuring through a capture path that is delivering no frames at all. Both
halves of this measurement — the room's own noise floor and the probe's
return — come from the same stream, so a dead capture gives room 0, probe
0, ratio 0, which is arithmetically indistinguishable from an earbud in an
ear. That is not a quiet room. **A live microphone in a real room always
reads something**; thermal noise alone sits orders of magnitude above
digital silence, which is the same fact `coreaudio_vpio.self_check`'s
`peak < 1e-6` test already stands on. So a baseline below
`CFG.COUPLING_MIN_ROOM_RMS` is refused as `RoomUnmeasurable` rather than
reported as uncoupled, and — just as importantly — is never written to the
cache, because the thing that turns one bad launch into a permanent state
is the cache, not the launch.
Found, in the wild, on the machine this was written for: two
entries in `~/.vori/coupling.json` for the same physical MacBook pair
disagreed. The old, `sounddevice`-era entry said coupled, room 0.0065 →
probe 0.0934 (14.3×). The entry written through the `AudioDevice` seam
under `coreaudio_vpio` said uncoupled, room 0.0000 → probe 0.0000 (0.0×) —
and a cached uncoupled verdict makes `session.py` skip the canceller
outright ("earphones — nothing to cancel"), permanently, on the speakers
that most need it. The cause was structural, not a fluke:
`coreaudio_vpio.bypassed()` implements the bypass by *stopping the helper
process*, and that process is the only route this implementation has in
**both** directions — so inside `bypassed()` `play()` silently no-ops
(`_send` returns early on a dead process) and `on_audio` never fires. The
probe made no sound and heard no room, every single time, and wrote down a
confident verdict about it. `can_bypass` was true and honest about the
canceller; nothing in the capability vocabulary said "and the device can
still capture while bypassed", which is the part `measure()` actually
needs. Fixing that is a platform-interface question. This floor is the
guard that holds whatever the answer turns out to be, because it tests the
evidence rather than trusting the device — and it catches the same shape of
failure from any other cause (a stream that opened and yielded zeros, a
revoked microphone grant, the PaErrorCode -9986 family).

The result is cached against the (output, input) device pair, so the probe is
heard once per pair the user actually owns — in practice the built-in mic and
speakers, and whatever Bluetooth headset they wear — rather than once per
session. `cached()` lets a caller check for an existing verdict without
measuring, so it can warn before the chime plays on the pairs that still
need one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import devices, ui
import json
import os
import re
import time

import numpy as np

from .capability import is_absent, reason_of
from .config import CFG
from .platform import select as platform_select
from .platform import services as platform_services
from .state import disk
from .state.server import AUDIO_KIND_PROBE
from .storage import paths

if TYPE_CHECKING:
    from .browser_audio import BrowserAudio, BrowserFrameSource, BrowserSink

_CACHE_PATH = str(paths.home() / "coupling.json")

# PROVISIONAL — not a measured value (see `measure_over_seam`'s docstring).
# The native probe waits 0.12 s after `sd.wait()` returns for the input
# callback's own buffering. Over the browser seam there are more hops each
# way — design.md §1.4 measures ~60 ms to first sound going down and ~4-7 ms
# of software going up, but never end to end as one round trip, and the
# acoustic capture latency of `getUserMedia` itself is explicitly unmeasured
# there (§1.4, §11 assumption 24 is the adjacent one that IS checked here).
# This guesses a round trip inside that budget with margin; step 4's
# on-device check (assumption 24) is what tells us if the guess is wrong.
_SEAM_SETTLE_S = 0.25

#: How long `measure()` waits after `play()` returns for the tail of the
#: burst to actually reach the mic. `AudioDevice.play()` queues and returns
#: immediately (§2.11.3's contract) — there is no `sd.wait()` to block on any
#: more, so this stands in for it. Carried over from the native probe's old
#: post-drain sleep, which existed for the same reason: the input callback is
#: buffered, and the loudest part of the burst is still in flight the instant
#: playback starts.
_NATIVE_SETTLE_S = 0.12


class ProbeRefused(Exception):
    """`measure()` cannot run a truthful probe on the selected `AudioDevice`
    — §2.11.8. Raised when `capabilities.can_bypass` is False: the canceller
    cannot be taken out of the path, so measuring through it would report the
    canceller's own behaviour, not the room's. `detect()` catches this
    separately from a generic failure and answers from the last verdict or
    the safe assumption instead of `None`."""


class RoomUnmeasurable(Exception):
    """The probe ran and heard nothing at all — see the module docstring.

    Distinct from `ProbeRefused` in what it knows and therefore in what the
    caller does with it. A refusal is "I know why I can't tell you": the
    implementation said up front it cannot take its canceller out of the
    path, so `_refused()` may fall back on this pair's last verdict, which
    was a real measurement of this same room. This is "I tried, and what
    came back is not evidence about a room" — and crucially it is not a
    statement about *which* room, so there is nothing to fall back on and no
    verdict worth keeping. `detect()` turns it into `None`, the caller turns
    `None` into the safe assumption, and nothing is written to the cache.
    """


class AmbiguousVerdict(RoomUnmeasurable):
    """`verdict_is_ambiguous`'s refusal: the room WAS heard, and our own
    sound came back clearly, but too quietly to classify.
    A subclass, so every caller that already treats it as unmeasurable keeps
    doing so. `detect()` alone tells them apart: unlike "heard
    nothing", this is a reading of a live room, and for a pair that already
    holds a decisive measurement it is no reason to overturn it —
    `_ambiguous` keeps that verdict, as `_refused` does. AirPods with a faint
    leak land in this band on every re-probe, and assuming coupled there put
    them in speaker mode on the wrong microphone after every reconnect.
    """


def room_was_measurable(baseline: float) -> bool:
    """Is this noise floor one a microphone in a room could have produced?

    Pure — one float in, a bool out — for the same reason `refresh_outcome`
    is: the decision is worth a fixture that is a single number rather than
    a rig with hardware in it.

    `CFG.COUPLING_MIN_ROOM_RMS` is the line and its own comment argues the
    value. Below it, the honest reading is not "a very quiet room" but "no
    room" — nothing was captured.
    """
    return baseline >= CFG.COUPLING_MIN_ROOM_RMS


def room_too_loud(baseline: float) -> bool:
    """Is this "quiet room" baseline louder than a voice close to the mic?
    `CFG.BARGE_IN_MIN_RMS` is the level vori treats as someone speaking. A
    baseline at or above it is not a baseline: the Surface read 0.058 (3x
    that line), a driver transient rather than a room, and the
    ratio against it came out 2.1x, filing its built-in speakers as
    earphones for every boot after. Same shape as `room_was_measurable`,
    the other end of the range.
    """
    return baseline >= CFG.BARGE_IN_MIN_RMS


def pair_is_resolved(key: str | None = None) -> bool:
    """Did the OS name both ends of this pair? `"default"` and `"unknown"`
    mean it did not (no device-change service, as on Windows without
    comtypes), so the key is shared by every device the machine ever has and
    a verdict stored under it describes none of them in particular."""
    key = device_key() if key is None else key
    return "default" not in key and "unknown" not in key


def _recorded_room_floor(entry: dict) -> float | None:
    """The room floor a cached verdict was reached from, or None.
    Entries written carry it as a number (`"room"`), which
    is the whole reason the field exists: so a stored verdict can be judged
    against `room_was_measurable` exactly, later, including if the threshold
    ever moves.

    Older entries have only the human-readable `detail` line, which prints
    the floor at four decimal places — so a recorded `room 0.0000` means
    "below 0.00005", which straddles the threshold rather than clearing it.
    That ambiguity is resolved deliberately in `entry_is_measurement` below,
    not here; this only reports what was written down. An entry with neither
    (hand-seeded, or from a much older format) returns None — unknown, which
    is not the same as low.
    """
    room = entry.get("room")
    if isinstance(room, (int, float)):
        return float(room)
    detail = entry.get("detail")
    if isinstance(detail, str):
        m = re.search(r"room\s+([0-9]*\.?[0-9]+)", detail)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                return None
    return None


def entry_is_measurement(entry: dict) -> bool:
    """Is this cached verdict something the probe actually heard?
    The guard above only helps future launches there were
    four entries already on disk — both `coreaudio_vpio` keys, both AirPods
    keys, and a `SoundCore 2 → SoundCore 2` entry (a speaker and a
    microphone in the *same enclosure*, filed as uncoupled off a floor that
    printed as 0.0000) — that would have gone on answering forever. A fix
    that only affects future probes leaves the broken verdict in place, so
    this is applied on **read**: an entry whose recorded floor is
    implausible answers the same as no entry at all, the pair re-probes, and
    the file heals itself with no `/remeasure` and nothing for anyone to
    remember to do.

    On read, not as a rewrite of the file. Ignoring costs one probe on the
    next launch that needs that pair; deleting costs the evidence, and this
    file is the only record of what the room measured as before. A read path
    that quietly edits shared state is also the kind of thing two concurrent
    sessions discover the hard way.

    Unknown (`None`) is kept, not dropped: a verdict we cannot judge is not
    the same as one we have judged and found empty, and throwing away
    every entry we can't re-derive a floor for would be a much wider
    invalidation than the evidence supports.

    The one place this is knowingly blunt: an older entry's floor survives
    only as four decimal places, so a printed `room 0.0000` means "under
    0.00005" — which straddles the threshold rather than clearly failing
    it. Those are dropped. Being wrong that way costs one probe on the next
    launch that needs the pair; being wrong the other way is the failure
    this whole function exists for. On this machine it cost exactly one
    extra re-probe (`AirPods → MacBook Microphone`, true floor ~3e-5)
    and correctly caught a `SoundCore 2 → SoundCore 2` entry — a speaker
    and a microphone in the same enclosure — filed as uncoupled.
    """
    floor = _recorded_room_floor(entry)
    return floor is None or (room_was_measurable(floor)
                             and not room_too_loud(floor))


def _load_cache() -> dict:
    try:
        with open(_CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        # A missing, truncated or hand-edited cache is not a reason to fail to
        # start. Worst case we probe again, which is a third of a second.
        return {}


def _save_cache(cache: dict) -> None:
    try:
        disk.write_json_atomic(_CACHE_PATH, cache, sort_keys=True)
    except Exception:
        pass


def _pair_ids() -> str:
    """`"<output id> → <input id>"` for the pair in use, or
    `"unknown"`. Device identity and nothing else — the shared half of
    `device_key()` and `device_key_for()`. Never raises, for the reason
    `device_key()`'s docstring gives."""
    try:
        pair = devices.in_use().pair
        output_id = pair.output.id if pair.output is not None else "default"
        input_id = pair.input.id if pair.input is not None else "default"
        return f"{output_id} → {input_id}"
    except (KeyboardInterrupt, GeneratorExit):
        raise
    except BaseException:                       # noqa: BLE001 — see device_key
        return "unknown"


def device_key_for(audio_id: str) -> str:
    """The pair, prefixed with an implementation id the caller already holds.

    Only the canceller self-check cache uses this now (`verify_cache_key`):
    a self-check verdict IS a statement about one implementation, so its key
    keeps the id. It is handed in rather than looked up because every
    caller is an implementation's own `verify()`, which runs *during*
    `select._build` — asking `platform_select` from there would re-enter
    `_select` and build a second helper.
    """
    pair = _pair_ids()
    return pair if pair == "unknown" else f"{audio_id}|{pair}"


def device_key() -> str:
    """Name the pair, and the canceller measuring it, not just the speaker.

    Coupling is a property of both ends: the same MacBook speaker is coupled to
    the built-in mic and uncoupled to a headset mic worn on your head. Keying on
    output alone would carry a verdict across a change that genuinely inverts it.
    **Ids, never names, and never PortAudio (§2.11.7, ADR 0035, FR-32).**
    `DeviceChanges.current()` (`vori/devices.py`, CoreAudio direct on the Mac)
    owns the statement "what the current device is"; this reads it rather
    than resolving anything itself, the same way `AudioDevice.opened()` does.
    Previously this built the key out of device **names** resolved
    through PortAudio (`config.resolve_device` + `sounddevice`), and that cost
    exactly what a name always costs: the AirPods left, the
    PortAudio refresh silently failed to reconcile, this kept resolving to the
    AirPods pair, and a cache HIT answered "uncoupled" for a room that no
    longer had earphones in it (`refresh_outcome` below, and
    `coupling.py:485-500`'s note, is the standing fix for a refresh that
    silently doesn't take — but nothing helps a key that was never the live
    device in the first place). Reading `DeviceChanges.current()` instead
    means the key no longer depends on PortAudio's own reconciliation at all.
    **Device identity only — the implementation id is not in the
    key**. It used to fold in
    `audio.id` (FR-35), and getting `audio.id` meant
    `platform_select.use(AUDIO)`: on first call that BUILDS the audio unit —
    spawns the VPIO helper, binds the default output, plays the self-check
    chime there — all to name a string to look up. With AirPods held by a
    phone call that cost 102 s of dead helpers, and because the build
    failed the id came back `none`, so the key missed the entry that was on
    disk. A key that depends on the outcome it guards misses exactly when
    the device misbehaves. Coupling is measured with the canceller out of
    the path (`measure()` runs inside `bypassed()`), so it is a fact about
    the speaker and the mic, not the canceller. Entries written under the
    old `"<id>|…"` form are still read (`cached()`); new ones are written
    without it.

    Public (not `_device_key`) because `_reprobe_posture` needs to read this
    key on both sides of a device change to know whether it moved at all —
    see `refresh_outcome` below and device-change-diagnosis.md §3.
    **The try/except below is not decoration, and both of its properties
    carry over unchanged from the `resolve_device` version.** This is a
    mid-session reader — every caller is on the device-change, wake or
    `/remeasure` path, which is by definition the moment a device may have
    just left. Naming the device pair is never worth a raise — a caller that
    gets `"unknown"` re-measures the room, a caller that gets an exception
    loses the thread it was raised on (`threading` discards a `SystemExit`
    from a non-main thread without printing anything, which is exactly what
    incident above was). The guard is `except BaseException`, not `except
    Exception`, for the same reason it was widened there: `SystemExit` is a
    `BaseException`, and an `except Exception` here would be blind to it again
    the next time something down this call chain raises one.
    `KeyboardInterrupt` (and `GeneratorExit`) still travel — that is a person
    asking to stop, not a device fault.
    """
    return _pair_ids()


def output_is_loudspeaker() -> bool | None:
    """Does the output in use put sound into the room? — ADR 0035.

    `True` a loudspeaker, `False` a transducer in or on someone's ear,
    `None` the OS did not say enough to decide. Straight through from
    `DeviceChanges`' `DeviceRef.loudspeaker`, which is where the OS-specific
    reading lives (`platform/darwin/devices.py:is_loudspeaker` reads
    `kAudioDevicePropertyTransportType` and, for built-in hardware, the
    output data source that separates the speakers from the headphone jack).

    **Why this is not a device name.** "Does it contain 'AirPod'" is the
    exact mistake this module's docstring opens by refusing and ADR 0035
    forbids: a dock, a display and a virtual device all lie about what they
    are, and a name is not an identity. A transport type is not a claim the
    device makes about itself either — it is how the OS knows it is attached.

    **Why only the output.** Coupling is a property of the pair, but our own
    sound either enters the room or it does not, and if it does not then no
    microphone anywhere can return it. So `False` here settles the question
    on its own, while `True` only says a path *may* exist — which is the
    direction it is safe to assume regardless, and the direction `detect()`
    already defaults to.

    The try/except is `device_key()`'s, for `device_key()`'s reason: every
    caller is on the device-change, wake or `/remeasure` path, which is by
    definition the moment a device may have just left, and naming what the
    output is must never be the thing that kills the thread.
    """
    try:
        output = devices.in_use().pair.output
        return None if output is None else output.loudspeaker
    except (KeyboardInterrupt, GeneratorExit):
        raise
    except BaseException:                       # noqa: BLE001 — see docstring
        return None


def _probe_signal(seconds: float, rate: int) -> np.ndarray:
    """vori's signature sound — and a measurement, in that order of hearing
    and the reverse order of importance.

    The first version was a bare noise burst, heard as a soft "shh", and it
    read as a glitch: an unexplained hiss from the speaker the moment the
    app started (§14). It cannot simply be removed — this IS the coupling
    measurement, and the AEC self-check plays it too — so instead it is
    designed: a gentle two-note rise (a fifth, A4 to E5, with a quiet
    octave shimmer) over the same speech-band noise bed, swelling in and
    fading out. Heard once, with "testing the speakers" on screen as its
    caption, it is a startup chime that happens to be an instrument.

    The noise bed is load-bearing, not aesthetic, which is why the tones
    ride on it rather than replace it. A tone can land in a room mode or a
    notch in the speaker's response and read as absent when the speaker is
    perfectly audible; broadband energy averages over both. Speech-shaped
    because that is the signal whose return actually matters — measuring
    coupling at 12 kHz would tell us about a band Kokoro barely uses. Both
    consumers measure plain RMS against a floor, so the mix changes how the
    probe sounds and nothing about what it measures.

    Deterministic (fixed seed, pure functions of `seconds`), because the
    self-check compares against a floor taken moments earlier and a probe
    that varied between launches would move its own goalposts. Kept well
    below speaking level: this only has to be detectable, not loud.
    """
    n = int(seconds * rate)
    rng = np.random.default_rng(0)      # fixed: the same probe every time
    x = rng.standard_normal(n).astype(np.float32)

    # Crude speech band-pass — a 3-tap smooth kills the fizz above ~4 kHz, and
    # removing the running mean kills the rumble below a few hundred Hz.
    x = np.convolve(x, np.ones(3, dtype=np.float32) / 3.0, mode="same")
    x -= np.convolve(x, np.ones(41, dtype=np.float32) / 41.0, mode="same")
    peak = float(np.max(np.abs(x))) or 1.0
    x = (x / peak) * 0.6                # the bed: broadband, robust

    # The voice of it: A4 gliding up a fifth to E5 across the burst, plus an
    # octave above at a quarter the level for shimmer. A glide rather than
    # two discrete notes so any length of probe (the coupling burst and the
    # self-check's 0.5 s both come through here) is one gesture, not a
    # melody cut off mid-phrase.
    t = np.arange(n, dtype=np.float32) / rate
    freq = 440.0 * (1.5 ** (t / max(seconds, 1e-6)))
    phase = 2.0 * np.pi * np.cumsum(freq) / rate
    tone = np.sin(phase) + 0.25 * np.sin(2.0 * phase)
    x += tone.astype(np.float32) * 0.4

    peak = float(np.max(np.abs(x))) or 1.0
    x = (x / peak) * 0.25

    # A swell, not a gate: the raised-cosine envelope is what moves this
    # from "burst" to "chime" — it breathes in and out instead of starting.
    fade = max(1, min(n // 2, int(0.08 * rate)))
    ramp = 0.5 - 0.5 * np.cos(
        np.linspace(0.0, np.pi, fade, dtype=np.float32))
    x[:fade] *= ramp
    x[-fade:] *= ramp[::-1]
    return x


def _rms(a: np.ndarray) -> float:
    if a.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(a.astype(np.float32)))))


def measure() -> tuple[bool, float, str, float]:
    """Play the probe, listen, and report (coupled, ratio, detail, room).

    Two conditions, both required. The ratio catches the speaker — sound
    arriving that was not there a moment ago. The absolute floor catches the
    silent-room artefact: divide a small number by a smaller one and you get a
    large ratio out of nothing at all, which would classify a quiet office with
    earphones as a speaker.

    A third condition sits in front of both and is not a verdict at all: the
    room's noise floor has to be one a room could have made
    (`room_was_measurable`), or this raises `RoomUnmeasurable` instead of
    answering. `room` is returned alongside the verdict so the caller can
    write it into the cache and a later reader can judge the entry the same
    way — see the module docstring, and `entry_is_measurement`.

    **Runs through the selected `AudioDevice`, inside `bypassed()` (§2.11.8),
    not through raw `sounddevice` any more.** Decision 0003's rule is that
    the physical probe is only truthful before the canceller exists, because
    a working canceller's whole job is to make a coupled room measure as
    uncoupled. `bypassed()` is what stands in for "before it exists" now that
    every native audio path goes through one duplex unit: it takes the
    canceller out of the path for the measurement's duration and puts it back
    afterwards, and the session log records that the measurement ran inside
    it (below). An implementation that cannot be bypassed
    (`capabilities.can_bypass is False`) would return a confident wrong
    answer instead — measuring the canceller, not the room — so this refuses
    with `ProbeRefused` rather than measuring at all; `detect()` decides what
    to do with a refusal.

    **Inside `bypassed()`, but not necessarily *through* the unit.** A unit
    whose bypass leaves it able to capture is measured through itself, which
    is the shape the interface describes. `coreaudio_vpio`'s bypass stops
    the helper process, which is its only route in both directions, so
    measuring through it reads `room 0.0000 → probe 0.0000` — silence
    arithmetically indistinguishable from an earbud in an ear, and every
    `coreaudio_vpio` entry in `~/.vori/coupling.json` is one. That is now a
    declared fact (`captures_while_bypassed`) rather than a surprise, and
    this takes `_through_plain_streams` instead: still inside the bypass, so
    the canceller is provably not in the path, but rendering and capturing
    through the OS's own streams — literally the path that produced the only
    real readings this cache has ever held (`MacBook Speakers → MacBook
    Air Microphone`, `room 0.0065 → probe 0.0934 (14.3×)`).
    No more `sd.wait()`/`_drain_playback` deadline dance: `AudioDevice.play()`
    queues and returns without blocking (§2.11.3's contract, the same one
    `PlaybackSink` already had), so there is no wedge on a device that left
    for this to guard against in the first place — the wedge this
    used to work around cannot happen through the seam.
    """
    audio = platform_select.use(platform_services.AUDIO)
    if is_absent(audio):
        # No canceller could be built for this pair — on a Mac, a Bluetooth
        # mic it refuses to open (`darwin/audio.py:_resolve_devices`). Then
        # there is no canceller to take out of the path, and the plain
        # streams are the truthful probe on their own (Decision 0003's
        # "before the canceller exists", literally). Refusing here instead
        # made every such pair "probe failed, assuming speakers".
        why = reason_of(audio)
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] no canceller for this pair ({why}) — probing "
                 f"through plain streams", ui.DEBUG)
        burst = _probe_signal(CFG.COUPLING_PROBE_MS / 1000.0,
                              CFG.TTS_SAMPLE_RATE)
        baseline, during = _through_plain_streams(burst)
        return _verdict(baseline, during, "plain")
    if not audio.capabilities.can_bypass:
        raise ProbeRefused(
            f"{audio.id} cannot turn its own canceller off — measuring with "
            "it engaged would measure the canceller, not the room")

    through_unit = audio.capabilities.captures_while_bypassed
    playback_rate = (audio.capabilities.playback_rate if through_unit
                     else CFG.TTS_SAMPLE_RATE)
    burst = _probe_signal(CFG.COUPLING_PROBE_MS / 1000.0, playback_rate)

    with audio.bypassed():
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] probe running inside {audio.id}.bypassed()",
                 ui.DEBUG)
        if through_unit:
            baseline, during = _through_unit(audio, burst)
        else:
            baseline, during = _through_plain_streams(burst)

    return _verdict(baseline, during,
                    audio.id if through_unit else f"{audio.id}/plain")


def _verdict(baseline: float, during: float,
             route: str) -> tuple[bool, float, str, float]:
    """`measure()`'s judgement of one window — (coupled, ratio, detail,
    room) — or the `RoomUnmeasurable`/`AmbiguousVerdict` it refuses with."""
    quiet_n = int(CFG.SAMPLE_RATE * CFG.COUPLING_QUIET_MS / 1000.0)
    floor = max(baseline, 1e-6)
    ratio = during / floor

    coupled = ratio >= CFG.COUPLING_PROBE_SNR and during >= CFG.BARGE_IN_MIN_RMS
    detail = (
        f"room {baseline:.4f} → probe {during:.4f} ({ratio:.1f}×), "
        f"quiet {quiet_n} samples [{route}]"
    )
    # Checked here rather than the moment `baseline` is taken, so that the
    # refusal carries the whole window as evidence — "room 0.0000 → probe
    # 0.0000" is what tells you the capture was dead throughout, where a
    # baseline alone could still have been a moment of silence.
    if not room_was_measurable(baseline):
        raise RoomUnmeasurable(_unmeasurable_reason(baseline, detail))
    if room_too_loud(baseline):
        raise RoomUnmeasurable(
            f"the room baseline ({baseline:.4f}) is louder than speech "
            f"({CFG.BARGE_IN_MIN_RMS}), so it is not a baseline — {detail}")
    if verdict_is_ambiguous(ratio, during):
        raise AmbiguousVerdict(_ambiguous_reason(ratio, during, detail))
    return coupled, ratio, detail, baseline


def verdict_is_ambiguous(ratio: float, during: float) -> bool:
    """Did the probe come back clearly, but too quietly to classify?

    Pure — two floats in, a bool out — for `room_was_measurable`'s reason:
    the decision is worth a fixture that is a pair of numbers rather than a
    rig with hardware in it.

    `measure()`'s two conditions are `ratio >= COUPLING_PROBE_SNR` and
    `during >= BARGE_IN_MIN_RMS`, and the second is an **absolute** level.
    That makes it a statement about loudness, and loudness depends on the
    system volume, on how far the mic is from the speaker, and on whether
    anything else is applying gain or suppression to the capture. So the band
    where the ratio clears comfortably and the absolute level does not is not
    a verdict at all: it says "our own sound came back, unmistakably, and I
    cannot tell you whether that was a room or a leak."
    Today that band resolves to **uncoupled**, which is the dangerous
    direction and the one this module exists to prevent — and it is where the
    historical bad verdicts actually live. Both of these were on disk, both
    filed `coupled: false`:

        Bluetooth earbuds → built-in microphone         0.0001 (3.6×)
        Bluetooth speaker → itself                     0.0000 (7.8×)

    The second is a speaker and a microphone **in the same enclosure**. It is
    not possible to be more coupled than that, and 7.8× is the probe being
    heard loud and clear; only the absolute level fell short.

    This becomes load-bearing rather than merely tidy now that a verdict is
    kept for good. The user's design is calibrate once, persist, never re-probe
    that pair — which means one ambiguous reading is no longer one bad
    session, it is permanent. So the ambiguous band raises
    `RoomUnmeasurable`: the caller answers `None`, assumes coupled (the safe
    direction), **and writes nothing to the cache**, so the pair is asked
    again next time under conditions that may be better rather than being
    answered wrongly forever.

    Not a new state, deliberately. `RoomUnmeasurable` already means "I tried,
    and what came back is not evidence about a room", and its handler already
    does all three of those things. A second exception would be a second
    thing for every caller to learn, for no difference in what happens.
    """
    return ratio >= CFG.COUPLING_PROBE_SNR and during < CFG.BARGE_IN_MIN_RMS


def _ambiguous_reason(ratio: float, during: float, detail: str) -> str:
    """The sentence `verdict_is_ambiguous` refuses with."""
    return (
        f"the probe came back at {ratio:.1f}× the room floor — heard clearly "
        f"— but at only {during:.4f} absolute, under "
        f"{CFG.BARGE_IN_MIN_RMS:.4f}, so there is no honest verdict in it: "
        f"our own sound returned, and how loud that is depends on the system "
        f"volume and the distance as much as on whether there is a room. "
        f"Not caching it, so the pair can be asked again: {detail}"
    )


def _through_unit(audio, burst: np.ndarray) -> tuple[float, float]:
    """`measure()`'s window, rendered and captured by the `AudioDevice`.

    Returns (room floor, probe return) as RMS. The unit is already inside
    `bypassed()`; this only borrows `on_audio` for the window and gives it
    back, the same isolation `sd.InputStream`'s `with` block used to supply.
    """
    heard: list[np.ndarray] = []
    previous, audio.on_audio = audio.on_audio, lambda pcm: heard.append(pcm.copy())
    try:
        # Listen to the room first. This is the number the burst has to
        # beat, and it has to be taken here rather than assumed, because
        # "quiet" in an airport and "quiet" in a bedroom differ by more
        # than the effect we are trying to detect.
        time.sleep(CFG.COUPLING_QUIET_MS / 1000.0)
        baseline = _rms(np.concatenate(heard)) if heard else 0.0
        mark = sum(len(c) for c in heard)

        audio.play(burst)
        time.sleep(CFG.COUPLING_PROBE_MS / 1000.0 + _NATIVE_SETTLE_S)
    finally:
        audio.on_audio = previous
    captured = np.concatenate(heard) if heard else np.zeros(0, dtype=np.float32)
    return baseline, _rms(captured[mark:])


#: How long `_through_plain_streams` lets both streams run before it starts
#: believing what it hears. Not a guess: measured on this machine
#: where the first ~200 ms after `sd.OutputStream` opens carries
#: a startup transient that lands squarely in the baseline window and reads
#: as a room three to ten times noisier than the room actually is. A floor
#: that is too high does not fabricate a coupled verdict — it suppresses
#: one — so getting this wrong is the safe direction, but it is still a
#: wrong number written to a cache that is meant to be permanent.
_PLAIN_SETTLE_S = 0.4


def _through_plain_streams(burst: np.ndarray) -> tuple[float, float]:
    """`measure()`'s window, rendered and captured by the OS directly.

    For a unit whose `bypassed()` leaves it unable to capture
    (`captures_while_bypassed is False`) — today `coreaudio_vpio`, whose
    bypass stops the process that is its only route in either direction.
    The caller is inside `bypassed()`, so the hardware is free and the
    canceller is provably not in the path; this is the same
    `sounddevice` pair `Mouth` and `Ears` open for their own plain legs
    (`platform/legacy_audio_index.py`), on the same devices, opened for the
    length of one measurement.

    **This is not a fallback to something worse.** It is the path that
    produced the only two readings in `~/.vori/coupling.json` that a
    microphone could have made; everything measured through the duplex unit
    reads `0.0000 → 0.0000`.

    `device=None` resolves to PortAudio's default, refreshed — the same
    resolution `Mouth._run_output_stream` uses, so the probe measures the
    pair the session is about to speak and listen through rather than a
    pair it names separately and might disagree with.
    """
    from .config import resolve_device
    from .platform import legacy_audio_index

    heard: list[np.ndarray] = []

    def on_block(indata, frames, at, status) -> None:      # noqa: ANN001
        heard.append(indata[:, 0].copy())

    capture = legacy_audio_index.open_input_stream(
        samplerate=CFG.SAMPLE_RATE, blocksize=CFG.VAD_FRAME, callback=on_block,
        device=resolve_device(CFG.INPUT_DEVICE, want_input=True, fallback=True))
    with capture:
        playback = legacy_audio_index.open_output_stream(
            samplerate=CFG.TTS_SAMPLE_RATE, blocksize=0,
            device=resolve_device(CFG.OUTPUT_DEVICE, want_input=False,
                                  fallback=True))
        with playback:
            # Both streams open but not yet trusted — see `_PLAIN_SETTLE_S`.
            time.sleep(_PLAIN_SETTLE_S)
            heard.clear()
            time.sleep(CFG.COUPLING_QUIET_MS / 1000.0)
            baseline = _rms(np.concatenate(heard)) if heard else 0.0
            mark = sum(len(c) for c in heard)

            # `write()` blocks until the device has taken the block, which
            # is what this path has instead of `AudioDevice.play()`'s queue
            # — so the settle below only has to cover the capture side's
            # own buffering, which is what `_NATIVE_SETTLE_S` always was.
            playback.write(np.ascontiguousarray(
                burst.reshape(-1, 1), dtype=np.float32))
            time.sleep(_NATIVE_SETTLE_S)

    captured = np.concatenate(heard) if heard else np.zeros(0, dtype=np.float32)
    return baseline, _rms(captured[mark:])


def _unmeasurable_reason(baseline: float, detail: str) -> str:
    """One sentence for both probes' refusals, so the native and the seam
    path say the same thing about the same condition."""
    return (
        f"the room floor read {baseline:.6f}, under "
        f"{CFG.COUPLING_MIN_ROOM_RMS:.6f} — a live microphone in a real room "
        f"never reads that low, so nothing was captured and there is no "
        f"verdict to give: {detail}"
    )


def measure_over_seam(browser: "BrowserAudio") -> tuple[bool, float, str, float]:
    """`measure()` (above), played through `browser.sink` and captured
    through `browser.source` instead of `sounddevice` — design.md §4.3.
    Same decision, same constants, same shape of result; only where the
    sound goes and comes from differs.

    Playback is rendered at `CFG.TTS_SAMPLE_RATE` — `PlaybackSink.play()`'s
    contract (`transport.py:53`) — and capture arrives at `CFG.SAMPLE_RATE`
    in `CFG.VAD_FRAME` chunks through `BrowserFrameSource.on_audio`
    (`browser_audio.py:57-74`). The measurement borrows that callback for
    its own window and restores whatever was attached before it (nothing,
    at boot; `Ears._feed`, on a later reprobe) — the same isolation the
    native version gets for free from `sd.InputStream`'s own `with` block.

    ASSUMPTION 24 (design.md §11, unverified): `COUPLING_PROBE_SNR`,
    `COUPLING_QUIET_MS`, `COUPLING_PROBE_MS` and `BARGE_IN_MIN_RMS` —
    tuned against a `sounddevice` capture — transfer to a browser capture
    with AEC/NS/AGC off. Not assumed true: step 4 checks the verdict this
    produces against `coupling.json`'s existing native-probe entries for
    both of this Mac's device pairs.

    `_SEAM_SETTLE_S` (module level) is PROVISIONAL, not measured — see its
    own comment. A wrong guess there shows up as a wrong verdict on the
    assumption-24 check above, not as a separate failure mode.
    """
    rate = CFG.SAMPLE_RATE
    burst = _probe_signal(CFG.COUPLING_PROBE_MS / 1000.0, CFG.TTS_SAMPLE_RATE)
    quiet_n = int(rate * CFG.COUPLING_QUIET_MS / 1000.0)

    heard: list[np.ndarray] = []

    def on_frame(pcm: np.ndarray) -> None:
        heard.append(pcm.copy())

    prev_on_audio = browser.source.on_audio
    browser.source.on_audio = on_frame
    try:
        # Listen to the room first — same reasoning as the native version:
        # "quiet" has to be taken here, not assumed.
        time.sleep(CFG.COUPLING_QUIET_MS / 1000.0)
        baseline = _rms(np.concatenate(heard)) if heard else 0.0
        mark = sum(len(c) for c in heard)

        browser.sink.play(burst, kind=AUDIO_KIND_PROBE)
        # `PlaybackSink.play()` never blocks (transport.py:53-58), unlike
        # `sd.play()`/`sd.wait()` above — so this sleeps for the burst's
        # own length plus the seam's settle budget instead.
        time.sleep(CFG.COUPLING_PROBE_MS / 1000.0 + _SEAM_SETTLE_S)
    finally:
        browser.source.on_audio = prev_on_audio

    captured = np.concatenate(heard) if heard else np.zeros(0, dtype=np.float32)
    during = _rms(captured[mark:])
    floor = max(baseline, 1e-6)
    ratio = during / floor

    coupled = ratio >= CFG.COUPLING_PROBE_SNR and during >= CFG.BARGE_IN_MIN_RMS
    detail = (
        f"room {baseline:.4f} → probe {during:.4f} ({ratio:.1f}×), "
        f"quiet {quiet_n} samples [browser]"
    )
    # Same guards as `measure()`, same reasons, and this seam needs the first
    # at least as much: a page that has granted the mic but is delivering no
    # frames (backgrounded tab, a `getUserMedia` track that ended) looks
    # exactly like a person wearing earphones from here. The second matters
    # here too and for one extra reason — `BARGE_IN_MIN_RMS` is a NATIVE
    # number (assumption 24 above), so the absolute level it is compared
    # against is the least transferable thing on this path.
    if not room_was_measurable(baseline):
        raise RoomUnmeasurable(_unmeasurable_reason(baseline, detail))
    if verdict_is_ambiguous(ratio, during):
        raise AmbiguousVerdict(_ambiguous_reason(ratio, during, detail))
    return coupled, ratio, detail, baseline


def self_check(sink: "BrowserSink", source: "BrowserFrameSource",
                seconds: float = 1.2) -> tuple[bool, str]:
    """The browser-seam analogue of `coreaudio_vpio.self_check`'s
    passthrough half (`vori/platform/darwin/audio.py`) — browser-audio
    Step 5.

    The native check does two things: is the capture stream alive at all,
    and is whatever's cancelling our own voice actually engaging. Only the
    second applies here. The first question is already answered elsewhere
    on this seam — `BrowserAudio.alive` (a hello plus a mic frame inside
    its window) and the page's own self-reported `state == "ready"` — so
    this asks the one thing nothing else does: play our own voice through
    `sink` and see how much of it comes back on `source`, the same ratio
    maths as the native `self_check`'s, ported rather than re-derived.

    `AEC_MAX_LEAK` (`CFG.AEC_MAX_LEAK`) is read as the threshold here. It
    is the NATIVE canceller's number — measured against Apple's
    VoiceProcessingIO, not against whatever echo cancellation (if any) a
    browser's own `getUserMedia` constraints are doing. It stands in as a
    PLACEHOLDER until Step 6 introduces a per-engine table (design.md
    §9.3); nothing here has a measured browser number to use instead, and
    inventing one would surface as a wrong health verdict with no evidence
    behind it rather than as an honest "unmeasured".

    `seconds` sets the baseline window `floor` is taken over — same
    default and same role as the native check's capture-liveness window,
    which this has no equivalent of and so measures its own.
    """
    import time

    heard: list[np.ndarray] = []
    previous, source.on_audio = source.on_audio, lambda a: heard.append(a.copy())
    try:
        time.sleep(seconds)
        floor = max(_rms(np.concatenate(heard)) if heard else 0.0, 1e-6)

        heard.clear()
        sink.play(_probe_signal(0.5, CFG.TTS_SAMPLE_RATE), kind=AUDIO_KIND_PROBE)
        time.sleep(0.15)   # let the first samples reach the page
        heard.clear()      # ...and measure only the steady part
        time.sleep(0.6)
    finally:
        source.on_audio = previous

    returned = _rms(np.concatenate(heard)) if heard else 0.0
    leak = returned / floor
    if leak > CFG.AEC_MAX_LEAK:
        return False, (
            f"probe returned {leak:.0f}× over the room floor "
            f"(limit {CFG.AEC_MAX_LEAK:.0f}×, native placeholder — Step 6 "
            f"introduces a browser-specific number, design.md §9.3)"
        )
    return True, f"probe {leak:.1f}× floor [browser]"


def cached() -> dict | None:
    """The stored verdict for the current device pair, without measuring.

    None means this pair has never been probed (or the probe is switched
    off) — the caller should warn before a `detect()` call that is about to
    make noise on purpose. Split out from `detect()` so a caller can know in
    advance whether calling it will actually play anything.
    """
    if not CFG.COUPLING_PROBE:
        return None
    key = device_key()
    entry = cached_for(key)
    if entry is None and key != "unknown":
        entry = _legacy_entry(key)
    return entry


#: Prefixes an old-form key carried when the audio build had failed. An
#: entry under one of these was never a real measurement's key.
_NOT_AN_IMPLEMENTATION = ("none", "unknown")


def _legacy_entry(key: str) -> dict | None:
    """The verdict for `key` stored under the older form,
    `"<audio id>|<key>"` — read, never rewritten (reading is not a licence
    to edit a file two sessions share; the next measurement writes the new
    form). Sorted, so two implementations' entries for one pair answer the
    same way every time."""
    suffix = f"|{key}"
    for old in sorted(_load_cache()):
        prefix = old[:-len(suffix)] if old.endswith(suffix) else None
        if not prefix or prefix in _NOT_AN_IMPLEMENTATION or "|" in prefix:
            continue
        entry = cached_for(old)
        if entry is not None:
            return entry
    return None


def cached_for(key: str) -> dict | None:
    """`cached()` (above) for an already-known key.

    The browser backend's `device_key()` equivalent is built from the
    page's reported labels and `groupId` (F6, `VoiceSession._device_key()`)
    rather than from `sounddevice`, which this module has no way to reach
    for a `getUserMedia` pair — so the caller computes the key and hands it
    in, instead of this recomputing one it can't.
    """
    if not CFG.COUPLING_PROBE:
        return None
    entry = _load_cache().get(key)
    if not (isinstance(entry, dict) and isinstance(entry.get("coupled"), bool)):
        return None
    if not entry_is_measurement(entry):
        # Loud, not silent, and outside DEBUG: an entry being ignored is the
        # session quietly changing its mind about a pair it has a stored
        # answer for, and this module's whole history is failures that were
        # invisible on every log on disk.
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] ignoring the stored verdict for {key} — it was "
                 f"reached from a room floor no microphone could produce "
                 f"({entry.get('detail', entry)}); re-measuring instead",
                 ui.QUIET)
        return None
    return entry


def answer_without_measuring(force: bool = False) -> tuple[bool, bool] | None:
    """The verdict for this pair that costs no sound, or None.

    Returns `(coupled, from_cache)`, or `None` when the room genuinely has
    to be measured. Two sources, in this order and for stated reasons:

    1. **The OS's device table** (`output_is_loudspeaker`). Consulted first
       and consulted even under `force`, because it is not a measurement of
       this room and so there is nothing about it a re-measurement could
       improve. A headphone jack has no acoustic path; the built-in speakers
       always have one.
    2. **The cache for this pair**, unless `force`. `/remeasure` is for a
       stored verdict nobody trusts.
    Split out from `detect()` so the caller that WARNS before a probe
    (`session._detect_coupling`) can ask the same question `detect()` will
    ask, rather than announcing a chime that is not going to play. That
    announcement ran on all seven device changes and every one
    of them was a lie — no sound was ever made — which is its own small
    lesson about promising an action in the sentence before taking it
    instead of the one after.
    """
    if not CFG.COUPLING_PROBE:
        return None

    loudspeaker = output_is_loudspeaker()
    if loudspeaker is False:
        ui.event(ui.KIND_NOTICE,
                 "[coupling] the output is not a loudspeaker — nothing in this "
                 "room can return our own sound, so there is nothing to "
                 "measure and nothing to cancel", ui.DEBUG)
        return False, False
    if loudspeaker is True:
        ui.event(ui.KIND_NOTICE,
                 "[coupling] the output is a loudspeaker in the room — the "
                 "echo path is a fact about the hardware, not something a "
                 "chime can establish better", ui.DEBUG)
        return True, False

    if not force:
        entry = cached()
        if entry is not None:
            if not entry["coupled"] and not pair_is_resolved():
                # The OS could not say what the output is, and the key names
                # no device, so "earphones" here is a guess filed under every
                # pair at once. Unprotected is the expensive way to be wrong.
                ui.event(ui.KIND_NOTICE,
                         "[coupling] ignoring a stored 'earphones' verdict — "
                         "the device pair was never identified", ui.QUIET)
                return True, False
            return entry["coupled"], True
    return None


def detect_over_seam(browser: "BrowserAudio", key: str, force: bool = False) -> bool | None:
    """`detect()` (above) for the browser backend: same cache, same
    per-pair gate, same None-on-failure contract. `key` is supplied by the
    caller for the same reason `cached_for` takes one.
    """
    if not CFG.COUPLING_PROBE:
        return None

    if not force:
        entry = cached_for(key)
        if entry is not None:
            return entry["coupled"]

    try:
        coupled, ratio, detail, room = measure_over_seam(browser)
    except RoomUnmeasurable as e:
        return _unmeasurable(str(e))
    except Exception as e:
        if CFG.DEBUG:
            ui.event("error", f"[coupling] browser probe failed: {e}", ui.DEBUG)
        return None

    cache = _load_cache()
    cache[key] = {"coupled": coupled, "ratio": round(ratio, 2),
                  "detail": detail, "room": round(room, 6)}
    _save_cache(cache)
    if CFG.DEBUG:
        ui.event(ui.KIND_NOTICE, f"[coupling] {key}: coupled={coupled} — {detail}", ui.DEBUG)
    return coupled


def detect(force: bool = False) -> bool | None:
    """Is the speaker audible to the mic? Cached per device pair.

    Returns None when it could not be established — no audio device, a probe
    that threw — and the caller should fall back to the configured default
    rather than to an answer this never actually gave.

    A `ProbeRefused` (§2.11.8: the implementation can't turn its canceller
    off) is answered differently, by `_refused()` below — never `None`,
    because a refusal is not "unknown", it is "I know why I can't tell you,
    and here is what I'm doing about it instead."

    A `RoomUnmeasurable` *is* `None` — that is the point of it. It is the
    one failure that used to come back as a confident answer, and the cache
    write below is skipped with it, so a probe that heard nothing costs one
    launch rather than every launch after it.
    **Ahead of the cache and ahead of `force`: is there a room at all?**
    `output_is_loudspeaker()` answers from the OS's own device table, and
    where it answers at all it is better evidence than any measurement of
    this room could be — it is not subject to the noise in the room, to the
    system volume, or to another process holding the microphone. Three
    consequences, all of them wanted:
    - Earphones in the headphone jack need no probe and make no sound. There
      is no acoustic path from an in-ear transducer; measuring for one is
      theatre.
    - **The built-in speakers are never probed again.** They are the one pair
      almost every session uses, and `True` here is certain where a
      measurement is not: the probe read this pair 3–12× with
      absolute returns three orders of magnitude apart across ten minutes,
      because the room's own noise and another VPIO client on the device both
      move the number. A ratio test on a noisy room can read a loudspeaker as
      uncoupled, and that verdict then gets cached — the canceller switched
      off on the speakers that most need it, which is the failure this
      module's docstring is built around. Not measuring it is how that
      becomes unreachable rather than unlikely.
    - **`force` does not override it.** `/remeasure` exists for a verdict
      nobody trusts, and there is nothing to distrust in a device table
      reading. Re-measuring cannot improve on it and can only make it worse.

    Bluetooth is deliberately NOT decided here — see
    `DeviceRef.loudspeaker`. AirPods and an Anker desk speaker report the
    identical transport type, this machine's cache has held an entry for
    each, and guessing would switch the canceller off on a loudspeaker. Those
    land below, measured once and then cached against the pair forever.
    """
    _note_probe(None)
    if not CFG.LOCAL_AUDIO:
        # No room to measure — checked once and known, rather than
        # attempted and left to `measure()`'s `RuntimeError` (`no audio
        # device selected`) being swallowed by the blanket `except
        # Exception` below.
        return None
    if not CFG.COUPLING_PROBE:
        return None

    known = answer_without_measuring(force)
    if known is not None:
        _note_probe(True, "no measurement needed for this device")
        return known[0]

    try:
        coupled, ratio, detail, room = measure()
    except ProbeRefused as e:
        _note_probe(False, f"the probe could not run: {e}")
        return _refused(str(e))
    except AmbiguousVerdict as e:
        _note_probe(False, f"the probe was ambiguous: {e}")
        return _ambiguous(str(e))
    except RoomUnmeasurable as e:
        _note_probe(False, f"the probe heard nothing usable: {e}")
        return _unmeasurable(str(e))
    except Exception as e:
        # Not DEBUG-only: this is the reason the session goes on to assume
        # speakers, and it never reached the log.
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] probe failed, assuming speakers: {e}", ui.QUIET)
        _note_probe(False, f"the probe failed: {e}")
        return None

    key = device_key()
    if not coupled and not pair_is_resolved(key):
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] probe says earphones but {key} names no device "
                 "and the OS did not say what the output is; assuming "
                 "speakers and not storing it", ui.QUIET)
        _note_probe(False, "the OS did not identify this device, so the "
                           "result was not stored")
        return None
    cache = _load_cache()
    cache[key] = {"coupled": coupled, "ratio": round(ratio, 2),
                  "detail": detail, "room": round(room, 6)}
    _save_cache(cache)
    _note_probe(True, detail)
    if CFG.DEBUG:
        ui.event(ui.KIND_NOTICE, f"[coupling] {key}: coupled={coupled} — {detail}", ui.DEBUG)
    return coupled


#: How the last `detect()` ended: `{"ok": bool, "why": str}`, or None when it
#: returned before deciding anything (audio off, probing off) or has not run.
#: `detect()`'s failures are deliberately soft — it answers a bool-or-None the
#: session acts on — so this is the one place the reason a probe failed is
#: kept, for Settings to show on the device's row instead of sending the
#: person to the log. Cleared on entry: a reader that clears it first and
#: finds it still None knows `detect()` never got as far as deciding.
_last_probe: dict | None = None


def _note_probe(ok: bool | None, why: str = "") -> None:
    global _last_probe
    _last_probe = None if ok is None else {"ok": ok, "why": why}


def last_probe() -> dict | None:
    return _last_probe


def clear_last_probe() -> None:
    _note_probe(None)


def _refused(reason: str) -> bool:
    """What `detect()` does with a `ProbeRefused` (§2.11.8).

    Keep the last verdict for this device pair if the key still matches —
    the probe couldn't run, but the last time it did is still about this
    same room. Otherwise assume **coupled**, the safe direction: assuming
    uncoupled in a coupled room is the self-interruption failure this whole
    service exists to prevent. Either way this is reported at a level that
    survives outside DEBUG, not decided silently — the same standard
    `refresh_outcome`'s warning holds itself to.
    """
    entry = cached()
    if entry is not None:
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] probe refused ({reason}) — keeping the last "
                 f"verdict for this pair: coupled={entry['coupled']}", ui.QUIET)
        return entry["coupled"]
    ui.event(ui.KIND_NOTICE,
             f"[coupling] probe refused ({reason}) — assuming coupled, the "
             "safe direction, until a probe can run", ui.QUIET)
    return True


def entry_is_decisive(entry: dict) -> bool:
    """Was this cached verdict reached outside the ambiguous band?

    `entry_is_measurement` says the room floor was real; this also asks
    whether the return was. An entry filed before `84e94cbd` from a reading
    that is ambiguous by today's rule (`AirPods → MacBook Microphone`,
    3.6× at 0.0001) is no better evidence than the ambiguous reading it would
    be standing in for. Needs `ratio` and a floor; without both, not decisive.
    """
    if not entry_is_measurement(entry):
        return False
    floor = _recorded_room_floor(entry)
    ratio = entry.get("ratio")
    if floor is None or not isinstance(ratio, (int, float)):
        return False
    return not verdict_is_ambiguous(float(ratio), float(ratio) * floor)


def _ambiguous(reason: str) -> bool | None:
    """What `detect()` does with an `AmbiguousVerdict`.

    Keep this pair's last verdict when it was decisive — the same pair, the
    same room, a reading that cleared the bar both ways — and say so. The
    reconnect path forces a re-probe whenever the device key did not move,
    so a pair that always reads ambiguous (AirPods' faint leak) would
    otherwise come back from every reconnect assuming speakers, uncached,
    forever. A desk speaker is not loosened by this: its only entries are
    either decisive "coupled" readings or ones `entry_is_measurement` already
    discards (`SoundCore 2 → SoundCore 2`, filed off `room 0.0000`), and
    without a decisive entry this is `_unmeasurable` — None, assume coupled.
    """
    entry = cached()
    if entry is not None and entry_is_decisive(entry):
        posture = "speakers" if entry["coupled"] else "earphones"
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] the probe was ambiguous ({reason}) — keeping "
                 f"the last decisive verdict for this pair: {posture}",
                 ui.QUIET)
        return entry["coupled"]
    return _unmeasurable(reason)


def _unmeasurable(reason: str) -> None:
    """What both `detect()`s do with a `RoomUnmeasurable`.

    Answer `None` — genuinely unknown — and write nothing. Deliberately
    *unlike* `_refused()` above, which may keep this pair's last verdict: a
    refusal knows the probe never ran, so the previous measurement of this
    same room still stands, while this knows only that the capture handed
    back silence, which says nothing about which room is out there or
    whether the stored answer was reached the same empty way.
    Reported at `QUIET`, for the same reason `_refused` and
    `refresh_outcome`'s warning are: the session is about to take the safe
    branch on an assumption, and an assumption nobody can see is how this
    stays wrong.
    """
    ui.event(ui.KIND_NOTICE,
             f"[coupling] the probe heard nothing ({reason}) — not caching "
             "that as a verdict; assuming coupled, the safe direction, until "
             "a probe can actually hear the room", ui.QUIET)
    return None


def refresh_outcome(key_before: str, key_after: str,
                     streams_closed: bool,
                     device_changed: bool = True) -> tuple[bool, str | None]:
    """Did a portaudio refresh actually reconcile with the device change that
    triggered it? Pure — no sounddevice, no disk — so the fixture is just
    two strings and a bool.
    `key_before`/`key_after` are `device_key()`'s ids now (§2.11.7), not the
    device names they used to be, and that changes what this function's
    second check is actually guarding against. See
    device-change-diagnosis.md §3: the AirPods left,
    `_refresh_portaudio()` silently failed to reconcile PortAudio's own
    device list, and the *old*, PortAudio-backed `device_key()` kept
    resolving to the AirPods pair — a cache HIT that answered "uncoupled"
    for a room that no longer had earphones in it. `device_key()` no longer
    reads PortAudio at all, so that specific mechanism cannot recur upstream
    of this function any more — but the check here is kept, deliberately,
    as the net for whatever else can make `key_after` not reflect the device
    that is live *now*, rather than trusting that a refresh which raised
    nothing must have taken.

    Two ways the reflection can be wrong, both cause for forcing a fresh
    `measure()` rather than trusting whatever the cache says for `key_after`:

    - `streams_closed` is False: `mouth.close_output()` / `ears.close_input()`
      timed out, so `_refresh_portaudio()` tore PortAudio down under a stream
      it still thinks is open — the exact case their docstrings warn leaves
      the *next* stream bound to an instance that no longer exists.
    - `key_before == key_after` **and a device change is what triggered
      this**: a device change fired (CoreAudio said so), but the coupling
      cache key didn't move at all — today that means
      `DeviceChanges.current()` itself didn't reflect the change yet, since
      that is the only PortAudio-free source left in the key. Kept as the
      same defensive net regardless of which layer produced the mismatch.

    `device_changed` was added later and this arm is the reason the
    check now does anything at all. Two defects, both of which forced a
    useless re-measurement on every single switch:

    - `key_before` was sampled after the watcher had already observed the new
      default, so it equalled `key_after` by construction (`session.py`'s
      `_last_device_key` is the fix, and its comment is the long version).
    - Even with a true "before" value, the two other callers of
      `_reprobe_posture` — waking from sleep, and `/remeasure` — legitimately
      see an unmoved key, because on those paths nothing claimed a device had
      moved. Firing this arm there would force a chime on every wake, which
      is exactly what the user asked to stop: a re-measurement taken under
      whatever noise happens to be in the room produces a worse number than
      the one already on disk, and then that number degrades cancellation for
      the rest of the session.

    So the arm asks for evidence of a contradiction, not merely of sameness.
    With both fixed it fires approximately never, which is the correct rate
    for a guard against a device list that failed to reconcile.

    Returns (should_force_remeasure, warning). `warning` is None only when
    neither condition holds; the caller reports it at a level that survives
    outside DEBUG — this is exactly the failure the diagnosis note found
    invisible on every log on disk.
    """
    if not streams_closed:
        return True, (
            "an audio stream had not closed before the portaudio refresh — "
            "forcing a fresh room measurement rather than trusting a device "
            "list that may be bound to an instance that no longer exists"
        )
    if device_changed and key_before == key_after:
        return True, (
            f"the coupling cache key is still {key_after!r} after a device "
            "change — forcing a fresh room measurement instead of trusting "
            "a coupling cache entry that may be keyed to the device that "
            "just left"
        )
    return False, None


# ---------------------------------------------------------------------------
# The canceller's own audible self-check — cached the same way coupling is.
# ---------------------------------------------------------------------------
#
# `darwin/audio.py`'s `self_check()` (and `windows/audio.py`'s) plays its own
# short probe — the same `_probe_signal` chime, half a second of it — to prove
# the canceller is actually cancelling, not merely open. Until now it ran
# through `verify()` on every single process start, because `select._build`
# calls `verify()` unconditionally: the coupling cache stops the room-coupling
# chime from repeating, but this second, independent chime played anyway,
# which is the audible-on-every-launch fault this cache fixes.
#
# The reasoning is the coupling cache's, applied one level up: cancellation
# quality is a property of the device pair, the OS build and the
# implementation measuring it — not of the process that happens to be running
# right now — so a verdict already reached about all three need not be
# reached again. `_VERIFY_CACHE_PATH` is a separate file from
# `_CACHE_PATH` rather than a second namespace inside it: the two caches are
# read and invalidated on different events (this one is thrown out by
# `invalidate_verify` the moment the session hears its own echo; the coupling
# cache never is, by design — see the module docstring) and a shared key
# space between two independently-invalidated caches is exactly the kind of
# thing that reads fine until the day one write clobbers the other's key.
_VERIFY_CACHE_PATH = str(paths.home() / "canceller_verify.json")


def _os_version() -> str:
    """A short, best-effort name for the OS build a verdict was reached
    under, folded into the verify-cache key alongside the device pair.

    Cancellation quality is not only a per-device fact — it is a per-driver,
    per-OS-release one too: a macOS update can change how VoiceProcessingIO
    behaves, and a Windows update can add or remove the driver AEC object
    `wasapi_comms` depends on. Neither event changes `device_key()` at all,
    so without this a verdict measured on last month's OS would go on
    answering for this month's silently. Best-effort and never raises: an OS
    this can't identify just contributes a constant, which costs one extra
    probe rather than a wrong answer.
    """
    import platform as _platform
    try:
        system = _platform.system()
        if system == "Darwin":
            release = _platform.mac_ver()[0]
        elif system == "Windows":
            release = _platform.win32_ver()[1]
        else:
            release = _platform.release()
        return f"{system}-{release}" if release else (system or "unknown")
    except Exception:
        return "unknown"


# Bumped when the way a verdict is reached changes, so passes cached under the
# old judgement are never read back. 2: wasapi_comms is judged against a raw
# measurement, not the absolute AEC_MAX_LEAK.
_VERIFY_VERSION = 2


def verify_cache_key(audio_id: str) -> str:
    """The cache key for a canceller self-check verdict.

    `device_key_for`'s pair identity, plus the OS build, so a verdict
    measured under one device pair, implementation *and* OS release never
    answers for another. `audio_id` is the implementation's own `id`
    (`"coreaudio_vpio"`, `"wasapi_comms"`, `"wasapi_apm"`, …) — on Windows
    this is what keeps the comms/apm choice honest: the two candidates carry
    different ids, so a passing `wasapi_comms` verdict for this device pair
    can never be read back for `wasapi_apm`, or the other way round.
    """
    return f"{device_key_for(audio_id)}|os={_os_version()}|v={_VERIFY_VERSION}"


def _load_verify_cache() -> dict:
    try:
        with open(_VERIFY_CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        # A missing, truncated or hand-edited cache is not a reason to fail
        # to start — worst case every pair re-probes once.
        return {}


def _save_verify_cache(cache: dict) -> None:
    try:
        disk.write_json_atomic(_VERIFY_CACHE_PATH, cache, sort_keys=True)
    except Exception:
        pass


def cached_verify(audio_id: str) -> tuple[str, float | None] | None:
    """The stored PASSING self-check verdict for this pair, or None.

    None means "run the audible probe" — a cache miss, a key that has never
    been measured under this OS build, `COUPLING_PROBE` switched off, or (see
    `write_verify_pass`) a cache that has never held anything but a pass in
    the first place. There is no failing-verdict branch to speak of here:
    this is the whole of the "a failed verdict is not cached as pass" rule —
    a verdict this function can find is, definitionally, one that passed.

    Returns `(detail, erle_db)` on a hit — the sentence `self_check()` would
    have produced, and the ERLE number if one was recorded, so a cache hit
    can still populate `cancellation()`'s report instead of leaving it blank.
    """
    if not CFG.COUPLING_PROBE:
        return None
    entry = _load_verify_cache().get(verify_cache_key(audio_id))
    if not (isinstance(entry, dict) and entry.get("ok") is True
            and isinstance(entry.get("detail"), str)):
        return None
    erle = entry.get("erle_db")
    return entry["detail"], (float(erle) if isinstance(erle, (int, float))
                             else None)


def write_verify_pass(audio_id: str, detail: str,
                      erle_db: float | None) -> None:
    """Record a passing self-check, so the next start can skip the probe.

    Called only on `ok=True` — there is deliberately no way to write a
    failing verdict here, which is `coupling.py`'s own rule
    (`RoomUnmeasurable`, `entry_is_measurement`) applied one level up: a
    verdict that was not a clean pass is not evidence worth keeping, and the
    safe failure mode is one more audible probe at the next launch, not a
    bad verdict trusted forever. A caller with a failing `(ok, detail)` from
    `self_check()` simply never calls this.
    """
    if not CFG.COUPLING_PROBE:
        return
    key = verify_cache_key(audio_id)
    cache = _load_verify_cache()
    cache[key] = {"ok": True, "detail": detail, "erle_db": erle_db}
    _save_verify_cache(cache)


def invalidate_pair() -> bool:
    """Forget an 'earphones' verdict for the current pair; True if one went.

    For the one contradiction the session can prove: our own words came back
    through the mic while the stored verdict said nothing could. Only an
    uncoupled entry is dropped — a coupled one being wrong costs a
    canceller, not an echo. Never raises.
    """
    try:
        key = device_key()
        cache = _load_cache()
        entry = cache.get(key)
        if not isinstance(entry, dict) or entry.get("coupled") is not False:
            return False
        del cache[key]
        _save_cache(cache)
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] heard our own echo on a pair stored as "
                 f"earphones ({key}) — dropping that verdict; the next "
                 "start assumes speakers", ui.QUIET)
        return True
    except (KeyboardInterrupt, GeneratorExit):
        raise
    except BaseException:                       # noqa: BLE001
        return False


def forget_pair(pair: str) -> int:
    """Drop everything stored about one device pair; how many entries went.

    `pair` is the `"<output id> → <input id>"` label `device_key()` writes —
    ids, never names (ADR 0035). Both existing caches are cleared, because
    "the first time we meet a device" is two chimes: the room-coupling probe
    (`coupling.json`) and the canceller's own self-check
    (`canceller_verify.json`, one entry per implementation and OS build).
    Entries filed under the older `"<audio id>|<pair>"` form go too,
    or a forgotten pair would answer again from its legacy twin. Unlike
    `invalidate_pair` this drops a coupled verdict as well — it is asked for
    by a person, not inferred from a contradiction. Never raises: a cache
    that cannot be written reports what it did manage to remove.
    """
    removed = 0
    try:
        suffix = f"|{pair}"
        cache = _load_cache()
        gone = [k for k in cache if k == pair or (
            k.endswith(suffix)
            and k[:-len(suffix)] not in _NOT_AN_IMPLEMENTATION
            and "|" not in k[:-len(suffix)])]
        if gone:
            for k in gone:
                del cache[k]
            _save_cache(cache)
            removed += len(gone)
        verify = _load_verify_cache()
        gone = [k for k in verify if verify_pair_of(k) == pair]
        if gone:
            for k in gone:
                del verify[k]
            _save_verify_cache(verify)
            removed += len(gone)
    except (KeyboardInterrupt, GeneratorExit):
        raise
    except BaseException:                       # noqa: BLE001
        return removed
    if removed:
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] forgot the stored checks for {pair}; the next "
                 "time it is used it is checked again", ui.QUIET)
    return removed


def verify_pair_of(key: str) -> str | None:
    """The `"<output> → <input>"` part of a `verify_cache_key`
    (`"<audio id>|<pair>|os=<build>|v=<n>"`; the pre-version `"...|os=<build>"`
    shape is still read, so old entries are forgotten too), or None for any
    other shape."""
    parts = key.split("|")
    return parts[1] if len(parts) in (3, 4) and parts[2].startswith("os=") else None


def invalidate_verify(audio_id: str | None = None) -> None:
    """Throw away the cached self-check verdict for the current pair.

    The counterpart to `write_verify_pass`: called from `session.py`'s echo
    gate the moment it genuinely believes the microphone just heard our own
    speaker despite the canceller (`_note_echo_observed`, not the "glass
    broken" override — that path exists precisely because three convictions
    running were judged a wrong classifier, not real echo, and invalidating
    on it would throw away a good verdict over a bad reading). A verdict this
    session just watched fail in practice is not evidence worth keeping
    either, cached or not, so the fix is the same shape as a device change:
    forget it, and let the next start measure fresh.

    `audio_id` is optional because most callers already know it (the audio
    object itself, from inside `session.py`); left `None`, this resolves it
    through `platform_select` — safe here, unlike inside `device_key_for`'s
    own callers, because every caller of *this* function is mid-session,
    long after audio selection was memoised, never mid-`_build`.
    """
    if not CFG.COUPLING_PROBE:
        return
    if audio_id is None:
        try:
            audio = platform_select.use(platform_services.AUDIO)
            audio_id = "none" if is_absent(audio) else audio.id
        except Exception:
            return
    key = verify_cache_key(audio_id)
    cache = _load_verify_cache()
    if cache.pop(key, None) is not None:
        _save_verify_cache(cache)
        ui.event(ui.KIND_NOTICE,
                 f"[coupling] heard our own echo — invalidating the cached "
                 f"canceller self-check for {key}; the next start re-probes",
                 ui.QUIET)
