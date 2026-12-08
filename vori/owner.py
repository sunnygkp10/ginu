"""Is the person talking the one this session belongs to?

`voice_id.py` answers a narrower question well: is this audio the one fixed
Kokoro voice coming back through the mic, or not. That's a closed, two-way
problem against a known synthetic reference, and MFCC means and variances are
plenty for it — the docstring there explains exactly why nothing stronger was
worth building.

This is a different problem. "Is this the owner" has to hold up against
anyone who might be in the room — a partner, a colleague, a call on speaker —
not just against one synthetic voice. That's open-set speaker verification,
and a hand-rolled cepstral summary is not shown to work for it; the acoustic
cues that separate two human voices in the same range are subtler than the
ones that separate a human from a text-to-speech model.
So this reaches for an actual speaker-embedding model instead: Resemblyzer's
pretrained GE2E encoder, the small LSTM behind Real-Time-Voice-Cloning's
speaker verification. It ships its own weights in the package (17 MB, no
runtime download), needs no more than numpy/librosa/torch to run, and torch
is already a dependency here via silero-vad. Once warmed up it embeds a
few seconds of audio in 18-70ms on CPU, up to ~140ms p90 on a long clip
(this used to say
"single-digit milliseconds", which was off by roughly an order of
magnitude) — still small next to a Whisper transcription, and small enough
that `Session._check_owner` runs it on the chunk pool in parallel with the
tail transcription rather than paying it serially (see
`Ears.submit_owner_embed`).

The encoder itself is no longer here. Since T1.3 (platform-independence
design §1.1, §2.6) it is an inference backend —
`vori/inference/backends/fingerprint_resemblyzer.py`. The `webrtcvad`/
`pkg_resources` shim that used to come with it is gone: T4.3 vendored the
encoder class itself into `_resemblyzer_encoder.py`, so no code here or
there imports the `resemblyzer` package at runtime at all. What stayed
is everything this file is actually for: the enrolment policy, the
similarity measure, `OwnerPrint` and its reinforcement, and the rule that
`embed` returning None is an abstention and never a rejection.

`embed` below is the same function under the same name with the same
callers — `Session._check_owner`, `Ears.submit_owner_embed`, the shadow
report — and a role object behind it. A machine with no fingerprint
backend is not a crash: the role reads `Absent`, `embed` returns None, and
the session behaves exactly as it does with OWNER_VERIFY off (FR-2).
Enrolment is guided and explicit.
Nothing the microphone hears in ordinary use ever builds or moves the print:
it is recorded only by `owner_enrol.GuidedEnrolment`, five quality-checked
samples read on request, written once, read back and verified before anyone
is told it succeeded. The print is then frozen — no reinforcement from live
speech, which is how a print drifts onto a TV or a child. Re-record is the
remedy for a voice or microphone that changed.
The file carries a `guided` marker. A print without one was written by the
old implicit enrolment (lockout came from one) and is
`legacy`: left on disk untouched, never trusted to refuse anyone. A file
that cannot be read is `unreadable`: set aside as `owner.json.bad-<date>`
and treated as no print. Every reader of `confident` therefore abstains on
anything but a guided, readable print, by construction.
There is one print per microphone (`OwnerPrints`, keyed by `mic_key`): the same
voice scores far lower on a mic it was not recorded on. A file from before that is read
as the one `unknown` print and is not rewritten until something is saved.

Whether the gate runs at all is `detection_active()`, read live on every
check: the env override, else the person's persisted preference
(CFG.OWNER_PREF_PATH, never inside the print file, so deleting the print
never changes the preference and toggling never touches the print), else
"a guided print is recorded". Only an explicit delete (the settings button
or `/owner reset`) removes the file.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

import numpy as np

from .config import CFG
from .inference import roles, select
from .state import disk

# -- the switch ---------------------------------------------------------------

PRINT_NONE = "none"
PRINT_LEGACY = "legacy"
PRINT_RECORDED = "recorded"
PRINT_UNREADABLE = "unreadable"

PREF_DEFAULT = "default"
PREF_ON = "on"
PREF_OFF = "off"
_PREFS = (PREF_DEFAULT, PREF_ON, PREF_OFF)

_pref_lock = threading.Lock()


def _note(message: str) -> None:
    """One line on stderr for the few things here that must not pass
    silently (a print set aside, a preference that would not save). This
    module sits below the session and has no `ui`; the session repeats the
    important ones on screen."""
    try:
        import sys
        print(f"[owner] {message}", file=sys.stderr)
    except Exception:
        pass


def preference() -> str:
    """The person's persisted choice: "default", "on" or "off".

    Read from disk on every call — it is one tiny file, `_check_owner` asks
    once per utterance, and reading live is what makes the toggle take
    effect on the next utterance with no restart and no cache to go stale.
    Missing or unreadable reads as "default": a broken preference file must
    never be the reason the gate turns on.
    """
    try:
        with open(os.path.expanduser(CFG.OWNER_PREF_PATH), encoding="utf-8") as f:
            value = json.load(f).get("owner_detection", PREF_DEFAULT)
    except (OSError, ValueError, AttributeError):
        return PREF_DEFAULT
    return value if value in _PREFS else PREF_DEFAULT


def _read_pref_file() -> dict:
    try:
        with open(os.path.expanduser(CFG.OWNER_PREF_PATH), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def set_preference(value: str) -> None:
    """Persist the choice. Raises OSError if it cannot be written, so the
    act that called it can say so instead of claiming a change it didn't
    make. Never touches the print file, nor the strictness line that shares
    this file."""
    if value not in _PREFS:
        raise ValueError(f"unknown owner-detection preference {value!r}")
    with _pref_lock:
        data = _read_pref_file()
        data["owner_detection"] = value
        disk.write_json_atomic(
            os.path.expanduser(CFG.OWNER_PREF_PATH), data, indent=None)


def line_override() -> float | None:
    """The acceptance line the person set by hand, or None for automatic.

    Read from disk on every call, like `preference()`: that is what makes
    the slider apply on the next utterance with no restart. A missing,
    unreadable or out-of-range value reads as None — a broken file must
    fall back to the automatic line, never to an arbitrary one.
    """
    value = _read_pref_file().get("owner_line")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if LINE_MIN <= value <= LINE_MAX else None


def set_line(value: float | None) -> None:
    """Persist the manual line (None resets to automatic). Raises
    ValueError outside LINE_MIN..LINE_MAX and OSError if it can't be
    written. Never touches the print or the on/off preference."""
    if value is not None:
        value = round(float(value), 2)
        if not LINE_MIN <= value <= LINE_MAX:
            raise ValueError(f"the line must be between {LINE_MIN} and {LINE_MAX}")
    with _pref_lock:
        data = _read_pref_file()
        if value is None:
            data.pop("owner_line", None)
        else:
            data["owner_line"] = value
        disk.write_json_atomic(
            os.path.expanduser(CFG.OWNER_PREF_PATH), data, indent=None)


def env_override() -> str | None:
    """VORI_OWNER_VERIFY, when set: "on" or "off". None when unset.

    CFG.OWNER_VERIFY is None unless the environment (or a test) set it."""
    if CFG.OWNER_VERIFY is None:
        return None
    return PREF_ON if CFG.OWNER_VERIFY else PREF_OFF


def detection_active(print_status: str) -> bool:
    """The one accessor every owner check reads (spec §3.1).

    True when the env forces it on; or, env unset, when the preference is
    "on"; or, preference unset too, when a guided print is recorded. The env
    forcing "off" and an explicit "off" both win over a recorded print.
    Active does not mean protecting: with no recorded print the gate is
    active but abstains — see `OwnerPrint.confident`.
    """
    forced = env_override()
    if forced is not None:
        return forced == PREF_ON
    pref = preference()
    if pref != PREF_DEFAULT:
        return pref == PREF_ON
    return print_status == PRINT_RECORDED


def warm(active: bool | None = None) -> None:
    """Pay the model-load and first-inference cost at startup, not mid-turn.

    The very first call into a fresh `VoiceEncoder` is markedly slower than
    every one after it — torch spinning up its CPU kernels and thread pool.
    Measured at up to half a second on this machine. Paying that during
    startup, alongside the Whisper and Kokoro loads, means the first real
    utterance of the session isn't the one that eats it.

    `active` is the caller's `detection_active(...)` answer — this module
    cannot see the session's print. Turning detection on live calls this
    again on a thread (spec §3.1).
    """
    if not (active or CFG.OWNER_SHADOW or CFG.OWNER_GATE_PRE_ASR):
        return
    embed(np.zeros(int(CFG.SAMPLE_RATE * 0.5), dtype=np.float32), CFG.SAMPLE_RATE)


def embed(audio: np.ndarray, sr: int) -> np.ndarray | None:
    """A 256-d speaker embedding, L2-normalised, or None if it can't be trusted.

    None covers everything that makes an embedding meaningless rather than
    merely different: too little audio, a model that failed to load, a sample
    rate this pipeline never actually produces — and, since T1.3, a machine
    with no fingerprint backend at all. Every caller treats None as
    "abstain" — never as "reject" — because a verdict drawn from too little
    signal is exactly how a real turn gets thrown away, and an absent role
    has even less to say than a short clip.

    The guards and the normalisation moved with the encoder (§2.6: the
    returned vector is 256-d and L2-normalised, and the three abstentions
    are the backend's). This function is the door they are reached through,
    so `Session._check_owner`, `Ears.submit_owner_embed` and the two test
    scripts that monkeypatch this name all keep working unchanged.
    """
    slot = select.use(roles.FINGERPRINT)
    if roles.is_absent(slot):
        return None
    return slot.embed(audio, sr)


def embed_windows(audio: np.ndarray, sr: int) -> list[dict] | None:
    """The clip's embeddings window by window, voiced windows only.

    `[{"start": s, "voiced": seconds, "vec": unit vector}]`, or None when
    the backend can't (absent, or one without `embed_windows`) or the clip
    can't be trusted: every caller treats that as "no window opinion", which
    leaves the whole-clip verdict standing. Windows with less than
    `CFG.OWNER_WINDOW_MIN_VOICED` seconds of voice are dropped (silence and
    room tone have a timbre, and it is nobody's).
    """
    slot = select.use(roles.FINGERPRINT)
    if roles.is_absent(slot):
        return None
    fn = getattr(slot, "embed_windows", None)
    if fn is None:
        return None
    raw = fn(audio, sr)
    if not raw:
        return None
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    frame = max(1, int(sr * 0.025))
    n = len(x) // frame
    if n < 1:
        return None
    rms = np.sqrt(np.mean(x[:n * frame].reshape(n, frame) ** 2, axis=1))
    bar = max(1e-4, 0.15 * float(np.percentile(rms, 90)))
    voiced_frames = rms >= bar
    out = []
    for a, b, vec in raw:
        voiced = float(voiced_frames[a // frame:b // frame].sum()) * frame / sr
        if voiced >= CFG.OWNER_WINDOW_MIN_VOICED:
            out.append({"start": round(a / sr, 2), "voiced": round(voiced, 2),
                        "vec": vec})
    return out


def available() -> bool:
    """Is there a fingerprint backend to ask at all?

    Distinct from `embed` returning None, which is also what a too-short clip
    gets. The session uses this to say, once, that it is running ungated
    because the model is missing — not to decide anything.
    """
    return not roles.is_absent(select.use(roles.FINGERPRINT))


def smoke_check() -> None:
    """Raise unless the fingerprint backend answers available.

    Called by `scripts/runtime_tree.py`'s smoke step inside the pruned tree
    (`vori.owner:smoke_check`), so a build that pruned or never installed
    the voiceprint model fails the build instead of shipping an app whose
    owner detection silently never engages. `available()` locates the
    weights without importing anything heavy, so this is cheap.
    """
    if not available():
        raise RuntimeError(
            "no fingerprint backend is available in this tree (the "
            "resemblyzer weights, pretrained.pt, or torch are missing or "
            "were pruned) -- owner detection would never engage")


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Cosine similarity of two embeddings, in [-1, 1]."""
    return float(np.dot(a, b))


# -- which microphone

#: The key of a print whose microphone is not known: every v1 file loads as
#: this, and a machine that cannot tell mics apart records under it.
UNKNOWN_KEY = "unknown"

#: The key the phone's print is stored under. Phone audio is a route of its
#: own, not a microphone of this computer: it is judged only against this
#: print, and a desk print is never evidence about it (the same voice scores
#: 0.33-0.92, mostly 0.45-0.60, across the two). Not a device id, so it can
#: never collide with one `mic_key` returns.
REMOTE_KEY = "remote"
REMOTE_LABEL = "Phone"

#: The manual acceptance line's bounds (the strictness slider).
LINE_MIN, LINE_MAX = 0.40, 0.90


def _is_virtual_input(ident: str) -> bool:
    """Is this id a canceller's virtual node, or a `.monitor` loopback of an
    output, rather than a microphone?

    Linux's `module-echo-cancel` publishes a source that wraps whichever
    master it was loaded against; keying a print on it would key on the
    wrapper, and a reconfigured master would silently move the print to a
    different mic under the same key. Same normalised-name test as
    `platform/linux/audio._is_cancelling`'s fallback. Windows needs none:
    `in_use()` reads only the console role there, never the
    communications duplicate.

    A PulseAudio/PipeWire `<sink>.monitor` source is what a speaker is
    playing, not a person: it can become the default source (a user's own
    `pactl set-default-source`), and a print stored against it would key a
    voice to a loopback.
    """
    if ident.lower().endswith(".monitor"):
        return True
    return "echocancel" in "".join(c for c in ident.lower() if c.isalnum())


def mic_key(ref) -> str | None:
    """The key a print for this input is stored under, or None.

    None means "this machine cannot tell microphones apart": no ref, an
    empty id, a `name_only` ref (its id is a name, and ADR 0039 forbids
    keying on a name), or a canceller's virtual node. Pure.
    """
    if ref is None:
        return None
    ident = (getattr(ref, "id", "") or "").strip()
    if not ident or getattr(ref, "name_only", False):
        return None
    if _is_virtual_input(ident):
        return None
    return ident


def key_id(key: str | None) -> str | None:
    """What a key is called outside this process: the first 12 hex of its
    SHA-256, never the raw device id (`settings.owner` may reach a phone
    browser). The unknown key is not a device and keeps its name."""
    if key is None:
        return None
    if key == UNKNOWN_KEY:
        return UNKNOWN_KEY
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def mic_label(ref) -> str:
    """The human name of an input, for a log row or a Settings row. Never
    matched against anything."""
    if ref is None:
        return ""
    return (getattr(ref, "name", "") or getattr(ref, "id", "") or "").strip()


class PrintEntry:
    """One microphone's voiceprint, in memory (per-mic plan §4.2).

    What `OwnerPrint` used to be for the whole file, now one row of it: a
    guided centroid with its sample count, when it was recorded and the
    enrolment's leave-one-out median — or a `legacy` row (no `guided`
    marker) that is kept, written back unchanged, and never trusted.
    `confident`, `threshold` and `verify` mean exactly what they meant.
    """

    def __init__(self, key: str, label: str, centroid: np.ndarray | None, *,
                 n: int = 1, guided: bool = True,
                 recorded_at: float | None = None,
                 loo_median: float | None = None,
                 raw_embedding: list | None = None) -> None:
        self.key = key
        self.label = label
        self._centroid = centroid if guided else None
        self._raw = raw_embedding
        self._n = max(1, int(n))
        self.guided = bool(guided)
        self._recorded_at = recorded_at
        self._loo_median = loo_median

    @property
    def status(self) -> str:
        return PRINT_RECORDED if self.confident else PRINT_LEGACY

    @property
    def confident(self) -> bool:
        return self.guided and self._centroid is not None

    @property
    def samples(self) -> int:
        return self._n

    @property
    def recorded_at(self) -> float | None:
        return self._recorded_at

    @property
    def loo_median(self) -> float | None:
        return self._loo_median

    @property
    def centroid(self) -> np.ndarray | None:
        return self._centroid

    def threshold(self) -> float:
        """The live acceptance line for THIS print (lockout guard).

        min(OWNER_THRESHOLD, loo_median - OWNER_LOO_MARGIN): the enrolment's
        own leave-one-out median says how self-similar the owner's five
        samples were; a print whose own samples only agreed at 0.78 gates
        at 0.63 rather than refusing its owner at 0.70. A loose print
        gates loosely instead of locking anyone out.
        """
        if self._loo_median is None:
            return CFG.OWNER_THRESHOLD
        return min(CFG.OWNER_THRESHOLD, self._loo_median - CFG.OWNER_LOO_MARGIN)

    def score(self, vec: np.ndarray) -> float:
        return similarity(vec, self._centroid) if self._centroid is not None else 0.0

    def to_json(self) -> dict:
        if self.confident:
            row = {"label": self.label,
                   "embedding": self._centroid.tolist(), "n": self._n,
                   "guided": True, "recorded_at": self._recorded_at}
            if self._loo_median is not None:
                row["loo_median"] = round(float(self._loo_median), 4)
            return row
        # A legacy row goes back exactly as it came: kept, not trusted (D1).
        return {"label": self.label, "embedding": self._raw, "n": self._n,
                "guided": False}

    @classmethod
    def from_json(cls, key: str, label: str, data: dict) -> "PrintEntry":
        """Raises (KeyError, ValueError, TypeError, AttributeError) on a row
        that does not read — the caller sets the whole file aside."""
        raw = data["embedding"]
        vec = np.array(raw, dtype=np.float32)
        if vec.ndim != 1 or not vec.size:
            raise ValueError("embedding is not a vector")
        norm = float(np.linalg.norm(vec))
        if norm <= 0 or not np.isfinite(norm):
            raise ValueError("embedding has no direction")
        n = int(data.get("n", 1))
        guided = data.get("guided") is True
        recorded_at = data.get("recorded_at")
        loo = data.get("loo_median")
        return cls(
            key, label, (vec / norm).astype(np.float32) if guided else None,
            n=n, guided=guided, raw_embedding=None if guided else list(raw),
            recorded_at=(float(recorded_at)
                         if isinstance(recorded_at, (int, float)) else None),
            loo_median=(float(loo) if isinstance(loo, (int, float))
                        and np.isfinite(loo) else None))


#: The label a print migrated from a v1 file carries: nobody wrote down
#: which microphone it was recorded on (plan §4.2 rule 4), so it is never
#: inferred.
UNKNOWN_LABEL = "unknown mic"
FILE_VERSION = 2


class OwnerPrints:
    """The owner's voiceprints, one per microphone, persisted across sessions.

    Deliberately not the running blend-of-everything `VoicePrint` uses for
    `yours` — that reference is rebuilt every session from scratch, because
    scratch is fine when the only thing at stake is telling you apart from a
    synthetic voice. These guard who gets to talk to the model at all, so
    they have to survive a restart.
    `~/.vori/owner.json`, version 2: `{"version": 2, "prints": {key: row}}`,
    keyed by `mic_key` (a stable device id, or `unknown`). Why one per mic:
    the same voice scored 0.94 on the mic it was recorded on and 0.60-0.68
    on another.

    **Reading a version 1 file writes nothing.** A file with a top-level
    `embedding` is the single print every install before this had; it loads
    in memory as the `unknown` print and stays byte-identical on disk until
    the first write, so an older build still reads it. That first write
    copies it to `owner.json.v1` (never over an existing one) before
    replacing it — an older build sets a v2 file aside as unreadable, and
    the copy is what makes going back possible.

    Frozen once recorded: nothing on the live path writes it. `install`,
    `delete`, `attribute_unknown` and `reset` are the only writers, and
    every one is staged beside the file, read back, and renamed into place,
    so a failed write costs nothing. Incognito refuses all of them.
    """

    def __init__(self, path: str | None = None, *,
                 set_aside_unreadable: bool = True) -> None:
        self._path = path or CFG.OWNER_PRINT_PATH
        self._lock = threading.RLock()
        self._may_set_aside = set_aside_unreadable
        self._clear()
        self._load()

    def _clear(self) -> None:
        self._entries: dict[str, PrintEntry] = {}
        self._version: int | None = None     # of the file on disk; None = none
        self._unreadable_status = False
        self._left_in_place = False
        self._set_aside: str | None = None

    # -- reading ----------------------------------------------------------

    @property
    def path(self) -> str:
        return self._path

    @property
    def backup_path(self) -> str:
        return f"{self._path}.v1"

    @property
    def status(self) -> str:
        """none | legacy | recorded | unreadable, over every print: recorded
        if any is confident, else the worst of the rest."""
        if self._unreadable_status:
            return PRINT_UNREADABLE
        if any(e.confident for e in self._entries.values()):
            return PRINT_RECORDED
        if self._entries:
            return PRINT_LEGACY
        return PRINT_NONE

    @property
    def confident(self) -> bool:
        """May any print refuse anyone? Only a guided, readable one.
        Every reader — `_check_owner`, the barge check, `_owner_shadow`,
        `_speaker_gate` — asks this before `judge`, so a legacy print (no
        `guided` marker, the kind that locked the owner out)
        or an unreadable file abstains everywhere by construction.
        """
        return any(e.confident for e in self._entries.values())

    def entries(self) -> dict[str, PrintEntry]:
        """Every print, keyed by mic key. A copy: callers read, never write."""
        with self._lock:
            return dict(self._entries)

    def get(self, key: str | None) -> PrintEntry | None:
        return self._entries.get(key) if key is not None else None

    def _primary(self) -> PrintEntry | None:
        """For single-print readers (the status line, the old `print` field):
        the most recently recorded confident print, else any print."""
        confident = [e for e in self._entries.values() if e.confident]
        if confident:
            return max(confident, key=lambda e: e.recorded_at or 0.0)
        return next(iter(self._entries.values()), None)

    @property
    def samples(self) -> int:
        p = self._primary()
        return p.samples if p is not None else 0

    @property
    def recorded_at(self) -> float | None:
        p = self._primary()
        return p.recorded_at if p is not None and p.confident else None

    @property
    def _centroid(self) -> np.ndarray | None:
        p = self._primary()
        return p.centroid if p is not None else None

    @property
    def _loo_median(self) -> float | None:
        p = self._primary()
        return p.loo_median if p is not None else None

    @property
    def set_aside(self) -> str | None:
        """Where an unreadable file was moved to this session, if it was."""
        return self._set_aside

    @property
    def version(self) -> int | None:
        """The format of the file as it was read: 1, 2, or None (no file)."""
        return self._version

    def threshold(self) -> float:
        """The single-print line (status and barge messages): the primary
        print's own `threshold()`."""
        p = self._primary()
        return p.threshold() if p is not None else CFG.OWNER_THRESHOLD

    def verify(self, vec: np.ndarray | None,
               threshold: float | None = None) -> tuple[bool, float]:
        """(is_owner, similarity) against the best confident print, each at
        its own line unless `threshold` is given. False with 0.0 when there
        is nothing to compare. Single-print callers; `judge` is the
        per-mic rule."""
        if vec is None:
            return False, 0.0
        best: tuple[float, float] | None = None
        for e in self._entries.values():
            if not e.confident:
                continue
            score = e.score(vec)
            line = e.threshold() if threshold is None else threshold
            if best is None or score - line > best[0] - best[1]:
                best = (score, line)
        if best is None:
            return False, 0.0
        return best[0] >= best[1], best[0]

    def judge(self, vec: np.ndarray, mic: str | None, *,
              pre_asr: bool = False) -> Verdict:
        """Is this the owner, on this microphone? (plan §4.3)

        `mic` is `mic_key(...)` of the input that heard it, read live by the
        caller. A mic with its own print is judged by that print alone. A
        mic with none is judged by the best of every print at the looser
        fallback line — never a lockout. `None` (can't tell mics apart) is
        the `unknown` print, or the best of all, at the strict line. No
        confident print abstains (accepts). `pre_asr` uses the pre-Whisper
        gate's base line, which is never stricter than the post-Whisper one.
        """
        with self._lock:
            entries = dict(self._entries)
        return _judge(entries, vec, mic, pre_asr, line_override())

    def has_print_for(self, mic: str | None) -> bool:
        """Does this mic have a confident print of its own?"""
        e = self.get(mic)
        return e is not None and e.confident

    def describe(self) -> str:
        status = self.status
        if status == PRINT_RECORDED:
            confident = [e for e in self._entries.values() if e.confident]
            if len(confident) == 1:
                n = confident[0].samples
                return f"owner print: recorded ({n} sample{'s' if n != 1 else ''})"
            return f"owner print: {len(confident)} recorded, one per microphone"
        if status == PRINT_LEGACY:
            return ("owner print: an older voiceprint is on file and is not "
                    "used — record a new one")
        if status == PRINT_UNREADABLE:
            return "owner print: the file could not be read and was set aside"
        return "owner print: none recorded"

    def _load(self) -> None:
        try:
            with open(self._path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            self._unreadable(f"{type(e).__name__}: {e}")
            return
        try:
            if not isinstance(data, dict):
                raise ValueError("not an object")
            version = data.get("version")
            if version is None and "embedding" in data:
                entries = {UNKNOWN_KEY: PrintEntry.from_json(
                    UNKNOWN_KEY, UNKNOWN_LABEL, data)}
                version = 1
            elif version == FILE_VERSION:
                prints = data["prints"]
                if not isinstance(prints, dict):
                    raise ValueError("prints is not an object")
                entries = {}
                for key, row in prints.items():
                    if not isinstance(key, str) or not key:
                        raise ValueError("a print has no key")
                    label = row.get("label") or (
                        UNKNOWN_LABEL if key == UNKNOWN_KEY else key)
                    entries[key] = PrintEntry.from_json(key, str(label), row)
            elif isinstance(version, int) and version > FILE_VERSION:
                # A newer build's file: not ours to read, never ours to move.
                self._clear()
                self._unreadable_status = True
                self._left_in_place = True
                _note(f"voiceprint file is version {version}, newer than this "
                      f"build reads; left in place and not used")
                return
            else:
                raise ValueError(f"unrecognised voiceprint file (version {version!r})")
        except (KeyError, ValueError, TypeError, AttributeError) as e:
            self._unreadable(f"{type(e).__name__}: {e}")
            return
        self._entries = entries
        self._version = version

    def _unreadable(self, why: str) -> None:
        """A file that exists and does not load: set it aside, never re-enrol.
        Renamed to `<file>.bad-<date>` (file is the precedent) so
        the next guided recording does not overwrite the evidence. Not in
        incognito — a rename is a write, and incognito writes nothing
        (state/16); the status says `unreadable` either way.
        """
        self._clear()
        self._unreadable_status = True
        if not self._may_set_aside:
            return
        if CFG.INCOGNITO:
            self._left_in_place = True
            _note(f"voiceprint unreadable ({why}); left in place (incognito)")
            return
        base = f"{self._path}.bad-{datetime.now():%Y-%m-%d}"
        target, i = base, 1
        while os.path.exists(target):
            target, i = f"{base}-{i}", i + 1
        try:
            os.replace(self._path, target)
            self._set_aside = target
            _note(f"voiceprint unreadable ({why}); set aside as {target}")
        except OSError as e:
            self._left_in_place = True
            _note(f"voiceprint unreadable ({why}); could not set it aside: {e}")

    def reload(self) -> None:
        """Re-read the file into the live object (after a save or delete)."""
        with self._lock:
            self._clear()
            self._load()

    # -- writing ------------------------------------------------------------

    def _writable(self) -> None:
        if CFG.INCOGNITO:
            raise OSError("incognito: nothing is saved")
        if self._left_in_place:
            raise OSError("the voiceprint file can't be read and is still in "
                          "place; nothing was changed")

    def _write(self, entries: dict[str, PrintEntry]) -> None:
        """Stage, read back, rename; then adopt what the real path reads as.

        Raises (OSError, ValueError) and leaves file and memory as they were
        on any failure. The first write after a v1 load copies the v1 file
        to `owner.json.v1` first, and never over an existing copy.
        """
        if self._version == 1 and not os.path.exists(self.backup_path):
            _copy_file(self._path, self.backup_path)
        doc = {"version": FILE_VERSION,
               "prints": {k: e.to_json() for k, e in entries.items()}}
        staged = f"{self._path}.new"
        try:
            disk.write_json_atomic(staged, doc, indent=None)
            if not _same_prints(OwnerPrints(staged, set_aside_unreadable=False),
                                entries):
                raise ValueError("the saved voiceprint did not read back")
            os.replace(staged, self._path)
        finally:
            try:
                os.remove(staged)
            except OSError:
                pass
        check = OwnerPrints(self._path, set_aside_unreadable=False)
        if not _same_prints(check, entries):
            raise ValueError("the saved voiceprint did not read back")
        self._entries = check._entries
        self._version = check._version

    def install(self, centroid: np.ndarray, n: int,
                loo_median: float | None, recorded_at: float | None = None,
                *, key: str = UNKNOWN_KEY, label: str | None = None) -> None:
        """Write one microphone's guided print, read it back, then use it.

        Replaces only `key`'s print; every other print is written back
        exactly as it was. Raises (OSError, ValueError) on any failure, and
        then the previous prints, in memory and on disk, are exactly what
        they were. The caller reports success only if this returns.
        """
        vec = np.asarray(centroid, dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm <= 0 or not np.isfinite(norm):
            raise ValueError("voiceprint has no direction")
        vec = (vec / norm).astype(np.float32)
        if not key:
            raise ValueError("a voiceprint needs a key")
        with self._lock:
            self._writable()
            if label is None:
                old = self._entries.get(key)
                label = old.label if old is not None else (
                    UNKNOWN_LABEL if key == UNKNOWN_KEY else key)
            entry = PrintEntry(
                key, label, vec, n=n, guided=True,
                recorded_at=float(recorded_at if recorded_at is not None
                                  else time.time()),
                loo_median=(round(float(loo_median), 4)
                            if loo_median is not None else None))
            entries = dict(self._entries)
            entries[key] = entry
            self._write(entries)

    def delete(self, key: str) -> None:
        """Delete one microphone's print — the explicit delete, nothing else.

        The embedding leaves the disk, not just memory: the last print
        removes the file, and deleting the `unknown` print (the one a v1
        file held) removes `owner.json.v1` too, since that copy is the same
        embedding. Raises KeyError for a key with no print.
        """
        with self._lock:
            if key not in self._entries:
                raise KeyError(key)
            if CFG.INCOGNITO:
                raise OSError("incognito: nothing is saved")
            entries = dict(self._entries)
            del entries[key]
            if not entries:
                self.reset()
                return
            self._writable()
            self._write(entries)
            if key == UNKNOWN_KEY:
                _remove_quietly(self.backup_path)

    def attribute_unknown(self, key: str, label: str) -> None:
        """"Was this recorded on <mic>?" — yes: the `unknown` print becomes
        that mic's (plan §4.2 rule 4). A person's assertion, one write.
        Raises KeyError with no unknown print, ValueError when that mic
        already has one or the key is not a mic."""
        if not key or key == UNKNOWN_KEY:
            raise ValueError("that is not a microphone this computer can name")
        with self._lock:
            old = self._entries.get(UNKNOWN_KEY)
            if old is None:
                raise KeyError(UNKNOWN_KEY)
            if key in self._entries:
                raise ValueError("that microphone already has its own voiceprint")
            self._writable()
            moved = PrintEntry(key, label or key, old.centroid, n=old.samples,
                               guided=old.guided, recorded_at=old.recorded_at,
                               loo_median=old.loo_median, raw_embedding=old._raw)
            entries = {(key if k == UNKNOWN_KEY else k): (moved if k == UNKNOWN_KEY else e)
                       for k, e in self._entries.items()}
            self._write(entries)

    def reset(self) -> None:
        """Delete every print: the file and its v1 copy. `/owner reset` and
        the last single delete; nothing re-enrols afterwards."""
        with self._lock:
            if CFG.INCOGNITO:
                raise OSError("incognito: nothing is saved")
            try:
                os.remove(self._path)
            except FileNotFoundError:
                pass
            _remove_quietly(self.backup_path)
            self._clear()


@dataclass(frozen=True)
class Verdict:
    """What `OwnerPrints.judge` decided, and by which rule.

    `mode` is `own` (the mic's own print), `fallback` (a mic with no print,
    judged against every print at a looser line), `strict_unkeyed` (a
    machine that can't tell mics apart: every print at its own line) or
    `abstain` (no confident print — accepted, as always). `print_key` is
    the print that judged it; `threshold` the line it was held to, which is
    what the near-miss notice is told.
    """

    accepted: bool
    score: float
    threshold: float
    print_key: str | None
    mode: str


MODE_OWN, MODE_FALLBACK, MODE_UNKEYED, MODE_ABSTAIN = (
    "own", "fallback", "strict_unkeyed", "abstain")


def _base_line(entry: PrintEntry, pre_asr: bool,
               manual: float | None = None) -> float:
    """A print's strict line: its own threshold (or the line the person set
    by hand, which replaces it), or for the pre-Whisper gate the looser of
    that and OWNER_GATE_THRESHOLD (the gate's own rule)."""
    own = entry.threshold() if manual is None else manual
    return min(CFG.OWNER_GATE_THRESHOLD, own) if pre_asr else own


def fallback_line(entry: PrintEntry, pre_asr: bool,
                  manual: float | None = None) -> float:
    """The line for a mic with no print of its own: the strict line minus
    OWNER_FALLBACK_MARGIN, never under OWNER_FALLBACK_FLOOR."""
    return max(CFG.OWNER_FALLBACK_FLOOR,
               _base_line(entry, pre_asr, manual) - CFG.OWNER_FALLBACK_MARGIN)


def _judge(entries: dict, vec: np.ndarray, mic: str | None,
           pre_asr: bool, manual: float | None = None) -> Verdict:
    """Pure: plan §4.3's table. Only confident prints are candidates.

    The phone route (`REMOTE_KEY`) is judged by its own print or not at all:
    with none it abstains, and never falls back to the desk prints (nor to a
    lower line) — the caller says so on screen. And desk audio never sees
    the phone's print as a candidate.
    """
    candidates = {k: e for k, e in entries.items() if e.confident}
    if mic == REMOTE_KEY:
        candidates = {k: e for k, e in candidates.items() if k == REMOTE_KEY}
    else:
        candidates.pop(REMOTE_KEY, None)
    if not candidates:
        return Verdict(True, 0.0, 0.0, None, MODE_ABSTAIN)
    if mic is not None and mic in candidates:
        e = candidates[mic]
        score, line = e.score(vec), _base_line(e, pre_asr, manual)
        return Verdict(score >= line, score, line, mic, MODE_OWN)
    if mic is None and UNKNOWN_KEY in candidates:
        e = candidates[UNKNOWN_KEY]
        score, line = e.score(vec), _base_line(e, pre_asr, manual)
        return Verdict(score >= line, score, line, UNKNOWN_KEY, MODE_UNKEYED)
    mode = MODE_UNKEYED if mic is None else MODE_FALLBACK
    best: Verdict | None = None
    for key in sorted(candidates):
        e = candidates[key]
        score = e.score(vec)
        line = (_base_line(e, pre_asr, manual) if mic is None
                else fallback_line(e, pre_asr, manual))
        if best is None or score - line > best.score - best.threshold:
            best = Verdict(score >= line, score, line, key, mode)
    return best


#: Back-compat: every single-print caller (and test) that built an
#: `OwnerPrint(path)` and called `install` / `verify` / `reset` on it gets
#: the store, whose single-print surface behaves as the one print did.
OwnerPrint = OwnerPrints


def _same_prints(check: OwnerPrints, entries: dict[str, PrintEntry]) -> bool:
    if check.status == PRINT_UNREADABLE or set(check._entries) != set(entries):
        return False
    for key, want in entries.items():
        got = check._entries[key]
        if got.confident != want.confident:
            return False
        if want.confident and float(np.dot(got.centroid, want.centroid)) < 0.999:
            return False
    return True


def _copy_file(src: str, dst: str) -> None:
    """Byte-for-byte copy, staged and renamed so a half copy never sits
    at `dst`."""
    staged = f"{dst}.new"
    try:
        with open(src, "rb") as f:
            data = f.read()
        with open(staged, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(staged, dst)
    finally:
        _remove_quietly(staged)


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


class NoticeTracker:
    """When to show the on-screen "vori is ignoring this voice" notice.

    In memory, per session, never persisted, never spoken (spec §3.6 as
    amended). Two triggers, one banner:

    - near_miss: OWNER_NEAR_MISS_COUNT rejections scoring within
      OWNER_NEAR_MISS_BAND under the print's threshold, inside
      OWNER_NEAR_MISS_WINDOW_S; then quiet for OWNER_NEAR_MISS_COOLDOWN_S.
      Fits a print that drifted, a new microphone, a cold.
    - rejections: OWNER_WIDE_COUNT rejections of any score inside
      OWNER_WIDE_WINDOW_S, once per session. The near-miss band cannot see
      a grossly bad print — the owner scoring far under the line — and a
      silent mute is the failure this whole feature was built around.

    Dismiss silences both for the rest of the session. Cleared (window and
    notice) when the owner is accepted, detection is turned off, or a
    re-record finishes. Only rejections reach `record` — enrolment clips
    never get as far as `_check_owner`.

    A third kind, `no_print_for_mic` (per-mic plan §4.4): the mic in use has
    no voiceprint of its own while others exist. Raised by the session as
    soon as that is true — not after a rejection — and it wins over the
    other two while it shows. Its dismiss ("Not now") silences that mic
    only, for the rest of the session. A near miss judged on the fallback
    line is reported in the same kind, because re-recording the other
    mic's print is the wrong remedy there.
    """

    def __init__(self, now=time.monotonic) -> None:
        self._now = now
        self._lock = threading.Lock()
        self._near: list[float] = []
        self._all: list[float] = []
        self._cooldown_until = 0.0
        self._wide_shown = False
        self._dismissed = False
        self._notice: dict | None = None
        self._banner: dict | None = None
        self._declined: set[str] = set()
        self._phone_banner: dict | None = None
        self._phone_shown = False

    @property
    def notice(self) -> dict | None:
        """What shows: the mic banner if raised, then the phone banner, else
        a rejection notice."""
        return self._banner or self._phone_banner or self._notice

    def show_phone_banner(self) -> bool:
        """Phone audio was accepted unchecked (no phone voiceprint): raise
        "voices on the phone aren't being checked yet", once per session —
        a dismissal, or the audio returning to the desk, does not bring it
        back. Returns whether it changed."""
        with self._lock:
            if self._phone_shown:
                return False
            self._phone_shown = True
            self._phone_banner = {"kind": "no_phone_print", "since": time.time()}
            return True

    def clear_phone_banner(self, *, rearm: bool = False) -> bool:
        """The phone has a print now, or the audio is the desk's. `rearm`
        (a phone print was just saved) lets it show again if that print is
        later deleted."""
        with self._lock:
            had = self._phone_banner is not None
            self._phone_banner = None
            if rearm:
                self._phone_shown = False
            return had

    def record(self, score: float, threshold: float, *,
               fallback_mic: dict | None = None) -> dict:
        """Count one rejection. Returns the counters (for the trace log),
        with `raised` true when this rejection put a notice up.
        `fallback_mic` ({key_id, mic_label}) says it was judged on a mic
        with no print of its own."""
        now = self._now()
        raised = None
        with self._lock:
            near = threshold - CFG.OWNER_NEAR_MISS_BAND <= score < threshold
            if near:
                self._near.append(now)
            self._all.append(now)
            self._near = [t for t in self._near
                          if now - t <= CFG.OWNER_NEAR_MISS_WINDOW_S]
            self._all = [t for t in self._all
                         if now - t <= CFG.OWNER_WIDE_WINDOW_S]
            if not self._dismissed and self._notice is None:
                if (near and len(self._near) >= CFG.OWNER_NEAR_MISS_COUNT
                        and now >= self._cooldown_until):
                    raised = "near_miss"
                    self._cooldown_until = now + CFG.OWNER_NEAR_MISS_COOLDOWN_S
                elif (not self._wide_shown
                      and len(self._all) >= CFG.OWNER_WIDE_COUNT):
                    raised = "rejections"
                    self._wide_shown = True
                if raised:
                    self._notice = {
                        "kind": raised, "since": time.time(),
                        "count": len(self._near if raised == "near_miss"
                                     else self._all)}
                    if fallback_mic:
                        self._notice.update(kind="no_print_for_mic",
                                            trigger=raised, **fallback_mic)
            return {"near_miss": near, "near_misses": len(self._near),
                    "rejections": len(self._all), "raised": raised}

    def clear(self) -> bool:
        """Owner accepted, detection off, or a re-record finished. Returns
        whether a visible notice went away."""
        with self._lock:
            had = self._notice is not None
            self._notice = None
            self._near.clear()
            self._all.clear()
            return had

    def dismiss(self) -> bool:
        """"That wasn't me": nothing more this session. With the mic banner
        up, "Not now": that mic only, for this session."""
        with self._lock:
            if self._banner is not None:
                self._declined.add(self._banner["key_id"])
                self._banner = None
                return True
            if self._phone_banner is not None:
                self._phone_banner = None
                return True
            had = self._notice is not None
            self._notice = None
            self._dismissed = True
            return had

    def show_mic_banner(self, key_id: str, mic_label: str) -> bool:
        """The mic in use has no print of its own: raise the banner unless
        that mic was declined this session. Returns whether it changed."""
        with self._lock:
            before = self._banner
            if key_id in self._declined:
                self._banner = None
            elif before is None or before.get("key_id") != key_id:
                self._banner = {"kind": "no_print_for_mic", "key_id": key_id,
                                "mic_label": mic_label, "since": time.time()}
            return self._banner is not before

    def clear_mic_banner(self) -> bool:
        """Saved, switched to a mic with a print, detection off, the last
        print deleted, or audio went to the phone."""
        with self._lock:
            had = self._banner is not None
            self._banner = None
            return had


_shadow_log_lock = threading.Lock()


def log_shadow(voiced_seconds: float, score: float, audio_path: str,
               mic: str | None = None, mic_label: str = "",
               print_mic: str | None = None, mode: str = "") -> None:
    """One OWNER_SHADOW row: what would have happened, never what did.

    Called only once `Session._owner_shadow` has decided there's a score
    worth recording — a guided (frozen) print and a real embedding. Never
    audio, never a transcript, never anything that needs `CFG.INCOGNITO` to
    think twice about beyond the same courtesy `drops.py` extends: incognito
    means nothing durable gets written, full stop.

    `accept_070`/`accept_060` are the verdicts `_check_owner` and
    `_speaker_gate` would reach today at their actual default thresholds —
    named for the numbers rather than the constants so a reader plotting the
    log later doesn't have to go find out what OWNER_THRESHOLD happened to
    be the week it was collected.

    `mic` is the input's `key_id` (a hash, never the raw device id; None
    when the machine cannot tell mics apart) and `mic_label` its name, so
    own-mic and cross-mic scores can be told apart later (per-mic plan T1);
    `print_mic` is the `key_id` of the print that scored it and `mode` the
    rule (`OwnerPrints.judge`), so `owner_shadow_report.py --by-mic` can
    split own-mic from cross-mic.
    """
    if CFG.INCOGNITO:
        return
    row = {
        "ts": round(time.time(), 3),
        "voiced_seconds": round(float(voiced_seconds), 3),
        "score": round(float(score), 4),
        "audio_path": audio_path,
        "accept_070": bool(score >= CFG.OWNER_THRESHOLD),
        "accept_060": bool(score >= CFG.OWNER_GATE_THRESHOLD),
        "mic": mic,
        "mic_label": mic_label,
        "print_mic": print_mic,
        "mode": mode,
    }
    try:
        path = os.path.expanduser(CFG.OWNER_SHADOW_LOG_PATH)
        directory = os.path.dirname(path)
        with _shadow_log_lock:
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass                    # a log that can't be written is not a fault


def log_windows(audio_path: str, windows: list[dict], scores: list[float],
                line: float, floor: float, verdict: str,
                mic: str | None = None, mic_label: str = "") -> None:
    """One per-window row (`kind: "windows"`) beside the utterance's own
    shadow row, for tuning OWNER_WINDOW_MARGIN. No audio, no words."""
    if CFG.INCOGNITO:
        return
    row = {
        "ts": round(time.time(), 3), "kind": "windows",
        "audio_path": audio_path, "line": round(float(line), 3),
        "floor": round(float(floor), 3), "verdict": verdict,
        "windows": [{"start": w["start"], "voiced": w["voiced"],
                     "score": round(float(s), 4)}
                    for w, s in zip(windows, scores)],
        "mic": mic, "mic_label": mic_label,
    }
    try:
        path = os.path.expanduser(CFG.OWNER_SHADOW_LOG_PATH)
        directory = os.path.dirname(path)
        with _shadow_log_lock:
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass


def recent_scores(path: str, limit: int = 8, *, tail_bytes: int = 262144
                  ) -> list[dict]:
    """The last `limit` owner verdicts that carried a score, oldest first,
    from the trace log (`drops.trace`): `owner_accept` rows (accepted) and
    `owner_rejection` rows (refused). Each is `{ts, score, line, accepted,
    audio}`. Reads only the tail of the file; never raises — no log is an
    empty list. This is the evidence the strictness slider is set from."""
    rows: list[dict] = []
    try:
        path = os.path.expanduser(path)
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - tail_bytes))
            data = fh.read().decode("utf-8", errors="replace")
        lines = data.splitlines()
        if size > tail_bytes:
            lines = lines[1:]           # the first line is cut mid-row
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            kind = r.get("kind")
            if kind not in ("owner_accept", "owner_rejection"):
                continue
            score = r.get("score")
            if not isinstance(score, (int, float)):
                continue
            thr = r.get("threshold")
            rows.append({"ts": r.get("ts"), "score": round(float(score), 2),
                         "line": round(float(thr), 2) if isinstance(thr, (int, float)) else None,
                         "accepted": kind == "owner_accept",
                         "audio": "remote" if r.get("mic") == key_id(REMOTE_KEY) else "local"})
    except OSError:
        return []
    return rows[-limit:]
