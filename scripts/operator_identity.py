"""Find the operator's identity in text that ships.

The list of patterns lives in build/operator-identity.txt; files allowed to
name the operator in build/operator-identity-allow.txt. Two entry points:

  scan_source(repo)   -- before the build. Every string constant in vori/**/*.py
                         (docstrings and comments are stripped by the build, so
                         they are not read), and every data file the wheel ships.
                         The build veils some prompt constants, so reading the
                         plain source is the only place they are visible as text.
  scan_artefact(app)  -- after the build. Text files, the `.pyc` files of vori
                         (raw, and with every veiled blob decoded -- the text the
                         model actually receives), the veiled constants re-read
                         from the repo, and the app's own executables.

Both return a list of `(path, line, message)`; empty means clean.
"""
from __future__ import annotations

import ast
import fnmatch
import re
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

REPO_ROOT = Path(__file__).resolve().parent.parent
PATTERNS_FILE = REPO_ROOT / "build" / "operator-identity.txt"
ALLOW_FILE = REPO_ROOT / "build" / "operator-identity-allow.txt"

#: Data files the wheel carries that a model or a person can read.
TEXT_SUFFIXES = frozenset({
    ".md", ".json", ".js", ".mjs", ".css", ".html", ".plist", ".txt", ".toml",
    ".yaml", ".yml", ".svg", ".map", ".csv", ".xml", ".strings"})

#: Source layer skips what runtime_tree prunes from the installed tree.
SOURCE_SKIP_PARTS = frozenset({"web", "test", "tests", "docs", "__pycache__", "bin"})

Hit = tuple[str, int | None, str]


def load_patterns(path: Path | None = None) -> list[re.Pattern[str]]:
    out = []
    for raw in (path or PATTERNS_FILE).read_text().splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            out.append(re.compile(line, re.I))
    if not out:
        raise RuntimeError(f"{path or PATTERNS_FILE}: no patterns -- an empty list passes everything")
    return out


def load_allow(path: Path | None = None) -> list[str]:
    p = path or ALLOW_FILE
    if not p.is_file():
        return []
    return [l.strip() for l in p.read_text().splitlines()
            if l.strip() and not l.strip().startswith("#")]


def _allowed(rel: str, allow: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(rel, "*/" + g) for g in allow)


def _scan_text(text: str, pats, rel: str, out: list[Hit], *, base_line: int = 0, what: str = "") -> None:
    for i, line in enumerate(text.splitlines(), start=1):
        for p in pats:
            m = p.search(line)
            if m:
                out.append((rel, base_line + i, f"operator identity {m.group(0)!r}{what}"))
                break


def _scan_py_constants(path: Path, rel: str, pats, out: list[Hit]) -> None:
    try:
        tree = ast.parse(path.read_text())
    except (SyntaxError, UnicodeDecodeError) as exc:
        out.append((rel, None, f"cannot parse for the identity scan: {exc}"))
        return
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr)
            and isinstance(n.body[0].value, ast.Constant)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            _scan_text(n.value, pats, rel, out, base_line=n.lineno - 1)


def scan_source(repo: Path = REPO_ROOT, *, patterns=None, allow=None) -> list[Hit]:
    pats = patterns or load_patterns()
    allow = load_allow() if allow is None else allow
    out: list[Hit] = []
    root = repo / "vori"
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        parts = set(path.relative_to(root).parts[:-1])
        name = path.name
        if parts & SOURCE_SKIP_PARTS or name.startswith("test_") or name.endswith("_test.py") \
                or name == "conftest.py":
            continue
        rel = path.relative_to(repo).as_posix()
        if _allowed(rel, allow):
            continue
        if path.suffix == ".py":
            _scan_py_constants(path, rel, pats, out)
        elif path.suffix in TEXT_SUFFIXES:
            _scan_text(path.read_text(errors="replace"), pats, rel, out)
    return out


# -- artefact layer -------------------------------------------------------------

_KEY = b"vori\x9e\x31\xc7\x52"


def _unveil(blob: bytes) -> str | None:
    """Decode one veiled constant, or None if this is not one. Mirrors
    vori/_veil.py; kept independent of it so the gate reads the shipped
    encoding even if the module changes."""
    if len(blob) < 8:
        return None
    b0, b1 = blob[0] ^ _KEY[0], blob[1] ^ _KEY[1]
    if (b0 & 0x0F) != 8 or ((b0 << 8) | b1) % 31:       # not a zlib header
        return None
    try:
        raw = bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(blob))
        return zlib.decompress(raw).decode("utf-8")
    except (zlib.error, UnicodeDecodeError):
        return None


def veiled_texts(data: bytes) -> list[str]:
    """Every veiled constant in a `.pyc`'s bytes. marshal stores a bytes
    object as type byte `s` (0x73, or 0xF3 with the ref flag), a little-
    endian int32 length, then the data -- found by shape, not by loading
    the code object, so it does not depend on the reading interpreter
    matching the one that compiled it."""
    found = []
    n = len(data)
    for i in range(n - 5):
        if data[i] not in (0x73, 0xF3):
            continue
        ln = int.from_bytes(data[i + 1:i + 5], "little")
        if 8 <= ln <= n - i - 5:
            text = _unveil(data[i + 5:i + 5 + ln])
            if text is not None:
                found.append(text)
    return found


def _scan_bytes(data: bytes, pats, rel: str, out: list[Hit], *, decode_veils: bool) -> None:
    text = data.decode("latin-1")
    for p in pats:
        m = p.search(text)
        if m:
            out.append((rel, None, f"operator identity {m.group(0)!r} in the compiled bytes"))
            break
    # utf-16 would hide a name from the latin-1 view; text constants in vori
    # are utf-8, but a non-ASCII-only escape never matches an ASCII pattern.
    if decode_veils:
        for t in veiled_texts(data):
            _scan_text(t, pats, rel, out, what=" (inside a veiled constant, decoded)")


