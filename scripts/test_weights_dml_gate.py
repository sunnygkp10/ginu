#!/usr/bin/env python3
"""The GPU speech weights row, and its gate. Windows GPU build tasks W11.

    python scripts/test_weights_dml_gate.py

`whisper_dml`'s five files (1.6 GB) are offered only when this is a Windows
target, a DirectX 12 adapter has passed the stage-1 probe, and the CPU
candidate's files are already on disk (D6, F8). This proves each half of
that gate refuses, that the rows are pinned, that no other target owes a
byte of them, and end to end that a loopback prefetch puts the bytes where
`stt_whisper_dml.available()` looks.

Nothing touches the real network: `weights_testkit.loopback_urls` rewrites
huggingface.co onto a loopback server. The probe child is a fake script.
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import re
import sys
import tempfile
import textwrap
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
def on_target(target: str, *, faster_whisper: bool = True):
    from vori import capability

    real = importlib.util.find_spec

    def fake(name, *a, **kw):
        if name == "faster_whisper":
            return object() if faster_whisper else None
        if name == "transformers":
            return None
        return real(name, *a, **kw)

    with mock.patch.object(capability, "target_key", lambda *a, **k: target), \
            mock.patch("importlib.util.find_spec", side_effect=fake):
        yield


def stage1(ok: bool | None) -> None:
    from vori.inference.backends import _accel

    key = _accel.cache_key("dml", "device")
    if ok is None:
        return
    _accel.record(key, _accel.Verdict(ok=ok, stage="dml-device", provider="dml",
                                      why="" if ok else "WARP only",
                                      adapter="Fake GPU", device_id=0))


def put_cpu_files(target: str) -> None:
    if target == "windows-arm64":
        from vori.inference.backends import stt_whisper_onnx as W
        d = W._model_dir(W.resolve_tier())
        d.mkdir(parents=True, exist_ok=True)
        for f in W.FILES:
            (d / f).write_bytes(b"x")
    else:
        from vori.inference.backends import stt_ct2
        d = stt_ct2._model_dir(stt_ct2._resolve_tier())
        d.mkdir(parents=True, exist_ok=True)
        (d / "model.bin").write_bytes(b"x")


def fresh(home_root: pathlib.Path, name: str) -> pathlib.Path:
    home = home_root / name
    home.mkdir()
    os.environ["VORI_HOME"] = str(home)
    return home


def main() -> int:
    print("\n\033[1mwhisper_dml's weights row and its gate (W11)\033[0m")
    with tempfile.TemporaryDirectory(prefix="vori-weights-dml-") as td:
        root = pathlib.Path(td)
        fresh(root, "first")
        from vori.inference import weights
        from vori.inference.backends import _accel, stt_whisper_dml

        def dml_rows():
            return [r for r in weights._builtin_weights()
                    if r["backend"] == "whisper_dml"]

        print("\n\033[1mthe gate\033[0m\n")
        for name, verdict in (("no verdict", None), ("failed verdict", False)):
            fresh(root, name.replace(" ", "-"))
            with on_target("windows-x64"):
                put_cpu_files("windows-x64")
                stage1(verdict)
                check(dml_rows() == [], f"{name}, CPU files present -> no row")

        fresh(root, "no-cpu-files")
        with on_target("windows-x64"):
            stage1(True)
            rows = weights._resolved_weights(include_fallback=True)
            check(dml_rows() == [], "ok verdict but no CPU files -> no row (F8)")
            check({r["backend"] for r in rows} == {"ct2"},
                  "...and ct2's rows claim stt, so a fresh install gets ears "
                  "first", str({r["backend"] for r in rows}))

        fresh(root, "all-three")
        with on_target("windows-x64"):
            put_cpu_files("windows-x64")
            stage1(True)
            rows = dml_rows()
            check(len(rows) == 5, "ok verdict and CPU files -> the five rows",
                  str(len(rows)))
            rev = weights._WHISPER_DML_HF[1]
            check(re.fullmatch(r"[0-9a-f]{40}", rev) is not None
                  and all(f"/resolve/{rev}/" in r["url"] for r in rows),
                  "...each pinned to a 40-character commit, never 'main'")
            check(all(re.fullmatch(r"[0-9a-f]{64}", r["sha256"])
                      and isinstance(r["size"], int) and r["size"] > 0
                      for r in rows), "...each with a 64-char sha256 and a size")
            check({r["url"].rsplit("/", 1)[1] for r in rows}
                  == set(stt_whisper_dml.FILES),
                  "...and their names are exactly the backend's FILES")
            check(all((r["role"], r["tier"]) == ("stt", "turbo") for r in rows),
                  "...stored as stt/whisper_dml/turbo")
            resolved = weights._resolved_weights(include_fallback=True)
            check({r["backend"] for r in resolved if r["role"] == "stt"}
                  == {"whisper_dml"},
                  "_resolved_weights: whisper_dml claims stt",
                  str({r["backend"] for r in resolved}))

        fresh(root, "arm64")
        with on_target("windows-arm64", faster_whisper=False):
            stage1(True)
            check(dml_rows() == [], "arm64, whisper_onnx's files missing -> no row")
            put_cpu_files("windows-arm64")
            check(len(dml_rows()) == 5,
                  "arm64 with whisper_onnx's files on disk -> the five rows")

        print("\n\033[1mno other target owes these bytes\033[0m\n")
        for target in ("darwin-arm64", "linux-x64", "linux-arm64"):
            fresh(root, target)
            with on_target(target):
                put_cpu_files(target)
                stage1(True)            # even a stray ok verdict on disk
                check(dml_rows() == [], f"{target}: no whisper_dml row")

        print("\n\033[1mthe model identity keys stage 2\033[0m\n")
        mid = weights.whisper_dml_model_id()
        check(mid == weights.whisper_dml_model_id() and mid.startswith(
            weights._WHISPER_DML_HF[1][:12]), "stable, and names the commit", mid)
        changed = tuple((n, s, "0" * 64) if n.endswith("encoder_model_fp16.onnx")
                        else (n, s, h) for n, s, h in weights._WHISPER_DML_FILES)
        with mock.patch.object(weights, "_WHISPER_DML_FILES", changed):
            check(weights.whisper_dml_model_id() != mid,
                  "a different file hash is a different model id")
        check(_accel.PROVIDERS["dml"].decode_model() == mid,
              "_accel's dml provider keys its decode stage by it")

        print("\n\033[1mend to end: prefetch fills what available() checks\033[0m\n")
        fresh(root, "e2e")
        fake = pathlib.Path(td) / "probe.py"
        fake.write_text(textwrap.dedent('''\
            import json
            print(json.dumps({"ok": True, "why": "", "adapter": "Fake GPU",
                              "device_id": 0}))
            '''))
        _accel._PROBE_ARGV = [sys.executable, str(fake)]
        from vori.inference import roles
        win = roles.Hardware(os="windows", arch="x64", cpu_cores=8,
                             gpu=roles.GPU_NONE)
        with on_target("windows-x64"):
            put_cpu_files("windows-x64")
            before = stt_whisper_dml.available(win)
            check((before.ok, before.reason) == (False, roles.WEIGHTS_NOT_FETCHED),
                  "before the fetch: weights not fetched", str(before))
            files = {name: kit.body(300 + i, seed=i)
                     for i, (name, _s, _h) in enumerate(weights._WHISPER_DML_FILES)}
            pinned = tuple((n, len(b), kit.sha(b)) for n, b in files.items())
            repo, rev = weights._WHISPER_DML_HF
            bodies = {kit.hf_path(repo, rev, n): b for n, b in files.items()}
            with mock.patch.object(weights, "_WHISPER_DML_FILES", pinned):
                with kit.serving(bodies) as (base, _state):
                    port = int(base.rsplit(":", 1)[1])
                    with kit.loopback_urls(weights, port, host="huggingface.co"):
                        weights.prefetch(include_fallback=True)
                state = weights.read_state()
                check(state is not None and state.get("stage") == "ready",
                      "the loopback fetch finished 'ready'", str(state))
                check(stt_whisper_dml.has_files(),
                      "every file landed in stt/whisper_dml/turbo/, the "
                      "directory available() checks")
                spawned = _accel.spawns
                after = stt_whisper_dml.available(win)
                check(after.ok and _accel.spawns - spawned == 1,
                      "available() moves on from 'weights not fetched' to the "
                      "stage-2 probe (one child) and says yes",
                      f"{after} spawns={_accel.spawns - spawned}")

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
