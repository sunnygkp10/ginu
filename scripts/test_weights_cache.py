#!/usr/bin/env python3
"""A warm Hugging Face cache, and verifying what is already on disk.

    python scripts/test_weights_cache.py

Platform-independence T3.4 and T3.5, each done-condition as a real
assertion against the loopback fixture in `weights_testkit.py`. Nothing
here touches the network and nothing here downloads: the "cache" is a
directory tree built in a temp dir in the layout `huggingface_hub` uses,
pointed at through `HF_HOME`.

T3.4 — adopt an existing cache:

1. a store with a warm cache **reaches ready with zero bytes downloaded**.
   Proved by comparison, not by assertion into the void: the same prefetch
   carries a second weight with *no* cache entry, and the fixture server
   is asked how many requests it saw for each. The warm one must be zero
   and the cold one must not be, which is only possible if the server was
   reachable the whole time.
2. a cache entry whose **hash is wrong is ignored**, the weight is
   downloaded instead, and the reason is said out loud. This is the
   load-bearing half: an adoption that skipped the hash would pass every
   check in (1) and quietly install someone else's bytes.

T3.5 — verify at every boot:

3. **truncating a fetched weight by one byte makes the next boot refuse
   and name it** — and refuse *without* re-fetching it, without deleting
   it, and even with a perfectly good copy sitting in the Hugging Face
   cache next door. A file that has gone bad is a thing to say, not a
   thing to paper over.
4. a wrong file of the *right size* is invisible to boot, which is the
   deliberate cost of not hashing gigabytes every start, and is exactly
   what `--verify-weights` is for.

The boot path under test is `prefetch()`, because that is what
`session.py:_start_weight_prefetch` calls; this lane does not own
`session.py`.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import weights_testkit as kit  # noqa: E402

FAILS: list[str] = []

REPO = "vori-test/weights"
#: A plausible commit sha. Never a branch name, so the tests that exercise
#: `refs/<branch>` resolution are exercising it and not coincidence.
SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def _set_env(name: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


@contextlib.contextmanager
def env(**kw):
    """Set environment variables for the block; `None` removes one."""
    old = {k: os.environ.get(k) for k in kw}
    for k, v in kw.items():
        _set_env(k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            _set_env(k, v)


def ledger_says(*needles: str) -> bool:
    """True when one line of the machine ledger holds every needle."""
    from vori.storage import machine, paths

    path = paths.logs() / machine.path_for()
    if not path.is_file():
        return False
    with path.open("r", encoding="utf-8") as f:
        rows = [json.loads(ln) for ln in f if ln.strip()]
    return any(all(n in r.get("text", "") for n in needles) for r in rows)


def dest_for(role: str, name: str) -> pathlib.Path:
    from vori.storage import paths

    return paths.models() / role / "fx" / "base" / name


# ── where a cache is looked for ───────────────────────────────────────────

def cache_root(weights) -> None:
    """The four places, in the order `huggingface_hub` resolves them."""
    print("\n\033[1mwhere an existing cache is looked for\033[0m\n")

    with env(HF_HUB_CACHE=None, HF_HOME=None, XDG_CACHE_HOME=None):
        check(weights._hf_cache_root()
              == pathlib.Path.home() / ".cache" / "huggingface" / "hub",
              "with nothing set, ~/.cache/huggingface/hub",
              str(weights._hf_cache_root()))

    with env(HF_HUB_CACHE=None, HF_HOME=None, XDG_CACHE_HOME="/x"):
        check(weights._hf_cache_root()
              == pathlib.Path("/x/huggingface/hub"),
              "XDG_CACHE_HOME moves it", str(weights._hf_cache_root()))

    with env(HF_HUB_CACHE=None, HF_HOME="/h", XDG_CACHE_HOME="/x"):
        check(weights._hf_cache_root() == pathlib.Path("/h/hub"),
              "HF_HOME beats XDG_CACHE_HOME", str(weights._hf_cache_root()))

    with env(HF_HUB_CACHE="/c", HF_HOME="/h", XDG_CACHE_HOME="/x"):
        check(weights._hf_cache_root() == pathlib.Path("/c"),
              "HF_HUB_CACHE beats both, and is used as-is",
              str(weights._hf_cache_root()))


def url_shapes(weights) -> None:
    """Only a Hugging Face `resolve` URL makes a cache worth looking in."""
    print("\n\033[1mwhich URLs name a cached file\033[0m\n")

    read = weights._hf_repo_and_path

    nested = read(kit.hf_url(REPO, "main", "a/model.bin"))
    check(nested == (REPO, "main", "a/model.bin"),
          "owner/repo, revision and the path inside it are read off the URL",
          str(nested))

    queried = read(kit.hf_url(REPO, "main", "m.bin") + "?download=true")
    check(queried == (REPO, "main", "m.bin"),
          "a query string is not part of the path", str(queried))

    check(read("https://weights.test/model.bin") is None,
          "another host is not a Hugging Face URL")
    check(read(f"https://huggingface.co/{REPO}") is None,
          "a repo root names no file")
    check(read(f"https://huggingface.co/{REPO}/blob/main/m.bin") is None,
          "…and neither does a /blob/ link, which serves a web page")
    check(weights._hf_candidates("https://weights.test/model.bin") == [],
          "a non-Hugging-Face URL asks the cache nothing at all")


# ── done-condition 1: a warm cache downloads nothing ──────────────────────

def warm_cache(weights, home: pathlib.Path, hub: pathlib.Path, state) -> None:
    print("\n\033[1ma warm cache reaches ready with zero bytes downloaded "
          "(T3.4, done-condition 1)\033[0m\n")

    warm = kit.body(300 << 10, 21)
    cold = kit.body(100 << 10, 22)
    warm_url = kit.hf_url(REPO, SHA, "warm.bin")
    cold_url = kit.hf_url(REPO, SHA, "cold.bin")
    state.bodies[kit.hf_path(REPO, SHA, "warm.bin")] = warm
    state.bodies[kit.hf_path(REPO, SHA, "cold.bin")] = cold

    cached = kit.hf_cache_entry(hub, REPO, SHA, "warm.bin", warm)
    kit.write_manifest(home, [
        kit.weight_row("stt", "warm.bin", warm, url=warm_url),
        kit.weight_row("tts", "cold.bin", cold, url=cold_url),
    ])

    owed = weights.total_bytes(missing_only=True)
    check(owed == len(warm) + len(cold),
          "before the run, both weights are owed — the cache is not a lie "
          "told by present()", str(owed))

    # Half a download of the file the cache is about to supply. Adopting
    # must clear it: a .part left beside a finished weight is what a later
    # run would try to Range-resume against.
    stale = weights._part_path(dest_for("stt", "warm.bin"))
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(warm[:1000])

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        weights.prefetch()
    said = err.getvalue()
    final = weights.read_state()

    dest = dest_for("stt", "warm.bin")
    other = dest_for("tts", "cold.bin")

    warm_reqs = state.for_path(kit.hf_path(REPO, SHA, "warm.bin"))
    cold_reqs = state.for_path(kit.hf_path(REPO, SHA, "cold.bin"))
    check(len(warm_reqs) == 0,
          "the cached weight is never requested from the server",
          f"{len(warm_reqs)} request(s)")
    check(len(cold_reqs) == 1,
          "…while the uncached one is — so the server was reachable and the "
          "zero above is a choice, not a broken fixture", str(len(cold_reqs)))

    with dest.open("rb") as f:
        landed = f.read()
    check(dest.is_file() and landed == warm,
          "the cached bytes land under models/<role>/<backend>/<tier>/")
    check(other.is_file(), "…and the downloaded one lands beside it")

    check(dest.stat().st_ino == cached.stat().st_ino,
          "adoption is a hardlink — one copy of the bytes on the disk, not two",
          f"{dest.stat().st_ino} vs {cached.stat().st_ino}")
    check(dest.stat().st_nlink >= 2, "…so the link count says two names",
          str(dest.stat().st_nlink))

    check(weights.present(weights.Weight("stt", len(warm))) is True,
          "the adopted weight counts as present")
    check(weights.total_bytes(missing_only=True) == 0,
          "…and the store now owes nothing: this is 'ready'",
          str(weights.total_bytes(missing_only=True)))

    check(not list(dest.parent.glob("*.adopt")),
          "no .adopt temporary is left behind",
          str([p.name for p in dest.parent.glob("*.adopt")]))
    check(not stale.exists(),
          "…and the half-download it replaced is cleared away, not left for "
          "a later run to resume against")

    check(final is not None and final.get("total_bytes") == owed,
          "the state file still reports the total it started with, adopted "
          "or not", str(final))

    check("warm.bin" in said and "nothing downloaded" in said,
          "the adoption says so, naming the file", said.strip()[:200])
    check(str(cached) in said, "…and names where it came from",
          said.strip()[:200])
    check(ledger_says("warm.bin", "nothing downloaded"),
          "…on the machine channel too, not only on stderr")


# ── done-condition 2: a cache entry that hashes wrong is ignored ──────────

def wrong_hash_ignored(weights, home: pathlib.Path, hub: pathlib.Path,
                       state) -> None:
    """The refusal, which is the half that matters.

    Same size, different bytes: a size check cannot tell these apart and
    neither can a path. Only the sha256 can, which is the point — if the
    hash gate were dropped, every assertion in `warm_cache` above would
    still pass and this machine would boot on somebody else's weights.
    """
    print("\n\033[1ma cache entry that hashes wrong is ignored "
          "(T3.4, done-condition 2)\033[0m\n")

    real = kit.body(200 << 10, 23)
    impostor = kit.body(200 << 10, 24)
    check(len(real) == len(impostor) and real != impostor,
          "the impostor is the same size as the real file, to the byte")

    url = kit.hf_url(REPO, SHA, "tamper.bin")
    state.bodies[kit.hf_path(REPO, SHA, "tamper.bin")] = real
    cached = kit.hf_cache_entry(hub, REPO, SHA, "tamper.bin", impostor)
    kit.write_manifest(home, [kit.weight_row("vad", "tamper.bin", real,
                                             url=url)])

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        weights.prefetch()
    said = err.getvalue()

    dest = dest_for("vad", "tamper.bin")
    with dest.open("rb") as f:
        landed = f.read()
    check(landed == real, "the file on disk is the manifest's file")
    check(landed != impostor, "…and emphatically not the cache's")
    check(dest.stat().st_ino != cached.stat().st_ino,
          "nothing was linked out of the cache")

    reqs = state.for_path(kit.hf_path(REPO, SHA, "tamper.bin"))
    check(len(reqs) == 1,
          "the weight was downloaded instead — a refused adoption is not a "
          "refused boot", str(len(reqs)))

    check("ignored, not adopted" in said,
          "the refusal is said out loud", said.strip()[:200])
    check(kit.sha(impostor) in said and kit.sha(real) in said,
          "…naming what it hashed to and what was expected", said.strip()[:200])
    check(ledger_says("tamper.bin", "ignored, not adopted"),
          "…and lands on the machine channel, where it is read back later")

    with cached.open("rb") as f:
        after = f.read()
    check(after == impostor,
          "the cache entry is left exactly as it was — not adopted, and not "
          "repaired either; it is not ours to write to")


def wrong_size_ignored_cheaply(weights, home: pathlib.Path, hub: pathlib.Path,
                               state) -> None:
    """A cache entry of the wrong size is refused without being hashed.

    Hashing a file that is self-evidently the wrong one would stream
    gigabytes to learn what one `stat` already said.
    """
    print("\n\033[1ma cache entry of the wrong size (the cheap refusal)\033[0m\n")

    data = kit.body(150 << 10, 25)
    url = kit.hf_url(REPO, SHA, "short.bin")
    state.bodies[kit.hf_path(REPO, SHA, "short.bin")] = data
    cached = kit.hf_cache_entry(hub, REPO, SHA, "short.bin", data[:-1])
    kit.write_manifest(home, [kit.weight_row("turn", "short.bin", data,
                                             url=url)])

    hashed: list = []
    real_hash = weights._sha256_file
    weights._sha256_file = lambda p: hashed.append(p) or real_hash(p)
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            weights.prefetch()
    finally:
        weights._sha256_file = real_hash
    said = err.getvalue()

    dest = dest_for("turn", "short.bin")
    with dest.open("rb") as f:
        landed = f.read()
    check(landed == data, "the weight is downloaded whole")
    check(cached not in hashed,
          "…and the short cache entry was never hashed to find that out",
          str([p.name for p in hashed]))
    check("ignored, not adopted" in said and "short.bin" in said,
          "the size refusal is said out loud too", said.strip()[:200])


# ── the revision a URL names is rarely the directory's name ───────────────

def revision_resolution(weights, home: pathlib.Path, hub: pathlib.Path,
                        state) -> None:
    """`refs/<branch>`, and the sweep when even that is missing."""
    print("\n\033[1mfinding the snapshot a branch name points at\033[0m\n")

    byref = kit.body(80 << 10, 26)
    sweep = kit.body(90 << 10, 27)
    ref_url = kit.hf_url(REPO, "main", "byref.bin")
    sweep_url = kit.hf_url(REPO, "v9", "sweep.bin")
    state.bodies[kit.hf_path(REPO, "main", "byref.bin")] = byref
    state.bodies[kit.hf_path(REPO, "v9", "sweep.bin")] = sweep

    # The URL says `main`; the cache files it under the commit, and writes
    # `refs/main` to say which commit that was.
    kit.hf_cache_entry(hub, REPO, SHA, "byref.bin", byref, ref="main")
    # The URL says `v9`; there is no ref file at all, and the file sits in
    # a snapshot directory nothing points at. The hash is what lets it be
    # found anyway.
    kit.hf_cache_entry(hub, REPO, "f" * 40, "sweep.bin", sweep)

    kit.write_manifest(home, [
        kit.weight_row("embedding", "byref.bin", byref, url=ref_url),
        kit.weight_row("fingerprint", "sweep.bin", sweep, url=sweep_url),
    ])

    with contextlib.redirect_stderr(io.StringIO()):
        weights.prefetch()

    check(len(state.for_path(kit.hf_path(REPO, "main", "byref.bin"))) == 0,
          "a branch name is resolved through refs/<branch> and adopted",
          str(state.for_path(kit.hf_path(REPO, "main", "byref.bin"))))
    check(len(state.for_path(kit.hf_path(REPO, "v9", "sweep.bin"))) == 0,
          "…and a revision nothing points at is found by sweeping snapshots",
          str(state.for_path(kit.hf_path(REPO, "v9", "sweep.bin"))))
    check(dest_for("embedding", "byref.bin").is_file()
          and dest_for("fingerprint", "sweep.bin").is_file(),
          "both land on disk")


# ── done-condition 3: a truncated weight is refused, by name ──────────────

def truncated_refused(weights, home: pathlib.Path, hub: pathlib.Path,
                      state) -> None:
    print("\n\033[1ma weight truncated by one byte (T3.5, done-condition)\033[0m\n")

    data = kit.body(160 << 10, 28)
    url = kit.hf_url(REPO, SHA, "trunc.bin")
    state.bodies[kit.hf_path(REPO, SHA, "trunc.bin")] = data
    kit.write_manifest(home, [kit.weight_row("stt", "trunc.bin", data,
                                             url=url)])

    with contextlib.redirect_stderr(io.StringIO()):
        weights.prefetch()
    dest = dest_for("stt", "trunc.bin")
    check(dest.is_file() and dest.stat().st_size == len(data),
          "the weight fetches clean first")

    try:
        weights.verify_on_disk()
        check(True, "…and verifies clean at the next boot")
    except Exception as e:  # noqa: BLE001
        check(False, "…and verifies clean at the next boot", repr(e))

    # One byte. Not a plausible download failure — a disk quietly losing
    # the end of a file, which is the case that must not turn into a
    # mystery re-download.
    with dest.open("r+b") as f:
        f.truncate(len(data) - 1)

    # A perfectly good copy, right next door, put there *after* the
    # truncation so it is a separate inode. The refusal must still refuse:
    # a file that has gone bad is a thing to say, not a thing to quietly
    # paper over from a cache.
    kit.hf_cache_entry(hub, REPO, SHA, "trunc.bin", data)

    before = len(state.for_path(kit.hf_path(REPO, SHA, "trunc.bin")))
    msg = ""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            weights.prefetch()
        check(False, "the next boot refuses")
    except weights.WeightMismatch as e:
        msg = str(e)
        check(True, "the next boot refuses")
    except Exception as e:  # noqa: BLE001
        check(False, "the next boot refuses", repr(e))

    check("trunc.bin" in msg, "…naming the file", msg[:200])
    check("stt/fx/base/trunc.bin" in msg,
          "…by the path that tells two roles' model.safetensors apart",
          msg[:200])
    check(str(len(data) - 1) in msg and str(len(data)) in msg,
          "…and saying what it measured against what was expected", msg[:200])

    check(isinstance(weights.WeightMismatch("x"), RuntimeError),
          "a refusal is a RuntimeError, so session.py's boot screen already "
          "shows it")

    after = len(state.for_path(kit.hf_path(REPO, SHA, "trunc.bin")))
    check(after == before,
          "nothing is re-fetched — the refusal is the whole response",
          f"{after - before} request(s)")
    check(dest.is_file() and dest.stat().st_size == len(data) - 1,
          "the bad file is left exactly where it is, for someone to look at",
          str(dest.stat().st_size if dest.exists() else "gone"))
    check(not list(dest.parent.glob("*.part")),
          "…and no download was even started")

    # And the absent case: a first run has no files at all, which is not a
    # mismatch. If it were, nothing could ever boot cold.
    dest.unlink()
    try:
        weights.verify_on_disk()
        check(True, "a weight that is simply absent is not a mismatch")
    except Exception as e:  # noqa: BLE001
        check(False, "a weight that is simply absent is not a mismatch",
              repr(e))


# ── re-hash on demand ─────────────────────────────────────────────────────

def verify_on_demand(weights, home: pathlib.Path, state) -> None:
    """The right size and the wrong bytes: invisible until asked for."""
    print("\n\033[1m--verify-weights re-hashes on demand (T3.5)\033[0m\n")

    check(weights._verify_requested() is False,
          "unset, no re-hash is asked for")
    for value, wanted in (("0", False), ("", False), ("no", False),
                          ("1", True), ("yes", True)):
        with env(VORI_VERIFY_WEIGHTS=value):
            check(weights._verify_requested() is wanted,
                  f"VORI_VERIFY_WEIGHTS={value!r} reads as {wanted}",
                  str(weights._verify_requested()))

    data = kit.body(120 << 10, 29)
    url = kit.hf_url(REPO, SHA, "rehash.bin")
    state.bodies[kit.hf_path(REPO, SHA, "rehash.bin")] = data
    kit.write_manifest(home, [kit.weight_row("tts", "rehash.bin", data,
                                             url=url)])

    with contextlib.redirect_stderr(io.StringIO()):
        weights.prefetch()
    dest = dest_for("tts", "rehash.bin")
    check(dest.is_file(), "the weight fetches clean first")

    # Same length, different content — a bit-rotted file that `stat` cannot
    # see. This is the cost of a cheap boot check, stated as a test rather
    # than as a hope.
    rotted = kit.body(len(data), 30)
    with dest.open("wb") as f:
        f.write(rotted)

    w = weights.Weight("tts", len(data))
    before = len(state.for_path(kit.hf_path(REPO, SHA, "rehash.bin")))

    check(weights.present(w) is True,
          "an ordinary boot does not notice: the size still agrees")
    check(weights.total_bytes(missing_only=True) == 0,
          "…so nothing is owed")
    hashed: list = []
    real_hash = weights._sha256_file
    weights._sha256_file = lambda p: hashed.append(p) or real_hash(p)
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            weights.prefetch()
        check(True, "…and the boot passes without raising")
    except Exception as e:  # noqa: BLE001
        check(False, "…and the boot passes without raising", repr(e))
    finally:
        weights._sha256_file = real_hash
    check(hashed == [],
          "…having hashed nothing at all — gigabytes are not re-read every "
          "start", str([p.name for p in hashed]))

    with env(VORI_VERIFY_WEIGHTS="1"):
        check(weights.present(w) is False,
              "asked for the re-hash, the wrong bytes stop counting as present")
        check(weights.total_bytes(missing_only=True) == len(data),
              "…and the file reads as owed",
              str(weights.total_bytes(missing_only=True)))

        msg = ""
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                weights.prefetch()
            check(False, "…and the boot refuses rather than downloading over it")
        except weights.WeightMismatch as e:
            msg = str(e)
            check(True, "…and the boot refuses rather than downloading over it")
        except Exception as e:  # noqa: BLE001
            check(False, "…and the boot refuses rather than downloading over "
                         "it", repr(e))
        check("rehash.bin" in msg, "…naming the file", msg[:200])
        check(kit.sha(rotted) in msg and kit.sha(data) in msg,
              "…and both digests", msg[:200])
        check(len(state.for_path(kit.hf_path(REPO, SHA, "rehash.bin")))
              == before, "…with no request to the server")

        with dest.open("rb") as f:
            still = f.read()
        check(still == rotted, "the bad file is left alone, as ever")

    check(weights.present(w) is True,
          "and out of the block the cheap answer is back — the flag is read "
          "per call, not decided once at import")


# ── the flag that sets the variable ───────────────────────────────────────

def flag_is_wired() -> None:
    """`vori --verify-weights` is what sets `VORI_VERIFY_WEIGHTS`.

    Asserted structurally, over the parsed source of `vori/__main__.py`,
    because the only other way to exercise the hop is to call `main()`,
    which starts a voice session. A rename on either side of the hop turns
    this red, which is the failure worth catching: a flag that parses
    cleanly and reaches nothing.
    """
    print("\n\033[1mthe CLI flag reaches the variable\033[0m\n")

    def literals(path: pathlib.Path) -> list:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        return [n for n in ast.walk(tree) if isinstance(n, ast.Constant)]

    cli = ROOT / "vori" / "__main__.py"
    check(any(n.value == "--verify-weights" for n in literals(cli)),
          "`--verify-weights` is a registered argument")

    tree = ast.parse(cli.read_text(encoding="utf-8"))
    sets = [n for n in ast.walk(tree)
            if isinstance(n, ast.Subscript)
            and isinstance(n.slice, ast.Constant)
            and n.slice.value == "VORI_VERIFY_WEIGHTS"]
    check(bool(sets), "…and VORI_VERIFY_WEIGHTS is assigned from it")

    module = ROOT / "vori" / "inference" / "weights.py"
    check(any(n.value == "VORI_VERIFY_WEIGHTS" for n in literals(module)),
          "…and weights.py is what reads it")


def main() -> int:
    print("\n\033[1ma warm Hugging Face cache, and boot-time verification "
          "(T3.4, T3.5)\033[0m")

    with tempfile.TemporaryDirectory(prefix="vori-weights-cache-") as td:
        home = pathlib.Path(td) / "home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        from vori.inference import weights

        hf_home = pathlib.Path(td) / "hf"
        hub = hf_home / "hub"
        hub.mkdir(parents=True)

        cache_root(weights)

        # HF_HOME rather than HF_HUB_CACHE, so the `/hub` join every real
        # machine goes through is the one under test. The other two are
        # cleared so a cache on the machine running this can never be
        # reached — these tests must not depend on what is in ~/.cache.
        with env(HF_HOME=str(hf_home), HF_HUB_CACHE=None,
                 XDG_CACHE_HOME=None, VORI_VERIFY_WEIGHTS=None):
            check(weights._hf_cache_root() == hub,
                  "the fixture cache is where the lookup will look",
                  str(weights._hf_cache_root()))
            url_shapes(weights)

            with kit.serving({}) as (base, state):
                port = int(base.rsplit(":", 1)[1])
                with kit.loopback_urls(weights, port, host="huggingface.co"):
                    warm_cache(weights, home, hub, state)
                    wrong_hash_ignored(weights, home, hub, state)
                    wrong_size_ignored_cheaply(weights, home, hub, state)
                    revision_resolution(weights, home, hub, state)
                    truncated_refused(weights, home, hub, state)
                    verify_on_demand(weights, home, state)

        flag_is_wired()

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
