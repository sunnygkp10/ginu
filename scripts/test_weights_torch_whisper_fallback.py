#!/usr/bin/env python3
"""The torch_whisper built-in weight fallback (B2).

    python scripts/test_weights_torch_whisper_fallback.py
`stt_torch_whisper.py` (B2) reads
its weights from `~/.vori/models/stt/torch_whisper/small/`, the same way
`stt_ct2.py` reads its own tier directories — and needs the same fallback
`test_weights_ct2_fallback.py` proves ct2 needed: a machine whose release
manifest is not built yet (T5.2) must still be able to fetch something, or
`Ears.load()` crashes the same way the ct2 bug did.

This file proves, in order:

  1. the fallback is invisible unless asked for, same as ct2's;
  2. gated on `transformers` being importable, not on the OS name;
  3. a real manifest entry for the role wins outright over both backends;
  4. **the two-backends-one-role case B2 introduced**: on a machine where
     both `faster_whisper` and `transformers` are importable, `stt`'s
     fallback is ct2's files, whole, and none of torch_whisper's — never a
     mix of the two, and never ct2 missing three of its four files because
     torch_whisper's first file claimed the role first;
  5. end to end: `prefetch(include_fallback=True)` against a loopback
     stand-in for huggingface.co puts real bytes at the exact path
     `stt_torch_whisper.available()` checks, and `available()` stops
     refusing.

Nothing here touches the real network — `weights_testkit.loopback_urls`
rewrites `https://huggingface.co/...` onto a loopback server, the same way
`test_weights_ct2_fallback.py` does.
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
def _present(*, faster_whisper: bool = False, transformers: bool):
    """Stand in for `find_spec` on the two packages `stt`'s fallback rows
    are gated on, without either needing to be really (un)installed."""
    real = importlib.util.find_spec

    def fake(name, *a, **kw):
        if name == "faster_whisper":
            return object() if faster_whisper else None
        if name == "transformers":
            return object() if transformers else None
        return real(name, *a, **kw)

    with mock.patch("importlib.util.find_spec", side_effect=fake):
        yield


def no_fallback_by_default(weights) -> None:
    print("\n\033[1mthe fallback is invisible unless asked for\033[0m\n")
    with _present(transformers=True):
        check(weights.rows() == [],
              "rows() ignores the fallback with no manifest at all")
        check(weights.total_bytes(missing_only=True) == 0,
              "…and total_bytes() reports nothing owed")


def gated_on_transformers(weights) -> None:
    print("\n\033[1mgated on transformers, not on the OS name\033[0m\n")
    with _present(transformers=False):
        check(weights._torch_whisper_builtin_weights() == [],
              "no transformers importable -> no fallback rows")
    with _present(transformers=True):
        rows = weights._torch_whisper_builtin_weights()
        check(len(rows) > 0, "transformers importable -> fallback rows exist")
        check(all(r["role"] == "stt" and r["backend"] == "torch_whisper"
                  and r["tier"] == "small" for r in rows),
              "…all of them role=stt, backend=torch_whisper, tier=small",
              str(rows))


def real_manifest_wins(weights, home: pathlib.Path) -> None:
    print("\n\033[1ma real manifest row for the role wins outright over "
          "both backends\033[0m\n")
    real_row = kit.weight_row("stt", "real.bin", b"x", backend="whatever-t5.2-ships")
    kit.write_manifest(home, [real_row])
    with _present(faster_whisper=True, transformers=True):
        rows = weights.rows(include_fallback=True)
    check(len(rows) == 1 and rows[0].role == "stt",
          "exactly the manifest's own stt row is reported, "
          "neither builtin backend's", str(rows))
    kit.write_manifest(home, [])  # reset for the next section


def one_backend_wins_the_role_whole(weights) -> None:
    print("\n\033[1mtwo backends, one role: the winner's files are "
          "whole, the loser's are entirely absent\033[0m\n")
    with _present(faster_whisper=True, transformers=True):
        rows = weights._resolved_weights(include_fallback=True)
    backends = {r["backend"] for r in rows}
    check(backends == {"ct2"},
          "ct2 wins the tie (it is listed first, and it is the real pick "
          "everywhere it has a wheel) — torch_whisper contributes nothing",
          str(backends))
    with _present(faster_whisper=True, transformers=True):
        ct2_only = weights._ct2_builtin_weights()
    check(len(rows) == len(ct2_only),
          "…and it is ALL of ct2's files, not just the first one",
          f"{len(rows)} != {len(ct2_only)}")

    with _present(faster_whisper=False, transformers=True):
        rows = weights._resolved_weights(include_fallback=True)
    backends = {r["backend"] for r in rows}
    check(backends == {"torch_whisper"},
          "without ct2 in the picture, torch_whisper's files fill the gap "
          "whole", str(backends))
    check(len(rows) == len(weights._torch_whisper_builtin_weights()),
          "…all eleven of them, not a subset")


def end_to_end_fetch_and_available(weights, home: pathlib.Path) -> None:
    """The same shape as `test_weights_ct2_fallback.py`'s: prefetch fills
    exactly what `stt_torch_whisper.available()` checks."""
    print("\n\033[1mend to end: prefetch fills exactly what "
          "available() checks\033[0m\n")
    from vori.inference.backends import stt_torch_whisper

    with _present(faster_whisper=False, transformers=True):
        check(stt_torch_whisper.available(None).ok is False,
              "before any fetch, torch_whisper refuses")
        check(stt_torch_whisper.available(None).reason ==
              "weights not fetched",
              "…naming the same reason ct2 does for the same cause")

        files = {name: kit.body(200 + i, seed=i)
                 for i, (name, _size, _sha) in
                 enumerate(weights._TORCH_WHISPER_FILES)}
        fake_files = {
            name: (len(data), kit.sha(data))
            for name, data in files.items()
        }
        bodies = {
            kit.hf_path(weights._TORCH_WHISPER_HF_REPO, "main", name): data
            for name, data in files.items()
        }

        with mock.patch.object(
            weights, "_TORCH_WHISPER_FILES",
            tuple((name, size, sha) for name, (size, sha) in fake_files.items())
        ):
            with kit.serving(bodies) as (base, _state):
                port = int(base.rsplit(":", 1)[1])
                with kit.loopback_urls(weights, port, host="huggingface.co"):
                    weights.prefetch(include_fallback=True)

            state = weights.read_state()
            check(state is not None and state.get("stage") == "ready",
                  "the fake fetch finished 'ready'", str(state))

            target = stt_torch_whisper._model_dir()
            check(target.is_dir() and len(list(target.iterdir())) == len(files),
                  "every fallback file landed under "
                  "stt/torch_whisper/small/, the exact directory "
                  "available() checks")

            avail = stt_torch_whisper.available(None)
            check(avail.ok is True,
                  "available() no longer refuses", str(avail))


def main() -> int:
    print("\n\033[1mthe torch_whisper built-in weight fallback (B2)\033[0m")

    with tempfile.TemporaryDirectory(prefix="vori-weights-torchwhisper-fallback-") as td:
        import os
        home = pathlib.Path(td) / "home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        from vori.inference import weights

        no_fallback_by_default(weights)
        gated_on_transformers(weights)
        real_manifest_wins(weights, home)
        one_backend_wins_the_role_whole(weights)
        end_to_end_fetch_and_available(weights, home)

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
