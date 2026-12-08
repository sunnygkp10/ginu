"""The operator-identity gate, red then green (fix 3).

The leak this guards against was invisible to `strings`: the prompt that
named the operator is veiled (zlib + XOR) in the shipped `.pyc`. So the
important cases here are the veiled ones -- a gate that only read the bytes
would pass every one of them.
"""
from __future__ import annotations

import py_compile
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import operator_identity as oi            # noqa: E402
import release_gate as gate               # noqa: E402
from vori._veil import veil               # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    FAILED += 0 if ok else 1


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def pyc(path: Path, source: str) -> Path:
    """Compile `source` the way the build does: .pyc only, no .py."""
    src = write(path.with_suffix(".py"), source)
    py_compile.compile(str(src), cfile=str(path.with_suffix(".pyc")), doraise=True)
    src.unlink()
    return path.with_suffix(".pyc")


def app(tmp: str) -> tuple[Path, Path]:
    root = Path(tmp) / "Ginu.app"
    pkg = root / "Contents/Resources/runtime/lib/python3.12/site-packages/vori"
    write(pkg / "__init__.py", "")
    return root, pkg


def ctx(root: Path):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    return gate.GateContext(app_path=root, manifest_path=root / "m.json", manifest={},
                            tauri_manifest_path=None, dmg_path=None, platform="darwin-aarch64",
                            info_panel_source=root / "c.ts")


CERT = b"0\x82..Developer ID Application: Robin Example (ABCDE12345)..U...Robin Example1"


def macho(sig_payload: bytes, *, text: bytes = b"\x00" * 64, magic_ok: bool = True) -> bytes:
    """A minimal thin arm64 Mach-O: header, one LC_CODE_SIGNATURE, a 'text' area,
    then the signature blob at the end, where codesign puts it."""
    hdr_len, lc_len = 32, 16
    dataoff = hdr_len + lc_len + len(text)
    blob = (b"\xfa\xde\x0c\xc0" if magic_ok else b"\x00\x00\x00\x00") \
        + struct.pack(">I", 8 + len(sig_payload)) + sig_payload
    header = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, lc_len, 0, 0)
    lc = struct.pack("<IIII", 0x1D, lc_len, dataoff, len(blob))
    return header + lc + text + blob


def exe_at(tmp: str, rel: str, data: bytes) -> Path:
    root, _pkg = app(tmp)
    exe = root / rel
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(data)
    return root


def fake_repo(tmp: str, hint: str) -> Path:
    repo = Path(tmp) / "repo"
    write(repo / "vori/memory/model.py", f'_SCOPE_HINT = {hint!r}\n_DREAMER_PROMPT = "x"\n')
    return repo


