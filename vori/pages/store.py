"""The page store: `~/.vori/pages/<id>/` (htmlpad design §10.1, task 1.1).

    ~/.vori/pages/
      p-7f3a01bc/
        manifest.json    # written here from the validator's output, never by a builder
        v1.html          # the fragment exactly as saved

Ids are `p-` plus 8 random hex characters — random rather than a content
hash because later versions (`page extend`, layer 3) share the id. Every id
and version is pattern-checked BEFORE it is joined to a path, so no request
— from a verb, the HTTP route or the phone's data channel — can turn the
store into a reader for anything outside it. A malformed id is simply "no
such page"; it never says why.

Writes are atomic (temp file + `os.replace`) so a reader never sees half a
manifest, and manifest read-modify-write is serialised in-process.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path

from ..config import CFG
from ..storage import paths

ID_RE = re.compile(r"^p-[0-9a-f]{8}$")
MAX_VERSION = 999

#: The manifest keys the validator supplies. Everything else in a stored
#: manifest is the store's own bookkeeping, so a caller cannot forge it.
VALIDATOR_KEYS = ("kind", "title", "anchors", "steps", "plain")

_lock = threading.RLock()


class PageMissing(LookupError):
    """No such page (or version). Deliberately one message for every reason
    — unknown, malformed, deleted — so a probe learns nothing."""

    def __init__(self) -> None:
        super().__init__("no such page")


def root() -> Path:
    return paths.pages()


def valid_id(page_id: object) -> bool:
    return isinstance(page_id, str) and bool(ID_RE.match(page_id))


def valid_version(version: object) -> bool:
    return (isinstance(version, int) and not isinstance(version, bool)
            and 1 <= version <= MAX_VERSION)


def _dir(page_id: object) -> Path:
    if not valid_id(page_id):
        raise PageMissing()
    return root() / str(page_id)


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".in-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_manifest(page_id: str, man: dict) -> None:
    _write_atomic(_dir(page_id) / "manifest.json",
                  json.dumps(man, ensure_ascii=False, indent=1).encode("utf-8"))


def _new_id() -> str:
    for _ in range(64):
        candidate = f"p-{secrets.token_hex(4)}"
        if not (root() / candidate).exists():
            return candidate
    raise RuntimeError("could not mint a free page id")


def save(fragment: str, manifest: dict, *, task: str | None = None,
         now: float | None = None) -> str:
    """Store a validated fragment as a new page, version 1; returns its id.
    `manifest` is the validator's output — only `VALIDATOR_KEYS` are taken
    from it."""
    if not isinstance(fragment, str):
        raise TypeError("fragment must be a string")
    stamp = time.time() if now is None else float(now)
    body = fragment.encode("utf-8")
    with _lock:
        page_id = _new_id()
        d = root() / page_id
        d.mkdir(parents=True, exist_ok=False)
        man = {"id": page_id, "version": 1}
        for key in VALIDATOR_KEYS:
            if key in manifest:
                man[key] = manifest[key]
        man.update({"created": stamp, "updated": stamp,
                    "task": task or None, "narrated": False,
                    "bytes": len(body), "shown": []})
        _write_atomic(d / "v1.html", body)
        _write_manifest(page_id, man)
    return page_id


def manifest(page_id: str) -> dict:
    """The stored manifest. Raises `PageMissing`."""
    path = _dir(page_id) / "manifest.json"
    try:
        man = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise PageMissing() from None
    if not isinstance(man, dict) or man.get("id") != page_id:
        raise PageMissing()
    return man


def load(page_id: str, version: int | None = None) -> str:
    """The fragment for one version (the latest when `version` is None).
    Raises `PageMissing` for a bad id, a bad version, or nothing stored."""
    if version is None:
        version = manifest(page_id).get("version")
    if not valid_version(version):
        raise PageMissing()
    try:
        return (_dir(page_id) / f"v{version}.html").read_text(encoding="utf-8")
    except OSError:
        raise PageMissing() from None


def list_pages() -> list[dict]:
    """Every stored page's manifest, newest first. A directory with an
    unreadable manifest is skipped, not fatal."""
    d = root()
    if not d.is_dir():
        return []
    out = []
    for child in d.iterdir():
        if not valid_id(child.name):
            continue
        try:
            out.append(manifest(child.name))
        except PageMissing:
            continue
    out.sort(key=lambda m: m.get("created") or 0, reverse=True)
    return out


# ── recordings (design §14.4, task 3B.5) ─────────────────────────────────

class RecordingRefused(RuntimeError):
    """A recording was not written (incognito, bad input, a failed read-back)."""


class RecordingCorrupt(RuntimeError):
    """A stored recording does not match its timeline; the message names the file."""


def _timeline_samples(timeline: dict) -> int:
    sents = timeline.get("sentences") or []
    return int(sents[-1]["s1"]) if sents else 0


def save_recording(page_id: str, version: int, pcm, rate: int,
                   timeline: dict, narration: str) -> dict:
    """Write one version's audio (`audio.vN.flac`, 16-bit mono), timeline
    (`timeline.vN.json`) and narration (`narration.vN.md`), then record
    `recorded {duration, chapters, voice, speed, bytes}` in the manifest;
    returns that block. The FLAC is read back and its sample count checked
    against the timeline before anything is moved into place, so a bad
    render leaves no files. Manifest last: it never names a file that is
    not there. Refused under `CFG.INCOGNITO`, as the phrase cache refuses
    to write. Raises `PageMissing` for a bad id or a version with no page,
    `RecordingRefused` otherwise."""
    import numpy as np
    import soundfile as sf

    if CFG.INCOGNITO:
        raise RecordingRefused("incognito: nothing is written to disk")
    if not valid_version(version):
        raise PageMissing()
    d = _dir(page_id)
    if not (d / f"v{version}.html").is_file():
        raise PageMissing()
    samples = np.clip(np.asarray(pcm, dtype=np.float32).reshape(-1), -1.0, 1.0)
    if samples.size != _timeline_samples(timeline):
        raise RecordingRefused(
            f"audio has {samples.size} samples, the timeline accounts for "
            f"{_timeline_samples(timeline)}")
    if int(timeline.get("rate", rate)) != int(rate):
        raise RecordingRefused("timeline rate differs from the audio rate")
    audio_path = d / f"audio.v{version}.flac"
    with _lock:
        d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".in-", suffix=".flac.part")
        os.close(fd)
        try:
            sf.write(tmp, samples, int(rate), format="FLAC", subtype="PCM_16")
            back, back_rate = sf.read(tmp, dtype="float32")
            if back.shape[0] != samples.size or back_rate != int(rate):
                raise RecordingRefused(
                    f"read-back gave {back.shape[0]} samples at {back_rate} Hz, "
                    f"expected {samples.size} at {int(rate)}")
            size = os.path.getsize(tmp)
            os.replace(tmp, audio_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        _write_atomic(d / f"timeline.v{version}.json",
                      json.dumps(timeline, ensure_ascii=False).encode("utf-8"))
        _write_atomic(d / f"narration.v{version}.md", str(narration).encode("utf-8"))
        man = manifest(page_id)
        rec = {"duration": float(timeline.get("duration", samples.size / rate)),
               "chapters": len(timeline.get("chapters") or []),
               "voice": timeline.get("voice"), "speed": timeline.get("speed"),
               "bytes": size}
        man["recorded"] = rec
        man["narrated"] = True
        # A scene cut was timed against the audio just replaced: it is
        # re-resolved against the new timeline, or dropped if it no longer fits.
        man.pop("scenes", None)
        stale = d / f"scenes.v{version}.json"
        if stale.exists():
            stale.unlink()
        _write_manifest(page_id, man)
        cut_path = d / f"cut.v{version}.json"
        if cut_path.is_file():
            try:
                save_scenes(page_id, version, json.loads(cut_path.read_text(encoding="utf-8")))
            except Exception:   # noqa: BLE001 — the recording stands without its cut
                pass
    return rec


def load_recording(page_id: str, version: int):
    """`(pcm float32, timeline)` for one version. Raises `PageMissing` for a
    bad id or version or a recording never written, `RecordingCorrupt`
    (naming the file) when the audio is unreadable or its length differs
    from the timeline's."""
    import soundfile as sf

    if not valid_version(version):
        raise PageMissing()
    d = _dir(page_id)
    audio_path, tl_path = d / f"audio.v{version}.flac", d / f"timeline.v{version}.json"
    if not audio_path.is_file() or not tl_path.is_file():
        raise PageMissing()
    try:
        timeline = json.loads(tl_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RecordingCorrupt(f"{tl_path.name} is unreadable") from None
    if not isinstance(timeline, dict):
        raise RecordingCorrupt(f"{tl_path.name} is not a timeline")
    try:
        pcm, rate = sf.read(str(audio_path), dtype="float32")
    except Exception:
        raise RecordingCorrupt(f"{audio_path.name} is unreadable or truncated") from None
    if pcm.ndim != 1 or pcm.shape[0] != _timeline_samples(timeline) \
            or int(rate) != int(timeline.get("rate", rate)):
        raise RecordingCorrupt(
            f"{audio_path.name} has {pcm.shape[0]} samples at {rate} Hz, "
            f"{tl_path.name} expects {_timeline_samples(timeline)} at "
            f"{timeline.get('rate')}")
    return pcm, timeline


def _timeline(page_id: str, version: int) -> dict:
    path = _dir(page_id) / f"timeline.v{version}.json"
    if not path.is_file():
        raise PageMissing()
    try:
        tl = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RecordingCorrupt(f"{path.name} is unreadable") from None
    if not isinstance(tl, dict) or not tl.get("rate"):
        raise RecordingCorrupt(f"{path.name} is not a timeline")
    return tl


def save_scenes(page_id: str, version: int | None, cut: dict) -> dict:
    """Install a scene cut (vori/pages/scenes.py) for one recorded version
    (the latest when `version` is None): resolved against that version's
    timeline, so a cut whose cues do not fit the recording is refused
    (`SceneCutError`) and nothing is written. Keeps the authored cut
    (`cut.vN.json`, for re-resolving) and the playable document
    (`scenes.vN.json`), then notes `scenes` in the manifest. Returns the
    playable document."""
    from . import scenes as scenes_mod

    if version is None:
        version = manifest(page_id).get("version")
    if not valid_version(version):
        raise PageMissing()
    d = _dir(page_id)
    doc = scenes_mod.resolve(cut, _timeline(page_id, version))
    with _lock:
        _write_atomic(d / f"cut.v{version}.json",
                      json.dumps(cut, ensure_ascii=False, indent=1).encode("utf-8"))
        _write_atomic(d / f"scenes.v{version}.json",
                      json.dumps(doc, ensure_ascii=False).encode("utf-8"))
        man = manifest(page_id)
        man["scenes"] = {"version": version, "count": len(doc["scenes"])}
        _write_manifest(page_id, man)
    return doc


def scenes_file(page_id: str, version: int) -> Path:
    """The playable scene document for one version. Raises `PageMissing`."""
    if not valid_version(version):
        raise PageMissing()
    path = _dir(page_id) / f"scenes.v{version}.json"
    if not path.is_file():
        raise PageMissing()
    return path


def audio_file(page_id: str, version: int) -> Path:
    """The recording's FLAC for one version. Raises `PageMissing`."""
    if not valid_version(version):
        raise PageMissing()
    path = _dir(page_id) / f"audio.v{version}.flac"
    if not path.is_file():
        raise PageMissing()
    return path


def note_shown(page_id: str, conv: str | None, seq: int | None,
               *, now: float | None = None) -> dict:
    """Record that a page was shown on a turn (design §10.3); returns the
    updated manifest. Read-modify-write under the store lock."""
    with _lock:
        man = manifest(page_id)
        shown = man.get("shown") if isinstance(man.get("shown"), list) else []
        shown.append({"conv": conv, "seq": seq,
                      "at": time.time() if now is None else float(now)})
        man["shown"] = shown
        _write_manifest(page_id, man)
        return man


def note_played(page_id: str, *, now: float | None = None) -> dict:
    """A play started (design 14.4): `last_played`, which retention counts
    from. Written when playback starts, not when the page is merely shown.
    Raises `PageMissing`."""
    with _lock:
        man = manifest(page_id)
        man["last_played"] = time.time() if now is None else float(now)
        _write_manifest(page_id, man)
        return man


def note_stopped(page_id: str, resume_at: float) -> dict:
    """Playback stopped (14.3): the position `page show` reports and the
    client shows it paused at, on any device. 0 for a recording that ran to
    its end. Raises `PageMissing`."""
    with _lock:
        man = manifest(page_id)
        man["resume_at"] = round(max(float(resume_at), 0.0), 3)
        _write_manifest(page_id, man)
        return man


def delete(page_id: str) -> bool:
    """Remove one page and every version. False when it was not there."""
    with _lock:
        try:
            d = _dir(page_id)
        except PageMissing:
            return False
        if not d.is_dir():
            return False
        for child in d.iterdir():
            try:
                child.unlink()
            except OSError:
                pass
        try:
            d.rmdir()
        except OSError:
            return False
        return True


# ── cleanup (design §10.5, task 1.10) ────────────────────────────────────

MAX_AGE_S = 30 * 24 * 3600       # matches conversation_query.HISTORY_DAYS
MAX_PAGES = 300
MAX_BYTES = 64 * 1024 * 1024


def _dir_bytes(d: Path) -> int:
    total = 0
    for child in d.iterdir():
        try:
            total += child.stat().st_size
        except OSError:
            pass
    return total


def prune(keep: frozenset[str] | set[str] = frozenset(), *,
          now: float | None = None) -> list[str]:
    """Delete pages older than 30 days from `created` (an extend does not
    reset it), then oldest first until under 300 pages and 64 MB. A page
    in `keep` — the one on screen, the one just saved — is never deleted,
    whatever its age. Returns the ids removed."""
    stamp = time.time() if now is None else float(now)
    d = root()
    if not d.is_dir():
        return []
    rows: list[tuple[float, int, str]] = []
    with _lock:
        for child in d.iterdir():
            if not valid_id(child.name) or not child.is_dir():
                continue
            try:
                created = float(manifest(child.name).get("created") or 0)
            except (PageMissing, TypeError, ValueError):
                created = 0.0               # unreadable: oldest of all
            rows.append((created, _dir_bytes(child), child.name))
        rows.sort()
        count = len(rows)
        total = sum(r[1] for r in rows)
        removed: list[str] = []
        for created, size, page_id in rows:
            if page_id in keep:
                continue
            if (stamp - created > MAX_AGE_S or count > MAX_PAGES
                    or total > MAX_BYTES):
                if delete(page_id):
                    removed.append(page_id)
                    count -= 1
                    total -= size
        return removed
