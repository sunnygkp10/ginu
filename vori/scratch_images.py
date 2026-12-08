"""The scratchpad's image store: the only place an `image` component's
pixels ever come from.

`taskctl show-component` takes LOCAL FILE PATHS for the `image` type. Those
paths are read exactly once, here, at push time: each file is checked by its
bytes (not its name), COPIED into a vori-owned directory under `~/.vori`,
and the component that reaches the browser carries only the content-hash id.
The web server and the remote data channel serve ids out of this directory
and nothing else — they never see a path, so no request can turn the
scratchpad into a reader for arbitrary files on disk (a phone over the
relay least of all).

What is accepted: png, jpeg, webp, gif, recognised by magic bytes. SVG is
refused on purpose. It is an XML document that can carry `<script>` and
event handlers; the store is served from the same origin as the app, so
anyone who opened an SVG's URL directly (not through `<img>`) would run
that script with the app's own privileges. Rasterising it first would need
a renderer vori does not ship, and "show me this diagram" already has the
`diagram` type.

The phone gets a downscaled JPEG, made lazily on first request and cached
beside the original, so a 5 MB screenshot never crosses the relay at full
size. The desktop is served the original. The resizer is macOS `sips`; with
none available the phone is sent the original only when it is already small
and is otherwise refused (`unavailable`) — never a full-size file over the
relay as a fallback.

The store is capped by count, bytes and age and pruned on every push.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
from pathlib import Path

from .storage import paths

# One image per push may be this large on disk; one push may carry this many.
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_IMAGES_PER_PUSH = 12
MAX_CAPTION_CHARS = 200
# Images in a grid push that share a `group` key are one group (a before and
# after of the same screen); a group may hold 2..MAX_GROUP_SIZE images.
MAX_GROUP_SIZE = 4

# The store's bounds. Eviction is oldest-first by last use (a re-push of the
# same bytes counts as use), and never touches what this very push just wrote.
MAX_STORE_FILES = 120
MAX_STORE_BYTES = 256 * 1024 * 1024
MAX_STORE_AGE_S = 14 * 24 * 3600

# What the phone is sent: long edge and JPEG quality for the `fit` variant,
# and the size under which an original may go to the phone untouched.
FIT_LONG_EDGE = 1280
FIT_QUALITY = 72
FIT_PASSTHROUGH_BYTES = 200 * 1024

LAYOUTS = ("single", "grid", "compare")

ID_RE = re.compile(r"^[0-9a-f]{32}$")
_EXT_BY_MIME = {"image/png": "png", "image/jpeg": "jpg",
                "image/webp": "webp", "image/gif": "gif"}
_MIME_BY_EXT = {v: k for k, v in _EXT_BY_MIME.items()}
_FIT_EXT = "fit.jpg"


class ImageRefusal(Exception):
    """A push (or a serve) that is refused; the message is the sentence the
    sender reads, so it names what was wrong and what would be right."""


def store_dir() -> Path:
    return paths.home() / "scratch-images"


# -- recognising an image by its bytes ---------------------------------------

def sniff(data: bytes) -> tuple[str, int, int] | None:
    """(mime, width, height) for a png/jpeg/webp/gif, else None. Reads the
    header only; the extension of the source file is never consulted."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            w, h = struct.unpack(">II", data[16:24])
            return "image/png", w, h
        if data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            return "image/gif", w, h
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = data[12:16]
            if kind == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                return "image/webp", w & 0x3FFF, h & 0x3FFF
            if kind == b"VP8L":
                bits = struct.unpack("<I", data[21:25])[0]
                return ("image/webp", (bits & 0x3FFF) + 1,
                        ((bits >> 14) & 0x3FFF) + 1)
            if kind == b"VP8X":
                w = int.from_bytes(data[24:27], "little") + 1
                h = int.from_bytes(data[27:30], "little") + 1
                return "image/webp", w, h
            return None
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return "image/jpeg", w, h
                i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    except (struct.error, IndexError):
        return None
    return None