def _veiled_from_repo(repo: Path, pats, out: list[Hit]) -> None:
    import runtime_tree
    for mod, names in runtime_tree.VEILED_CONSTANTS.items():
        path = repo / "vori" / mod
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text())
        for node in tree.body:
            tgt = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else \
                (node.target if isinstance(node, ast.AnnAssign) else None)
            if isinstance(tgt, ast.Name) and tgt.id in names:
                val = getattr(node, "value", None)
                if isinstance(val, ast.Constant) and isinstance(val.value, str):
                    _scan_text(val.value, pats, f"vori/{mod}::{tgt.id}", out,
                               base_line=node.lineno - 1, what=" (veiled constant, read from source)")


_LC_CODE_SIGNATURE = 0x1D
_CSMAGIC_EMBEDDED_SIGNATURE = b"\xfa\xde\x0c\xc0"   # big-endian superblob magic


def _thin_signature_range(data: bytes, base: int) -> list[tuple[int, int]]:
    """The code-signature blob of one Mach-O slice starting at `base`, as an
    absolute (start, end) byte range, or [] if there is none."""
    if base < 0 or base + 32 > len(data):
        return []
    magic = struct.unpack_from("<I", data, base)[0]
    if magic == 0xFEEDFACF:        # MH_MAGIC_64
        hdr = 32
    elif magic == 0xFEEDFACE:      # MH_MAGIC
        hdr = 28
    else:
        return []
    ncmds = struct.unpack_from("<I", data, base + 16)[0]
    p = base + hdr
    for _ in range(min(ncmds, 4096)):
        if p + 16 > len(data):
            break
        cmd, size = struct.unpack_from("<II", data, p)
        if cmd == _LC_CODE_SIGNATURE:
            off, ln = struct.unpack_from("<II", data, p + 8)
            a, z = base + off, base + off + ln
            # Mask only a real signature: it must start with the superblob magic
            # and stay inside the file. A crafted load command pointing at the
            # code cannot hide anything.
            if z <= len(data) and data[a:a + 4] == _CSMAGIC_EMBEDDED_SIGNATURE:
                return [(a, z)]
            return []
        if size < 8:
            break
        p += size
    return []


def signature_ranges(data: bytes) -> list[tuple[int, int]]:
    """Byte ranges of the code-signature blobs in a thin or universal Mach-O.

    The blob holds the Developer ID certificate chain. Its subject is the
    signing account's legal name, which Apple writes, not the build, so the
    identity scan cannot fail on it. Everything else in the file is read."""
    if len(data) < 8:
        return []
    fat = struct.unpack_from(">I", data, 0)[0]
    if fat in (0xCAFEBABE, 0xCAFEBABF):
        n = struct.unpack_from(">I", data, 4)[0]
        if not 0 < n <= 16:            # 0xCAFEBABE is also a Java class file
            return []
        step = 20 if fat == 0xCAFEBABE else 32
        out: list[tuple[int, int]] = []
        for i in range(n):
            at = 8 + i * step + 8      # fat_arch.offset
            if at + 8 > len(data):
                break
            off = (struct.unpack_from(">I", data, at)[0] if fat == 0xCAFEBABE
                   else struct.unpack_from(">Q", data, at)[0])
            out += _thin_signature_range(data, off)
        return out
    return _thin_signature_range(data, 0)


def without_signature(data: bytes) -> bytes:
    """`data` with each code-signature blob zeroed (same length, so offsets hold)."""
    ranges = signature_ranges(data)
    if not ranges:
        return data
    buf = bytearray(data)
    for a, z in ranges:
        buf[a:z] = bytes(z - a)
    return bytes(buf)


def scan_artefact(app: Path, *, repo: Path = REPO_ROOT, patterns=None, allow=None) -> list[Hit]:
    """Scan a built `.app` / install tree. Third-party packages in
    site-packages are skipped (they are not ours to edit and name their own
    authors); vori's own tree, every text file outside site-packages, and
    the app's executables are read, minus their code-signature blob
    (the Developer ID certificate, which names the signing account)."""
    pats = patterns or load_patterns()
    allow = load_allow() if allow is None else allow
    out: list[Hit] = []
    for path in sorted(app.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(app).as_posix()
        parts = path.relative_to(app).parts
        in_site = "site-packages" in parts
        in_vori = in_site and parts[parts.index("site-packages") + 1:][:1] == ("vori",)
        if in_site and not in_vori:
            continue
        if _allowed(rel, allow):
            continue
        suffix = path.suffix.lower()
        if suffix == ".pyc":
            if in_vori:
                _scan_bytes(path.read_bytes(), pats, rel, out, decode_veils=True)
        elif suffix in TEXT_SUFFIXES or suffix == ".py":
            _scan_text(path.read_text(errors="replace"), pats, rel, out)
        elif "MacOS" in parts or (suffix in ("", ".exe", ".dll", ".dylib") and "bin" in parts[-2:-1]):
            if path.stat().st_size < 200 * 1024 * 1024:
                _scan_bytes(without_signature(path.read_bytes()), pats, rel, out, decode_veils=False)
    _veiled_from_repo(repo, pats, out)
    return out


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[1] == "--source":
        hits = scan_source()
    elif len(argv) == 2:
        hits = scan_artefact(Path(argv[1]))
    else:
        print("usage: operator_identity.py --source | <built-app-dir>")
        return 2
    for rel, line, msg in hits:
        print(f"{rel}:{line}: {msg}" if line else f"{rel}: {msg}")
    print(f"{len(hits)} finding(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
