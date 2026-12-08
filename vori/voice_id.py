"""Whose voice is this — mine or yours?

The echo guard used to answer that from the transcript alone: if the words match
what we just said, it's the room. That works on a real feedback loop and fails on
the most useful thing you can say, which is a short phrase agreeing with the
sentence you just heard. "Go ahead" matches almost anything, so permission to
proceed got binned as our own echo.

Acoustics answer it better, and the problem here is far easier than speaker
identification in general. We are not asking "who is talking" out of all possible
people. We are asking whether this is ONE fixed, known voice — the Kokoro voice
we synthesise with, the same one every session. That question is answerable from
pitch alone, with no model, no download, and about a millisecond of work.

Two references, both measured rather than assumed:

- **Ours** is calibrated once at startup, from audio we synthesised ourselves. We
  don't have to guess what `af_heart` sounds like; we can just listen to it.
- **Yours** accumulates over the session, from utterances that were accepted as
  real turns. No enrolment step, no reading a passage out loud.

And it abstains. If the two pitches are close — a high-voiced user against a
high-voiced TTS — this returns UNKNOWN rather than a coin flip, and the caller
falls back to the checks it had before. A classifier that is confidently wrong
about who is speaking is worse than no classifier, because the failure mode is
ignoring you entirely.

Pitch alone has two holes, and enrolment closes both. It cannot judge anything
until it has already accepted turns of yours to average — so early in a session,
when the feedback loop is loudest, every verdict is UNKNOWN. And one number per
utterance is thin enough that the caller has to keep a loudness escape hatch,
which a speaker in a quiet room trips constantly.

So there is a second, stronger reference: a timbre embedding built from MFCC
statistics. Not a general speaker-identification model — we are still answering a
two-way question against one fixed synthetic voice, and mel-cepstral means and
variances separate that cleanly. It costs a couple of milliseconds, needs no
download, and runs on numpy and scipy, both of which are already here for other
reasons. When an enrolled embedding exists it decides; pitch stays as the
fallback for sessions that skip enrolment.
"""
from __future__ import annotations

import numpy as np

from .config import CFG

# Who the audio belongs to, or an honest refusal to say.
MINE, YOURS, UNKNOWN = "mine", "yours", "unknown"

# Human speech, generously bounded. Anything outside this is not a voice pitch
# and its "period" is an artefact of noise.
_F0_MIN, _F0_MAX = 60.0, 400.0


def estimate_f0(audio: np.ndarray, sr: int) -> float | None:
    """Median fundamental frequency over the voiced frames, or None.

    Autocorrelation rather than anything cleverer: we don't need the pitch
    contour, we need one number per utterance that's stable enough to compare
    against another number. Frames that aren't clearly periodic are dropped
    rather than smoothed, because an unvoiced frame's peak is noise and
    averaging it in is how you get a confident wrong answer.
    """
    if audio is None or len(audio) < sr // 20:
        return None
    x = np.asarray(audio, dtype=np.float32).reshape(-1)

    frame = int(sr * 0.040)          # 40 ms — two periods of the lowest pitch
    hop = int(sr * 0.020)
    min_lag = max(2, int(sr / _F0_MAX))
    max_lag = min(frame - 1, int(sr / _F0_MIN))
    if max_lag <= min_lag:
        return None

    # Loud frames only. Quiet ones are between words, and their autocorrelation
    # peak says more about the room than about anyone's vocal folds.
    frames = [x[i:i + frame] for i in range(0, max(1, len(x) - frame), hop)]
    if not frames:
        return None
    energies = np.array([float(np.sqrt(np.mean(f * f))) for f in frames])
    floor = max(1e-4, float(np.median(energies)))

    picks: list[float] = []
    for f, e in zip(frames, energies):
        if e < floor:
            continue
        f = f - float(np.mean(f))
        norm = float(np.dot(f, f))
        if norm <= 0:
            continue
        ac = np.correlate(f, f, mode="full")[len(f) - 1:]
        seg = ac[min_lag:max_lag]
        if not len(seg):
            continue
        lag = int(np.argmax(seg)) + min_lag
        # A periodic frame's peak is a large fraction of the zero-lag energy.
        # Below this it's noise with a bump in it, and the lag is meaningless.
        if ac[lag] / norm < 0.30:
            continue
        picks.append(sr / lag)

    if len(picks) < 3:
        return None
    return float(np.median(picks))


