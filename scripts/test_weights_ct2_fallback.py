#!/usr/bin/env python3
"""The ct2 built-in weight fallback (sttfetch bugfix).

    python scripts/test_weights_ct2_fallback.py

A real Windows install (CodeBuild 7268544d) crashed in startup:
`Ears.load()` -> `capability.require()` raised `CapabilityAbsent` for
`stt: ct2 — weights not fetched`, because nothing on a non-Mac machine
ever put those weights on disk — the release manifest that was supposed
to list them (T5.2) is not built yet, so `weights._manifest()` always
answers `{}`. The onboarding "vori will download about 0 MB" line was the
same bug seen from the estimate side: `total_bytes()` summed an empty
list.

`weights._builtin_weights()` is the fix: a hand-resolved fallback for
`stt`/`ct2`'s two tiers, folded in by `_resolved_weights()` only when a
caller passes `include_fallback=True` — the real prefetch `session.py`
runs, never the bare module a unit test calls directly. This file proves,
in order:

  1. the fallback is invisible unless asked for (the property every
     existing `test_weights_*.py` file already leans on by not asking);
  2. a real manifest entry for the role wins outright, unconditionally;
  3. gated on `faster_whisper` being importable, not on the OS name;
  4. tier-aware, agreeing with `stt_ct2._resolve_tier()`'s own default;
  5. end to end: `prefetch(include_fallback=True)` against a loopback
     stand-in for huggingface.co puts real bytes at the exact path
     `stt_ct2.available()` checks, and `available()` stops refusing.

Nothing here touches the real network — `weights_testkit.loopback_urls`
rewrites `https://huggingface.co/...` onto a loopback server, the same way
`test_weights_cache.py` proves its Hugging-Face-cache-adoption claims.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile
from contextlib import contextmanager
from unittest import mock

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


@contextmanager
def _faster_whisper_present(present: bool):
    """Stand in for `find_spec("faster_whisper")` without needing the real
    package installed — Mac dev machines never have it
    (`pyproject.toml`'s `sys_platform != 'darwin'` marker), which would
    otherwise make every fallback-gated assertion below vacuous on this
    very machine.

    `transformers` is forced absent for the same call, unconditionally:
    this file is about ct2's fallback specifically, and B2 gave `stt` a
    second builtin backend (`torch_whisper`, gated on `transformers`) that
    this Mac actually has installed. Without pinning it off here, every
    assertion below that a fallback row is ct2's — or that there is
    exactly one manifest row, or exactly one tier value — would be false
    on this very machine the moment `transformers` answered `find_spec`
    for real. `test_weights_torch_whisper_fallback.py` is where the two
    backends sharing one role is actually exercised.
    """
    real = importlib.util.find_spec

    def fake(name, *a, **kw):
        if name == "faster_whisper":
            return object() if present else None
        if name == "transformers":
            return None
        return real(name, *a, **kw)

    with mock.patch("importlib.util.find_spec", side_effect=fake):
        yield


def no_fallback_by_default(weights) -> None:
    print("\n\033[1mthe fallback is invisible unless asked for\033[0m\n")
    with _faster_whisper_present(True):
        check(weights.rows() == [],
              "rows() ignores the fallback with no manifest at all")
        check(weights.total_bytes(missing_only=True) == 0,
              "…and total_bytes() reports nothing owed")
        check(weights.present(weights.Weight("stt", 0)) is True,
              "…and present() answers True (vacuously — no row to check)")


def real_manifest_wins(weights, home: pathlib.Path) -> None:
    print("\n\033[1ma real manifest row for the role wins outright\033[0m\n")
    real_row = kit.weight_row("stt", "real.bin", b"x", backend="whatever-t5.2-ships")
    kit.write_manifest(home, [real_row])
    with _faster_whisper_present(True):
        rows = weights.rows(include_fallback=True)
    check(len(rows) == 1 and rows[0].role == "stt",
          "exactly the manifest's own stt row is reported",
          str(rows))
    kit.write_manifest(home, [])  # reset for the next section


def gated_on_faster_whisper(weights) -> None:
    print("\n\033[1mgated on faster_whisper, not on the OS name\033[0m\n")
    with _faster_whisper_present(False):
        check(weights._builtin_weights() == [],
              "no faster_whisper importable -> no fallback rows "
              "(this is how Mac clears it too)")
    with _faster_whisper_present(True):
        rows = weights._builtin_weights()
        check(len(rows) > 0, "faster_whisper importable -> fallback rows exist")
        check(all(r["role"] == "stt" and r["backend"] == "ct2" for r in rows),
              "…all of them role=stt, backend=ct2")


def tier_agreement(weights) -> None:
    print("\n\033[1mthe fallback's tier agrees with stt_ct2's own default\033[0m\n")
    from vori.inference import tier as tier_mod

    with _faster_whisper_present(True):
        # A machine that has never measured: stt_ct2._resolve_tier()'s own
        # documented default is TURBO, absent any persisted state.
        check(tier_mod.read() is None, "no tier persisted yet on a fresh home")
        rows = weights._builtin_weights()
        check({r["tier"] for r in rows} == {"turbo"},
              "an unmeasured machine's fallback rows are all 'turbo'",
              str({r["tier"] for r in rows}))

        # A measured, slow CPU pass persists SMALL — decide() picks it for
        # any non-Mac target whose pass exceeds roles.ASR_PASS_CEILING_S.
        tier_mod.run("linux-x64", False, lambda: 999.0, requested=True)
        check(tier_mod.read().tier == tier_mod.SMALL,
              "a slow measured pass persists the small tier")
        rows = weights._builtin_weights()
        check({r["tier"] for r in rows} == {"small"},
              "…and the fallback follows it to 'small'",
              str({r["tier"] for r in rows}))


def end_to_end_fetch_and_available(weights, home: pathlib.Path) -> None:
    """The bug itself: `prefetch(include_fallback=True)` puts real bytes
    where `stt_ct2.available()` looks, so the second no longer refuses."""
    print("\n\033[1mend to end: prefetch fills exactly what "
          "available() checks\033[0m\n")
    from vori.inference import tier as tier_mod
    from vori.inference.backends import stt_ct2

    # Back to the unmeasured (turbo) default for a clean, known tier.
    local_json = home / "local.json"
    if local_json.exists():
        local_json.unlink()
    check(tier_mod.read() is None, "tier reset to unmeasured for this section")

    with _faster_whisper_present(True):
        check(stt_ct2.available(None).ok is False,
              "before any fetch, ct2 refuses — this is the bug's own crash")
        check(stt_ct2.available(None).reason == "weights not fetched",
              "…naming the exact reason session.py saw on the real machine")

        # Real sha256/size pins are what the real repo hashes to (one of
        # them, model.bin, is 1.6 GB); the fixture substitutes its own tiny
        # deterministic bodies; the download/verify machinery under test
        # does not care whose numbers they are, only that they agree with
        # what is served, so `_CT2_FILES` is patched to describe THESE
        # bytes for the duration.
        files = {name: kit.body(200 + i, seed=i)
                 for i, (name, _size, _sha) in
                 enumerate(weights._CT2_FILES["turbo"])}
        fake_files = {
            name: (len(data), kit.sha(data))
            for name, data in files.items()
        }
        bodies = {
            kit.hf_path(weights._CT2_HF_REPO["turbo"], "main", name): data
            for name, data in files.items()
        }

        with mock.patch.dict(weights._CT2_FILES, {
            "turbo": tuple((name, size, sha)
                           for name, (size, sha) in fake_files.items())
        }):
            with kit.serving(bodies) as (base, _state):
                port = int(base.rsplit(":", 1)[1])
                with kit.loopback_urls(weights, port, host="huggingface.co"):
                    weights.prefetch(include_fallback=True)

            state = weights.read_state()
            check(state is not None and state.get("stage") == "ready",
                  "the fake fetch finished 'ready'", str(state))

            target = stt_ct2._model_dir("turbo")
            check(target.is_dir() and len(list(target.iterdir())) == len(files),
                  "every fallback file landed under stt/ct2/turbo/, "
                  "the exact directory available() checks")

            avail = stt_ct2.available(None)
            check(avail.ok is True,
                  "available() no longer refuses — the crash is gone",
                  str(avail))


def default_prefetch_still_fetches_nothing(weights, home: pathlib.Path) -> None:
    """The regression this whole switch exists to prevent: every existing
    `test_weights_*.py` file calls `prefetch()` with no manifest and no
    `include_fallback` — it must still do nothing and touch no network,
    even on a machine where `faster_whisper` "is" importable."""
    print("\n\033[1mprefetch() without include_fallback still does "
          "nothing (existing tests' safety net)\033[0m\n")
    local_json = home / "local.json"
    if local_json.exists():
        local_json.unlink()
    with _faster_whisper_present(True):
        weights.prefetch()  # no include_fallback=True, no serving() at all
        state = weights.read_state()
        check(state == {"files": [], "done_bytes": 0, "total_bytes": 0,
                        "stage": "ready", "error": ""},
              "an ordinary prefetch() call is exactly as before: nothing "
              "owed, nothing fetched, no network opened", str(state))


def main() -> int:
    print("\n\033[1mthe ct2 built-in weight fallback (sttfetch)\033[0m")

    with tempfile.TemporaryDirectory(prefix="vori-weights-ct2-fallback-") as td:
        import os
        home = pathlib.Path(td) / "home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        from vori.inference import weights

        no_fallback_by_default(weights)
        real_manifest_wins(weights, home)
        gated_on_faster_whisper(weights)
        tier_agreement(weights)
        end_to_end_fetch_and_available(weights, home)
        default_prefetch_still_fetches_nothing(weights, home)

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\033[32mall green\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
