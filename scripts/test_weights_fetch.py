#!/usr/bin/env python3
"""The manifest-driven weight download (platform-independence T3.2, FR-19).

    python scripts/test_weights_fetch.py

T3.2's three done-conditions, each as a real assertion against a loopback
HTTP fixture rather than the network:

1. a fetch killed mid-file and restarted **resumes** from the `.part` —
   proved by the `Range` header the server saw and by the second request
   moving fewer bytes than the first;
2. a corrupted `.part` is **refused with the file named** — both the
   sha256 shape and the oversized-partial (HTTP 416) shape;
3. **no `huggingface_hub` import outside `backends/`** — asked of
   `scripts/check_seam_imports.py`, which is the thing that enforces it,
   not of a grep written here.

Plus the three defects found reading the first cut of the rewrite:

* `.part` was built with `with_suffix`, which *replaces* the extension:
  `model.safetensors` and `model.bin` in one directory both became
  `model.part` and a resume spliced one file onto the other;
* `present()` hashed the whole file, which put a full re-hash of every
  model on disk on the boot thread every start;
* a resumed download never checked the server honoured the `Range`, so a
  200-with-the-whole-body was appended onto the partial and surfaced as
  "sha256 mismatch" — the wrong cause entirely.

The download tests drive `_download_with_resume` / `_verify_and_rename`
directly over http. The manifest-level behaviour (`present`, `rows`,
`prefetch`) lives in `test_weights_prefetch.py`, which shares this
directory's `weights_testkit.py`.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import pathlib
import sys
import tempfile
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import weights_testkit as kit  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def _cancel_at(limit: int) -> tuple[threading.Event, object]:
    """A cancel event and an `on_bytes` callback that sets it past `limit`.

    The download loop swallows exceptions out of `on_bytes` (a broken
    reporter must not kill a download), so a test cannot raise from there.
    It sets the event instead, and the loop's own check at the top of the
    next iteration raises `Cancelled` — the same path a real cancel takes,
    which is the point: this is a genuine mid-file kill, not a
    hand-written `.part`.
    """
    stop = threading.Event()

    def on(done):
        if done >= limit:
            stop.set()

    return stop, on


# ── defect 1: `<file>.part` is appended, never substituted ────────────────

def part_naming(weights) -> None:
    print("\n\033[1mthe partial file's name\033[0m\n")
    d = pathlib.Path("/models/stt/fx/base")
    check(weights._part_path(d / "model.safetensors").name
          == "model.safetensors.part",
          "the .part suffix is appended to the whole name",
          weights._part_path(d / "model.safetensors").name)
    check(weights._part_path(d / "model.safetensors")
          != weights._part_path(d / "model.bin"),
          "two files sharing a stem get two different .part files",
          f"{weights._part_path(d / 'model.safetensors')} vs "
          f"{weights._part_path(d / 'model.bin')}")
    check(weights._part_path(d / "model").name == "model.part",
          "a file with no extension still gets exactly one .part")


def stem_collision(weights, base: str, state, root: pathlib.Path) -> None:
    """Two weights sharing a stem, one of them half-downloaded.

    `Path("model.safetensors").with_suffix(".part")` is `model.part`. With
    that, the partial left by the killed `model.safetensors` fetch below is
    picked up as `model.bin`'s partial, `model.bin` resumes from an offset
    into a *different* file's bytes, and the result fails its sha256 —
    reported as corruption, caused by a naming bug.
    """
    print("\n\033[1mtwo weights sharing a stem (defect 1)\033[0m\n")
    st, bn = kit.body(1 << 20, 1), kit.body(1 << 20, 2)
    state.bodies["/model.safetensors"] = st
    state.bodies["/model.bin"] = bn

    d = root / "collide"
    dest_st, dest_bn = d / "model.safetensors", d / "model.bin"

    stop, on = _cancel_at(len(st) // 2)
    try:
        weights._download_with_resume(
            f"{base}/model.safetensors", dest_st, cancel=stop, on_bytes=on)
        check(False, "a cancel mid-file raises Cancelled")
    except weights.Cancelled:
        check(True, "a cancel mid-file raises Cancelled")
    except Exception as e:  # noqa: BLE001
        check(False, "a cancel mid-file raises Cancelled", repr(e))

    part_st = d / "model.safetensors.part"
    size_st = part_st.stat().st_size if part_st.exists() else -1
    check(0 < size_st < len(st),
          "…leaving a partial named after the whole filename", str(size_st))

    try:
        weights._download_with_resume(f"{base}/model.bin", dest_bn)
        weights._verify_and_rename(
            weights._part_path(dest_bn), dest_bn, kit.sha(bn))
        ok, why = dest_bn.is_file() and dest_bn.read_bytes() == bn, ""
    except Exception as e:  # noqa: BLE001
        ok, why = False, repr(e)
    check(ok, "the sibling downloads clean instead of resuming the other's "
              "partial", why)
    check(part_st.exists() and part_st.stat().st_size == size_st,
          "…and the first file's partial is left exactly as it was")


# ── done-condition 1: a killed fetch resumes ──────────────────────────────

def resume(weights, base: str, state, root: pathlib.Path) -> None:
    print("\n\033[1ma killed fetch resumes (done-condition 1)\033[0m\n")
    data = kit.body(2 << 20, 3)
    state.bodies["/resume.bin"] = data
    dest = root / "resume" / "resume.bin"
    part = weights._part_path(dest)

    # Kill it three quarters in, so "the second request moved fewer bytes"
    # is arithmetic rather than a race: whatever the server managed to push
    # on the first request is at least what the client read (>= 75%), and
    # the second request can only carry the remaining 25%.
    stop, on = _cancel_at(int(len(data) * 0.75))
    try:
        weights._download_with_resume(
            f"{base}/resume.bin", dest, cancel=stop, on_bytes=on)
        check(False, "the first fetch is killed mid-file")
    except weights.Cancelled:
        check(True, "the first fetch is killed mid-file")

    n = part.stat().st_size if part.exists() else -1
    check(n >= int(len(data) * 0.75),
          "…and the bytes already down are kept in the .part", str(n))

    try:
        weights._download_with_resume(f"{base}/resume.bin", dest)
        weights._verify_and_rename(part, dest, kit.sha(data))
        ok, why = True, ""
    except Exception as e:  # noqa: BLE001
        ok, why = False, repr(e)
    check(ok, "the restarted fetch completes", why)

    reqs = state.for_path("/resume.bin")
    check(len(reqs) == 2, "the server saw exactly two requests", str(len(reqs)))
    if len(reqs) == 2:
        first, second = reqs
        check(first["range"] is None,
              "the first request asks for no range", str(first["range"]))
        check(second["range"] == f"bytes={n}-",
              "the second request asks for a Range starting at the .part's "
              "size", str(second["range"]))
        check(second["status"] == 206,
              "…and the server honours it with a 206", str(second["status"]))
        check(second["sent"] < first["sent"],
              "the second request transfers fewer bytes than the first",
              f"{second['sent']} vs {first['sent']}")
        check(second["sent"] == len(data) - n,
              "…exactly the tail, not the whole file again",
              f"{second['sent']} vs {len(data) - n}")

    check(dest.is_file() and dest.read_bytes() == data,
          "the resumed file is byte-for-byte the original")
    check(not part.exists(), "…and the .part is renamed away, not left behind")


# ── done-condition 2: a corrupted .part is refused, by name ───────────────

def corrupt_refused(weights, base: str, state, root: pathlib.Path) -> None:
    print("\n\033[1ma corrupted .part is refused (done-condition 2)\033[0m\n")
    data = kit.body(1 << 20, 4)
    state.bodies["/corrupt.safetensors"] = data

    # (a) a partial of plausible length holding the wrong bytes. The resume
    #     succeeds at the transport level and the sha256 at the end is the
    #     only thing that can catch it.
    dest = root / "corrupt" / "corrupt.safetensors"
    part = weights._part_path(dest)
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"\x00" * (len(data) // 2))

    msg = ""
    try:
        weights._download_with_resume(f"{base}/corrupt.safetensors", dest)
        weights._verify_and_rename(part, dest, kit.sha(data))
        check(False, "a corrupted .part is refused")
    except RuntimeError as e:
        msg = str(e)
        check(True, "a corrupted .part is refused")
    check("corrupt.safetensors" in msg,
          "…with the file named in the error", msg)
    check("sha256" in msg, "…and the reason named too", msg)
    check(not part.exists(), "…the bad partial is removed")
    check(not dest.exists(), "…and nothing is renamed into place")

    # (b) a partial longer than the file itself. The server answers 416 and
    #     that must surface as corruption naming the file, not as a bare
    #     HTTPError out of urllib.
    dest2 = root / "corrupt" / "oversize.bin"
    state.bodies["/oversize.bin"] = data
    part2 = weights._part_path(dest2)
    part2.parent.mkdir(parents=True, exist_ok=True)
    part2.write_bytes(b"\x00" * (len(data) + 4096))

    msg2 = ""
    try:
        weights._download_with_resume(f"{base}/oversize.bin", dest2)
        check(False, "an oversized .part is refused")
    except RuntimeError as e:
        msg2 = str(e)
        check(True, "an oversized .part is refused")
    check("oversize.bin" in msg2, "…with the file named", msg2)
    check("416" in msg2, "…and the server's answer named", msg2)
    check(not part2.exists(), "…and the bad partial removed")


# ── defect 3: a Range the server ignores ──────────────────────────────────

def range_ignored(weights, base: str, state, root: pathlib.Path) -> None:
    print("\n\033[1ma server that ignores Range (defect 3)\033[0m\n")
    data = kit.body(1 << 20, 5)
    state.bodies["/norange.bin"] = data
    state.ignore_range = True

    dest = root / "norange" / "norange.bin"
    part = weights._part_path(dest)
    part.parent.mkdir(parents=True, exist_ok=True)
    half = len(data) // 2
    part.write_bytes(data[:half])          # a perfectly good partial

    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            weights._download_with_resume(f"{base}/norange.bin", dest)
            weights._verify_and_rename(part, dest, kit.sha(data))
        ok, why = True, ""
    except Exception as e:  # noqa: BLE001
        ok, why = False, repr(e)
    finally:
        state.ignore_range = False

    check(ok, "a 200 answer to a Range request restarts the file instead of "
              "appending to the partial", why)
    check(dest.is_file() and dest.read_bytes() == data,
          "…and the result is byte-for-byte the original")

    reqs = state.for_path("/norange.bin")
    check(len(reqs) == 1 and reqs[0]["range"] == f"bytes={half}-",
          "the Range header really was sent", str(reqs))
    check(reqs and reqs[0]["status"] == 200,
          "…and really was answered 200, not 206", str(reqs[-1]["status"]))

    said = err.getvalue()
    check("norange.bin" in said and "200" in said,
          "the reason is logged, naming the file and the status", said.strip())
    check("Range" in said and "not honoured" in said,
          "…and named as a Range the server did not honour, not as a hash "
          "mismatch", said.strip())
    check("sha256" not in said,
          "…the misleading cause is never what gets reported", said.strip())

    # The same line lands in the durable machine ledger, which is what
    # anyone reads back after the fact.
    from vori.storage import machine, paths
    ledger = paths.logs() / machine.path_for()
    rows = ([json.loads(ln) for ln in
             ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if ledger.is_file() else [])
    check(any("norange.bin" in r.get("text", "")
              and "not honoured" in r.get("text", "") for r in rows),
          "…and is on the machine channel too, not only on stderr",
          str(rows[-1] if rows else "no ledger"))


# ── defect 2: hashing streams, and present() does not hash at all ─────────

def cheap_presence(weights, root: pathlib.Path, home: pathlib.Path) -> None:
    print("\n\033[1mhashing streams, presence is cheap (defect 2)\033[0m\n")

    big = root / "hash" / "big.bin"
    big.parent.mkdir(parents=True, exist_ok=True)
    blob = kit.body(3 * (1 << 20) + 7, 6)       # three chunks and a bit
    big.write_bytes(blob)
    check(weights._sha256_file(big) == hashlib.sha256(blob).hexdigest(),
          "_sha256_file streams to the same digest as one read")

    # By AST, not by grep: the module's own docstrings say the words
    # "never path.read_bytes()", and a substring search finds the rule as
    # readily as a breach of it. `read_state` is exempt: `download-state.json`
    # is a few KB of bookkeeping, not a weight, and reading it whole is the
    # point (T3.3).
    src = (ROOT / "vori" / "inference" / "weights.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    exempt_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "read_state":
            exempt_lines.update(
                range(node.lineno, (node.end_lineno or node.lineno) + 1))
    slurps = [n.lineno for n in ast.walk(tree)
              if isinstance(n, ast.Call)
              and isinstance(n.func, ast.Attribute)
              and n.func.attr in ("read_bytes", "read_text")
              and n.lineno not in exempt_lines]
    check(not slurps,
          "weights.py never reads a whole weight into memory",
          f"whole-file read at line(s) {slurps}")

    data = kit.body(1 << 20, 7)
    row = kit.weight_row("stt", "present.bin", data)
    kit.write_manifest(home, [row])

    from vori.storage import paths
    dest = paths.models() / "stt" / "fx" / "base" / "present.bin"
    dest.parent.mkdir(parents=True, exist_ok=True)
    w = weights.Weight("stt", len(data))

    # Right size, wrong bytes: the cheap check must accept it and the
    # explicit verify must not. That is the whole distinction.
    dest.write_bytes(b"\x00" * len(data))
    check(weights.present(w) is True,
          "present() passes on existence and size alone")
    check(weights.present(w, verify=True) is False,
          "…and verify=True is what catches the wrong content")
    check(weights.total_bytes(missing_only=True) == 0,
          "boot's total_bytes() takes the cheap answer")

    calls: list = []
    real = weights._sha256_file
    weights._sha256_file = lambda p: calls.append(p) or real(p)
    try:
        weights.total_bytes(missing_only=True)
        check(calls == [], "…hashing nothing at all on the way",
              str([p.name for p in calls]))
        weights.present(w, verify=True)
        check(len(calls) == 1, "verify=True hashes exactly once",
              str(len(calls)))
    finally:
        weights._sha256_file = real

    dest.write_bytes(b"\x00" * (len(data) - 1))
    check(weights.present(w) is False, "a short file is not present")
    check(weights.total_bytes(missing_only=True) == len(data),
          "…and is still owed in full")

    dest.unlink()
    check(weights.present(w) is False, "a missing file is not present")


# ── T3.3 done-condition: the Progress callback type is gone ───────────────

def no_progress_type() -> None:
    print("\n\033[1mno Progress callback type left (T3.3)\033[0m\n")
    src = (ROOT / "vori" / "inference" / "weights.py").read_text(encoding="utf-8")
    hits = [i + 1 for i, line in enumerate(src.splitlines()) if "Progress" in line]
    check(not hits,
          'grep -n "Progress" vori/inference/weights.py returns nothing',
          f"found at line(s) {hits}")


# ── done-condition 3: the seam ────────────────────────────────────────────

def seam() -> None:
    print("\n\033[1mno huggingface_hub outside backends/ "
          "(done-condition 3)\033[0m\n")
    import check_seam_imports as seam_mod

    violations = seam_mod.scan(seam_mod.VORI_ROOT)
    hub = [v for v in violations if v.name == "huggingface_hub"]
    under_inference = [
        v for v in hub
        if v.file.relative_to(seam_mod.VORI_ROOT).parts[0] == "inference"]
    check(not under_inference,
          "the checker finds no huggingface_hub import under vori/inference/",
          str([str(v.file) for v in under_inference]))

    baseline = seam_mod.load_baseline(seam_mod.DEFAULT_BASELINE_PATH)
    check(("inference/weights.py", "huggingface_hub") not in baseline,
          "…and its baseline row is gone, so the seam is enforced rather "
          "than excused")

    cmp = seam_mod.compare_with_baseline(
        violations, seam_mod.VORI_ROOT, baseline)
    check(not cmp.stale, "the frozen baseline has no stale rows left",
          str(cmp.stale))
    check(not cmp.new, "and no new seam violations",
          str([(str(v.file), v.name) for v in cmp.new]))


def main() -> int:
    print("\n\033[1mthe manifest-driven weight download (T3.2)\033[0m")

    with tempfile.TemporaryDirectory(prefix="vori-weights-fetch-") as td:
        home = pathlib.Path(td) / "home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        # Imported after VORI_HOME is set. `paths` resolves per call, so
        # this is belt and braces, but a test that reaches the real store
        # is not a mistake worth risking.
        from vori.inference import weights

        root = pathlib.Path(td) / "dl"
        part_naming(weights)
        with kit.serving({}) as (base, state):
            stem_collision(weights, base, state, root)
            resume(weights, base, state, root)
            corrupt_refused(weights, base, state, root)
            range_ignored(weights, base, state, root)
        cheap_presence(weights, root, home)
        no_progress_type()
        seam()

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\033[32mall green\033[0m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