def _mel_filterbank(n_filters: int, n_fft: int, sr: int) -> np.ndarray:
    """Triangular mel filters, low to high, as a (n_filters, bins) matrix."""
    def to_mel(f: float) -> float:
        return 2595.0 * np.log10(1.0 + f / 700.0)

    def from_mel(m: float) -> float:
        return 700.0 * (10.0 ** (m / 2595.0) - 1.0)

    low, high = 50.0, min(8000.0, sr / 2.0)
    points = np.linspace(to_mel(low), to_mel(high), n_filters + 2)
    freqs = np.array([from_mel(m) for m in points])
    bins = np.floor((n_fft + 1) * freqs / sr).astype(int)
    bins = np.clip(bins, 0, n_fft // 2)

    fb = np.zeros((n_filters, n_fft // 2 + 1), dtype=np.float32)
    for i in range(n_filters):
        left, centre, right = bins[i], bins[i + 1], bins[i + 2]
        if centre == left:
            centre = left + 1
        if right == centre:
            right = centre + 1
        if right > n_fft // 2:
            break
        fb[i, left:centre] = np.linspace(0.0, 1.0, centre - left, endpoint=False)
        fb[i, centre:right] = np.linspace(1.0, 0.0, right - centre, endpoint=False)
    return fb


_FB_CACHE: dict[tuple[int, int, int], np.ndarray] = {}


# A frame's autocorrelation peak, as a fraction of its own energy, above which
# we call it periodic. Same bar `estimate_f0` uses to accept a pitch reading:
# below it the peak is noise with a bump in it.
_VOICED_MIN_PERIODICITY = 0.30


def _voiced_mask(frames: np.ndarray, sr: int) -> np.ndarray:
    """Which of these frames were made by vocal folds rather than by a room.

    Autocorrelation in the pitch band, one verdict per frame. Vectorised via
    FFT because this runs on every utterance, on the turn's critical path.
    """
    n = frames.shape[1]
    min_lag = max(2, int(sr / _F0_MAX))
    max_lag = min(n - 1, int(sr / _F0_MIN))
    if max_lag <= min_lag:
        return np.ones(len(frames), dtype=bool)

    f = frames - frames.mean(axis=1, keepdims=True)
    energy = np.einsum("ij,ij->i", f, f)
    spec = np.fft.rfft(f, n=2 * n, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), n=2 * n, axis=1)[:, :n]

    # At lag L only n-L samples overlap, so a raw peak shrinks as the lag grows
    # and the test gets quietly harsher the lower the voice. Undo that taper, or
    # a deep voice reads as unvoiced and gets thrown out as noise.
    taper = n / np.maximum(1.0, n - np.arange(n, dtype=np.float32))
    peak = (ac * taper)[:, min_lag:max_lag].max(axis=1)

    with np.errstate(divide="ignore", invalid="ignore"):
        score = np.where(energy > 0, peak / np.maximum(energy, 1e-12), 0.0)
    return score >= _VOICED_MIN_PERIODICITY


def embed(audio: np.ndarray, sr: int) -> np.ndarray | None:
    """A timbre fingerprint: per-coefficient mean and spread of the MFCCs.

    Deliberately *not* cepstral-mean-normalised. Removing the long-term mean is
    standard when you want to cancel the channel and keep the phonemes; here the
    channel — vocal tract, microphone, the fact that one of these voices was
    never in a room at all — is exactly the signal we're after.

    Only the voiced frames count. Silence between words has a cepstrum, and it
    is the room's, not anyone's.
    """
    if audio is None:
        return None
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    frame = int(sr * 0.025)
    hop = int(sr * 0.010)
    if len(x) < frame * 8:          # under ~0.2 s of speech isn't a fingerprint
        return None

    x = np.append(x[0], x[1:] - 0.97 * x[:-1])      # pre-emphasis
    n_fft = 1 << int(np.ceil(np.log2(frame)))
    window = np.hamming(frame).astype(np.float32)

    starts = np.arange(0, len(x) - frame, hop)
    raw = np.stack([x[s:s + frame] for s in starts])

    # Loudness used to stand in for this, and it selected for the wrong thing.
    # A median-energy bar keeps whatever is loudest in the clip, which on a mic
    # inches from your face is as easily chewing, a keyboard or a door as it is
    # a voice — and those same sounds drag the median up until real speech falls
    # below the bar and is dropped in their favour. The fingerprint then belongs
    # to the noise, the timbre gate says "not you", and a whole turn is binned.
    # Periodicity asks what energy was only ever a proxy for: vocal folds or not.
    keep = _voiced_mask(raw, sr) & (np.sqrt(np.mean(raw * raw, axis=1)) >= 1e-4)
    if keep.sum() < 8:
        # Not enough voiced audio to fingerprint. Returning None makes the
        # callers abstain, which is the right answer — a verdict drawn from
        # unvoiced audio is exactly how a turn gets thrown away.
        return None
    frames = raw[keep] * window

    spectrum = np.abs(np.fft.rfft(frames, n=n_fft)) ** 2
    key = (26, n_fft, sr)
    if key not in _FB_CACHE:
        _FB_CACHE[key] = _mel_filterbank(26, n_fft, sr)
    mel = np.log(spectrum @ _FB_CACHE[key].T + 1e-10)

    from scipy.fftpack import dct
    coeffs = dct(mel, type=2, axis=1, norm="ortho")[:, 1:14]   # drop c0 (loudness)

    vec = np.concatenate([coeffs.mean(axis=0), coeffs.std(axis=0)])
    norm = float(np.linalg.norm(vec))
    if norm <= 0 or not np.isfinite(norm):
        return None
    return (vec / norm).astype(np.float32)


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Cosine similarity of two unit embeddings, in [-1, 1]."""
    return float(np.dot(a, b))


def _blend(base: np.ndarray, new: np.ndarray, weight: float = 0.5) -> np.ndarray:
    """Move the reference a little toward a new observation, staying unit-length.

    A slow weight on purpose. Your voice at hour two is the same voice; the
    things that actually shift the mean are a cold, a different chair, and the
    occasional echo we misjudged — and only the last of those is worth resisting.
    """
    mixed = (1.0 - weight) * base + weight * new
    norm = float(np.linalg.norm(mixed))
    return base if norm <= 0 else (mixed / norm).astype(np.float32)


class VoicePrint:
    """Running pitch references for both speakers, and the comparison.

    Deliberately holds medians rather than distributions. A median over the last
    N utterances survives one odd transcription; a Gaussian fitted to a handful
    of samples mostly encodes how few samples there are.
    """

    def __init__(self) -> None:
        self._mine: float | None = None
        self._yours: list[float] = []
        self._mine_emb: np.ndarray | None = None
        self._yours_emb: np.ndarray | None = None
        self._enrolled = False
        # How much of you has gone into the reference, for deciding when it has
        # earned the same trust a read passage gets. Only turns that were
        # actually folded in count — a rejected observation taught us nothing.
        self._yours_turns = 0
        self._yours_secs = 0.0

    # -- learning ------------------------------------------------------------

    def calibrate_mine(
        self, audio: np.ndarray, sr: int, timbre: bool = True
    ) -> float | None:
        """Measure our own voice.

        The two halves do not tolerate the same audio. Pitch is a single
        frequency and survives a change of path — synthesised or recorded, the
        voice is saying the same note. Timbre does not: `embed` lays its mel
        bank across 0..sr/2, so the same voice fingerprints differently at
        24 kHz than at 16 kHz, and the microphone adds a colouring of its own on
        top. Fingerprinting clean TTS output and comparing it against a
        reference taken through the mic therefore measures the path, not the
        speaker — everything arriving by microphone leans "yours", our own echo
        included, while your real turns get attributed to us.

        So `timbre=False` for synthesised audio: take the pitch and leave the
        embedding unset, which makes `whose_embedding` abstain rather than
        answer confidently off an incomparable pair.
        """
        f0 = estimate_f0(audio, sr)
        if f0 is not None:
            self._mine = f0
        if timbre:
            self._mine_emb = embed(audio, sr)
        return f0

    def enrol_yours(self, audio: np.ndarray, sr: int) -> bool:
        """Take your reference from a passage read at startup.

        The one thing the running average can't give us: a trustworthy answer on
        the very first utterance. Averaged in with anything already observed, so
        re-enrolling mid-session sharpens the reference rather than replacing it
        with whichever four seconds happened to be last.
        """
        vec = embed(audio, sr)
        if vec is None:
            return False
        self._yours_emb = vec if self._yours_emb is None else _blend(self._yours_emb, vec)
        self._enrolled = True
        f0 = estimate_f0(audio, sr)
        if f0 is not None:
            self._yours.append(f0)
        return True

    def observe_yours(self, audio: np.ndarray, sr: int) -> None:
        """Fold in an utterance that was accepted as a real turn of yours.

        Only accepted turns, never candidates — otherwise a genuine echo that
        slipped through would teach the model that our voice is your voice, and
        the check would degrade toward useless over a session rather than
        improve.

        "Accepted" turned out not to be a strong enough filter on its own. The
        acceptance path has its own escape hatches, so an echo loud enough to
        trip one arrives here labelled as yours and moves the reference a little
        toward our voice. Repeat that and the two references converge, every
        verdict falls under the margin, and the check silently stops answering —
        the exact drift that kept the hard gate switched off.

        So once both references exist, an observation has to agree with them
        before it may change them: we fold in what the timbre check positively
        attributes to you, and drop what it calls ours or can't place. The
        reference can still track a cold or a new chair, because those still
        read as you; it can no longer be walked toward the voice it is supposed
        to be distinguishing itself from.
        """
        vec = embed(audio, sr)
        if vec is not None:
            if self._yours_emb is None:
                self._yours_emb = vec
            elif self._mine_emb is None:
                self._yours_emb = _blend(self._yours_emb, vec, weight=0.15)
            else:
                s_mine = similarity(vec, self._mine_emb)
                s_yours = similarity(vec, self._yours_emb)
                if s_yours - s_mine >= CFG.VOICEID_EMB_MARGIN:
                    self._yours_emb = _blend(self._yours_emb, vec, weight=0.15)
                else:
                    return      # not confidently yours: don't learn from it
            self._note_enrolment(len(audio) / float(sr))
        f0 = estimate_f0(audio, sr)
        if f0 is None:
            return
        self._yours.append(f0)
        if len(self._yours) > 40:
            self._yours.pop(0)

    def _note_enrolment(self, seconds: float) -> None:
        """Decide when the running reference has earned a read passage's trust.

        The passage bought exactly one thing: a reference that exists before the
        first utterance. It charged a scripted exchange for it every session, and
        the audio it collected was worse than what arrives anyway — a passage is
        read, and nobody reads in the voice they converse in.

        So the sample is simply the first few things you say. They are already
        being folded in; all that was missing was the point at which we stop
        treating the result as provisional. Both thresholds are required, and
        only observations that survived the drift check above are counted, so
        this can't be reached by an echo we misjudged.

        The last test is the one that matters: if the reference we've built sits
        this close to our own, it has been walked onto the wrong voice, and
        promoting it would hand the hard gate to the feedback loop. Better to
        stay unenrolled forever than to enrol confidently onto ourselves.
        """
        if self._enrolled or not CFG.VOICEID_AUTOENROL:
            return
        self._yours_turns += 1
        self._yours_secs += seconds
        if (
            self._yours_turns < CFG.VOICEID_AUTOENROL_TURNS
            or self._yours_secs < CFG.VOICEID_AUTOENROL_SECONDS
        ):
            return
        if self._mine_emb is not None and self._yours_emb is not None:
            if similarity(self._yours_emb, self._mine_emb) > 1.0 - CFG.VOICEID_EMB_MARGIN:
                return
        self._enrolled = True

    # -- deciding ------------------------------------------------------------

    @property
    def mine(self) -> float | None:
        return self._mine

    @property
    def yours(self) -> float | None:
        return float(np.median(self._yours)) if self._yours else None

    @property
    def ready(self) -> bool:
        """Both references known, and far enough apart to be worth using.

        The separation test is the important half. Two voices a couple of
        semitones apart cannot be told apart by pitch, and pretending otherwise
        would silently start dropping your turns.
        """
        if self._mine is None or not self._yours:
            return False
        return self._separation() >= CFG.VOICEID_MIN_SEPARATION

    def _separation(self) -> float:
        """Distance between the two references, in octaves."""
        mine, yours = self._mine, self.yours
        if not mine or not yours:
            return 0.0
        return abs(np.log2(yours / mine))

    @property
    def embedded(self) -> bool:
        """Both timbre references exist, so the stronger test can run."""
        return self._mine_emb is not None and self._yours_emb is not None

    @property
    def enrolled(self) -> bool:
        return self._enrolled and self.embedded

    def whose_embedding(self, audio: np.ndarray, sr: int) -> tuple[str, float]:
        """Timbre verdict and its confidence — the gap between the two matches.

        Returned separately from `whose` because the caller treats an enrolled
        verdict differently: it's trusted on its own, without the loudness
        override that pitch needs.
        """
        if not self.embedded:
            return UNKNOWN, 0.0
        vec = embed(audio, sr)
        if vec is None:
            return UNKNOWN, 0.0
        s_mine = similarity(vec, self._mine_emb)
        s_yours = similarity(vec, self._yours_emb)
        gap = abs(s_mine - s_yours)
        if gap < CFG.VOICEID_EMB_MARGIN:
            return UNKNOWN, gap
        return (MINE if s_mine > s_yours else YOURS), gap

    def whose(self, audio: np.ndarray, sr: int) -> str:
        """MINE, YOURS, or UNKNOWN — and UNKNOWN is a perfectly good answer."""
        if not CFG.VOICEID:
            return UNKNOWN
        # Timbre first when we have both references: it answers on the first
        # utterance of a session, which is exactly when pitch cannot.
        verdict, _ = self.whose_embedding(audio, sr)
        if verdict != UNKNOWN:
            return verdict
        if not self.ready:
            return UNKNOWN
        f0 = estimate_f0(audio, sr)
        if f0 is None:
            return UNKNOWN
        mine, yours = float(self._mine), float(self.yours)
        # Compare in octaves, not hertz: pitch is perceived and produced
        # multiplicatively, so 100→150 Hz and 200→300 Hz are the same distance.
        d_mine = abs(np.log2(f0 / mine))
        d_yours = abs(np.log2(f0 / yours))
        # Require a clear winner. Near the midpoint, say so.
        if d_mine < d_yours * CFG.VOICEID_MARGIN:
            return MINE
        if d_yours < d_mine * CFG.VOICEID_MARGIN:
            return YOURS
        return UNKNOWN

    def describe(self) -> str:
        mine = f"{self._mine:.0f}Hz" if self._mine else "—"
        yours = f"{self.yours:.0f}Hz" if self.yours else "—"
        if self.embedded:
            timbre = similarity(self._mine_emb, self._yours_emb)
            tag = "enrolled" if self._enrolled else "learned"
            extra = f" · timbre {tag}, {timbre:+.2f} apart"
        else:
            extra = ""
        return (
            f"voiceprint: mine {mine} · yours {yours} "
            f"({len(self._yours)} samples, {self._separation():.2f} octaves apart)"
            + extra
        )