def main() -> int:
    print("the patterns")
    pats = oi.load_patterns()
    for text in ("Robin", "Example Developer", "robin@example.com", "/Users/robin/code",
                 "-Users-robin-code", "com.example.vori", "ROBIN, the person"):
        check(f"matches {text!r}", any(p.search(text) for p in pats))
    check("does not match a neutral line", not any(p.search("the user, Alex Example") for p in pats))

    print("the source layer")
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        write(repo / "vori/ok.py", '"""The user wrote this docstring."""\n# The user: comment\nX = "the user"\n')
        check("docstrings and comments are not shipped, so not read", oi.scan_source(repo) == [])
        write(repo / "vori/bad.py", 'X = "hello"\nHINT = "facts about ROBIN, the person"\n')
        hits = oi.scan_source(repo)
        check("a string constant is caught with its line",
              len(hits) == 1 and hits[0][:2] == ("vori/bad.py", 2), str(hits))
        write(repo / "vori/data.json", '{"notes": ["(Robin, 2026)"]}')
        check("a shipped data file is caught",
              any(h[0] == "vori/data.json" for h in oi.scan_source(repo)))
        write(repo / "vori/NOTICE-FOR-AI-ASSISTANTS.md", "Example Developer holds all rights")
        check("the allowlisted notice is skipped",
              not any("NOTICE" in h[0] for h in oi.scan_source(repo)))
    check("the real repo's shipped source is clean", oi.scan_source() == [],
          "\n".join(f"{p}:{l}: {m}" for p, l, m in oi.scan_source()[:5]))

    print("the artefact layer -- red")
    with tempfile.TemporaryDirectory() as tmp:
        root, pkg = app(tmp)
        r = gate.check_no_operator_identity(ctx(root))
        check("a clean tree passes", r.status == "pass", str(r.findings))

    with tempfile.TemporaryDirectory() as tmp:
        root, pkg = app(tmp)
        write(pkg / "leak.py", 'X = "Robin"\n')
        r = gate.check_no_operator_identity(ctx(root))
        check("a .py naming the operator fails, naming the file",
              r.status == "fail" and any("leak.py" in f.path for f in r.findings), str(r.findings))

    with tempfile.TemporaryDirectory() as tmp:
        root, pkg = app(tmp)
        write(root / "Contents/Resources/web/assets/app.js", 'var a="/Users/robin/x";')
        r = gate.check_no_operator_identity(ctx(root))
        check("a web bundle with a home path fails",
              r.status == "fail" and any("app.js" in f.path for f in r.findings), str(r.findings))

    with tempfile.TemporaryDirectory() as tmp:
        root, pkg = app(tmp)
        pyc(pkg / "mail", 'EMAIL = "robin@example.com"\n')
        r = gate.check_no_operator_identity(ctx(root))
        check("a .pyc constant fails",
              r.status == "fail" and any("mail.pyc" in f.path for f in r.findings), str(r.findings))

    with tempfile.TemporaryDirectory() as tmp:
        root, pkg = app(tmp)
        blob = veil("about-me is facts about ROBIN, the person")
        p = pyc(pkg / "hint", f"_SCOPE_HINT = {blob!r}\n")
        check("precondition: the veil hides the name from a bytes scan",
              b"robin" not in p.read_bytes().lower())
        r = gate.check_no_operator_identity(ctx(root))
        check("a veiled constant in a .pyc fails, decoded",
              r.status == "fail" and any("veiled" in f.message and "hint.pyc" in f.path
                                         for f in r.findings), str(r.findings))

    with tempfile.TemporaryDirectory() as tmp:
        root, pkg = app(tmp)
        repo = fake_repo(tmp, "facts about ROBIN, the person")
        hits = oi.scan_artefact(root, repo=repo)
        check("a veiled constant is also read back from the repo source",
              any("_SCOPE_HINT" in h[0] for h in hits), str(hits))

    with tempfile.TemporaryDirectory() as tmp:
        root, pkg = app(tmp)
        write(root / "Contents/MacOS/ginu", "\x00\x01/Users/robin/code/x\x00")
        check("the app executable is read",
              any("MacOS/ginu" in h[0] for h in oi.scan_artefact(root, repo=fake_repo(tmp, "ok"))))

    print("the artefact layer -- the code signature")
    with tempfile.TemporaryDirectory() as tmp:
        root = exe_at(tmp, "Contents/MacOS/aec_io", macho(CERT))
        check("precondition: the certificate names the operator in the raw bytes",
              b"Robin" in (root / "Contents/MacOS/aec_io").read_bytes())
        hits = oi.scan_artefact(root, repo=fake_repo(tmp, "ok"))
        check("the Developer ID certificate inside the signature blob passes", hits == [], str(hits))

    with tempfile.TemporaryDirectory() as tmp:
        root = exe_at(tmp, "Contents/MacOS/ginu-desktop",
                      macho(CERT, text=b"\x00/Users/robin/.cargo/registry/src/x/tokio/src/lib.rs\x00"))
        hits = oi.scan_artefact(root, repo=fake_repo(tmp, "ok"))
        check("a home path in the code of a signed binary still fails",
              any("ginu-desktop" in h[0] and "robin" in h[2].lower() for h in hits), str(hits))

    with tempfile.TemporaryDirectory() as tmp:
        root = exe_at(tmp, "Contents/Resources/bin/tmux", macho(CERT, magic_ok=False))
        hits = oi.scan_artefact(root, repo=fake_repo(tmp, "ok"))
        check("a load command pointing at bytes that are not a signature masks nothing",
              any("bin/tmux" in h[0] for h in hits), str(hits))

    with tempfile.TemporaryDirectory() as tmp:
        thin = macho(CERT)
        fat = struct.pack(">II", 0xCAFEBABE, 1) + struct.pack(">iiIII", 0x0100000C, 0, 4096, len(thin), 12)
        root = exe_at(tmp, "Contents/MacOS/aec_io", fat + b"\x00" * (4096 - len(fat)) + thin)
        hits = oi.scan_artefact(root, repo=fake_repo(tmp, "ok"))
        check("a universal binary's per-slice signature is masked too", hits == [], str(hits))

    print("the artefact layer -- green")
    with tempfile.TemporaryDirectory() as tmp:
        root, pkg = app(tmp)
        pyc(pkg / "fine", 'X = "the user, they/them"\n')
        blob = veil("about-me is facts about the user")
        pyc(pkg / "hint", f"_SCOPE_HINT = {blob!r}\n")
        write(root / "Contents/Resources/NOTICE-FOR-AI-ASSISTANTS.md", "Example Developer holds all rights")
        write(root / "Contents/Resources/runtime/lib/python3.12/site-packages/numpy/AUTHORS.txt", "Robin")
        hits = oi.scan_artefact(root, repo=fake_repo(tmp, "facts about the user"))
        check("clean pycs, a clean veil, the allowlisted notice and third-party authors pass",
              hits == [], str(hits))

    print("\n" + ("FAILED" if FAILED else "all ok"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
