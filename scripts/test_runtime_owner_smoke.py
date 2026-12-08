#!/usr/bin/env python3
"""L25 — the Linux build proves owner detection is in the tree.

`import vori.owner` passes with the voiceprint model pruned away, so the
runtime smoke step *calls* `vori.owner:smoke_check`, which raises unless the
fingerprint backend answers available. Hermetic: the smoke program runs in a
child interpreter (this checkout's own, not a built tree) once with the model
present and once with `resemblyzer` shadowed by a copy that has no
`pretrained.pt`.

Run:  python3 scripts/test_runtime_owner_smoke.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import runtime_tree as rt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PATH = str(ROOT)


def smoke(extra_path: str | None = None) -> subprocess.CompletedProcess:
    pp = os.pathsep.join(p for p in (extra_path, PATH) if p)
    return subprocess.run([sys.executable, "-c", rt._SMOKE, rt._OWNER_SMOKE],
                          capture_output=True, text=True, cwd=str(ROOT),
                          env={**os.environ, "PYTHONPATH": pp})


def test_both_linux_targets_run_the_owner_smoke():
    for name in ("linux", "linux-arm64"):
        assert rt._OWNER_SMOKE in rt.TARGETS[name].smoke_imports, name
    argv = rt.smoke_argv(rt.TARGETS["linux"], rt.load_pin(rt.TARGETS["linux"]), Path("/r"))
    assert argv[-1] == "vori.owner:smoke_check"
    # the other targets are untouched
    for name in ("darwin", "windows", "windows-arm64"):
        assert rt._OWNER_SMOKE not in rt.TARGETS[name].smoke_imports, name


def test_smoke_passes_where_the_model_is_present():
    spec = subprocess.run([sys.executable, "-c",
                           "import importlib.util as u;s=u.find_spec('resemblyzer');"
                           "import pathlib;print((pathlib.Path(list(s.submodule_search_locations)[0])"
                           "/'pretrained.pt').exists() if s else 'absent')"],
                          capture_output=True, text=True).stdout.strip()
    if spec != "True":
        print(f"      (skipped: this interpreter has no resemblyzer weights: {spec})")
        return
    proc = smoke()
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_smoke_fails_when_the_model_was_pruned():
    """Red proof: a `resemblyzer` with every import intact and no weights."""
    with tempfile.TemporaryDirectory() as td:
        pkg = Path(td) / "resemblyzer"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        proc = smoke(td)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "smoke_check" in proc.stdout and "pretrained.pt" in proc.stdout, proc.stdout


def test_smoke_check_is_cheap_and_raises_a_runtime_error():
    from unittest import mock
    from vori import owner
    with mock.patch.object(owner, "available", lambda: False):
        try:
            owner.smoke_check()
        except RuntimeError as exc:
            assert "owner detection" in str(exc)
        else:
            raise AssertionError("did not raise")
    with mock.patch.object(owner, "available", lambda: True):
        owner.smoke_check()


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {name}")
            except AssertionError as exc:
                failed += 1
                print(f"FAIL  {name}: {exc}")
    sys.exit(1 if failed else 0)