def _looks_like_svg(head: bytes) -> bool:
    t = head[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return t.startswith(b"<svg") or (t.startswith(b"<?xml") and b"<svg" in head[:2048].lower())


# -- the store ---------------------------------------------------------------

def _original(image_id: str) -> Path | None:
    """The stored original for an id, or None. The id is validated against a
    fixed shape and joined to a fixed directory with a fixed extension set —
    no part of a request ever becomes a path."""
    if not ID_RE.match(image_id or ""):
        return None
    for ext in _EXT_BY_MIME.values():
        p = store_dir() / f"{image_id}.{ext}"
        if p.is_file():
            return p
    return None


def store_file(path: str) -> dict:
    """Copy one local image into the store; returns `{id, w, h, mime, bytes}`.
    Raises `ImageRefusal` for a missing file, a non-image, SVG, or one over
    the size cap."""
    if not isinstance(path, str) or not path.strip():
        raise ImageRefusal("each image needs a `path` to a local file")
    src = Path(path).expanduser()
    try:
        real = src.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ImageRefusal(f"no such file: {path}") from None
    if not real.is_file():
        raise ImageRefusal(f"not a regular file: {path}")
    try:
        size = real.stat().st_size
        if size > MAX_IMAGE_BYTES:
            raise ImageRefusal(
                f"{path} is {size // (1024 * 1024)} MB — over the "
                f"{MAX_IMAGE_BYTES // (1024 * 1024)} MB limit for one image")
        with open(real, "rb") as f:
            data = f.read(MAX_IMAGE_BYTES + 1)
    except OSError as e:
        raise ImageRefusal(f"can't read {path}: {e.strerror or e}") from None
    if _looks_like_svg(data):
        raise ImageRefusal(
            f"{path} is an SVG — refused, because SVG can carry script. "
            "Export it as png, jpeg, webp or gif")
    found = sniff(data)
    if found is None:
        raise ImageRefusal(
            f"{path} is not an image Ginu can show — png, jpeg, webp or gif only")
    mime, w, h = found
    if not (0 < w <= 65535 and 0 < h <= 65535):
        raise ImageRefusal(f"{path} has no usable dimensions")
    image_id = hashlib.sha256(data).hexdigest()[:32]
    d = store_dir()
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{image_id}.{_EXT_BY_MIME[mime]}"
    if dest.exists():
        os.utime(dest)                      # a re-push is a use
    else:
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".in-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    return {"id": image_id, "w": w, "h": h, "mime": mime, "bytes": len(data)}


def prune(keep: frozenset[str] = frozenset()) -> int:
    """Evict by age, then oldest-first until under the count and byte caps.
    `keep` ids (the push in flight) are never evicted. Returns files removed."""
    d = store_dir()
    if not d.is_dir():
        return 0
    groups: dict[str, list[Path]] = {}
    for p in d.iterdir():
        if p.name.startswith(".in-"):
            try:
                if time.time() - p.stat().st_mtime > 3600:
                    p.unlink()          # an abandoned partial copy
            except OSError:
                pass
            continue
        stem = p.name.split(".", 1)[0]
        if ID_RE.match(stem):
            groups.setdefault(stem, []).append(p)
    info = []
    for gid, files in groups.items():
        try:
            info.append((max(f.stat().st_mtime for f in files),
                         sum(f.stat().st_size for f in files), gid, files))
        except OSError:
            continue
    info.sort()
    now = time.time()
    total = sum(i[1] for i in info)
    count = len(info)
    removed = 0
    for mtime, size, gid, files in info:
        if gid in keep:
            continue
        if (now - mtime > MAX_STORE_AGE_S or count > MAX_STORE_FILES
                or total > MAX_STORE_BYTES):
            for f in files:
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
            total -= size
            count -= 1
    return removed


# -- the component -----------------------------------------------------------

def _clean(v: object) -> str:
    return " ".join(str(v or "").split())[:MAX_CAPTION_CHARS]


def resolve(obj: dict) -> dict:
    """The pushed `image` object (local paths) → the component the browser
    gets (ids only). Raises `ImageRefusal`. The result carries a `text`
    field — the plain form, paths and captions — which is what the
    conversation's collapsed stub shows as its raw source."""
    raw = obj.get("images")
    if raw is None and obj.get("path"):
        raw = [{"path": obj.get("path"), "caption": obj.get("caption")}]
    if not isinstance(raw, list) or not raw:
        raise ImageRefusal("an image component needs `images`: a list of "
                           "{path, caption} objects")
    if len(raw) > MAX_IMAGES_PER_PUSH:
        raise ImageRefusal(f"at most {MAX_IMAGES_PER_PUSH} images in one "
                           f"component, got {len(raw)}")
    layout = obj.get("layout") or ("single" if len(raw) == 1 else "grid")
    if layout not in LAYOUTS:
        raise ImageRefusal(f"unknown image layout {str(layout)[:30]!r} — "
                           f"one of {', '.join(LAYOUTS)}")
    if layout == "single" and len(raw) != 1:
        raise ImageRefusal("the single layout shows exactly one image — "
                           "use grid for several")
    if layout == "compare" and len(raw) != 2:
        raise ImageRefusal("the compare layout needs exactly two images, "
                           "before then after")
    members: dict[str, int] = {}
    if layout == "grid":
        for item in raw:
            key = _clean(item.get("group")) if isinstance(item, dict) else ""
            if key:
                members[key] = members.get(key, 0) + 1
        for key, n in members.items():
            if n > MAX_GROUP_SIZE:
                raise ImageRefusal(
                    f"group {key!r} has {n} images — a group holds at most "
                    f"{MAX_GROUP_SIZE}")
    out, lines, ids = [], [], set()
    defaults = ("before", "after")
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ImageRefusal("each image must be an object with a `path`")
        meta = store_file(item.get("path"))
        ids.add(meta["id"])
        entry = {"id": meta["id"], "w": meta["w"], "h": meta["h"]}
        if layout == "compare":
            entry["label"] = _clean(item.get("label") or item.get("caption")) \
                or defaults[i]
            lines.append(f"{entry['label']}: {item['path']}")
        else:
            cap = _clean(item.get("caption"))
            if cap:
                entry["caption"] = cap
            key = _clean(item.get("group"))
            if layout == "grid" and members.get(key, 0) >= 2:
                entry["group"] = key    # a lone member is just an image
            line = f"{item['path']} — {cap}" if cap else str(item["path"])
            lines.append(f"{line} [group {entry['group']}]"
                         if "group" in entry else line)
        out.append(entry)
    prune(frozenset(ids))
    res = {"type": "image", "layout": layout, "images": out,
           "text": "\n".join(lines)}
    title = _clean(obj.get("title"))
    if title:
        res["title"] = title
    return res


def refusal(obj: dict) -> str | None:
    """Why an already-resolved `image` component may not be placed, or None.
    The check at the screen door: ask-slot and surface pushes reach it
    without passing the verb socket, and a hand-built object naming ids
    that were never stored (or paths) must not render."""
    if obj.get("type") != "image":
        return None
    imgs = obj.get("images")
    if not isinstance(imgs, list) or not imgs or len(imgs) > MAX_IMAGES_PER_PUSH:
        return "an image component carries 1–12 stored images"
    for im in imgs:
        if not isinstance(im, dict) or _original(str(im.get("id", ""))) is None:
            return "an image component may only name images in Ginu's own store"
    return None


# -- serving -----------------------------------------------------------------

def _make_fit(src: Path, dest: Path) -> bool:
    sips = shutil.which("sips")
    if not sips:
        return False
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".in-", suffix=".jpg")
    os.close(fd)
    try:
        r = subprocess.run(
            [sips, "-Z", str(FIT_LONG_EDGE), "-s", "format", "jpeg",
             "-s", "formatOptions", str(FIT_QUALITY), str(src), "--out", tmp],
            capture_output=True, timeout=20)
        if r.returncode != 0 or os.path.getsize(tmp) == 0:
            return False
        os.replace(tmp, dest)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read(image_id: str, variant: str = "full") -> tuple[str, bytes]:
    """(mime, bytes) for one stored image. `full` is the original; `fit` is
    the phone-size JPEG. Raises `ImageRefusal` with a code-ish message:
    unknown/invalid ids are 'no such image' and never say why."""
    src = _original(image_id)
    if src is None:
        raise ImageRefusal("no such image")
    mime = _MIME_BY_EXT[src.suffix.lstrip(".")]
    if variant == "fit":
        fit = src.with_name(f"{image_id}.{_FIT_EXT}")
        if not fit.is_file() and not _make_fit(src, fit):
            if src.stat().st_size <= FIT_PASSTHROUGH_BYTES:
                return mime, src.read_bytes()
            raise ImageRefusal("no phone-size copy available for this image")
        if fit.is_file():
            return "image/jpeg", fit.read_bytes()
    elif variant != "full":
        raise ImageRefusal("no such image")
    return mime, src.read_bytes()


def register(reg) -> None:
    """The transport-blind door: `scratch.image` over the same query channel
    every client already has, so the phone — which cannot reach the loopback
    HTTP route — gets its pixels over the data channel. The phone asks for
    `fit`; nothing else on this path reads anything but the store."""
    import base64

    from pydantic import BaseModel

    from .state.registry import HandlerError

    class ImageParams(BaseModel):
        id: str
        variant: str = "fit"

    @reg.query("scratch.image", params=ImageParams)
    def scratch_image(p: ImageParams):
        try:
            mime, data = read(p.id, p.variant)
        except ImageRefusal as e:
            code = "not_found" if str(e) == "no such image" else "unavailable"
            raise HandlerError(code, str(e))
        return {"mime": mime, "bytes": len(data),
                "data": base64.b64encode(data).decode("ascii")}
