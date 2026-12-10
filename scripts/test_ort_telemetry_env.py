#!/usr/bin/env python3
"""ONNX Runtime's telemetry has to be off before it is imported.

Its uploader thread starts with the import and can abort the process at exit;
`disable_telemetry_events()` does not stop it. Importing `vori` sets the
variable, whatever the caller's environment said.

Run:  .venv/bin/python scripts/test_ort_telemetry_env.py
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
failed = 0
for start in (None, "0"):
    if start is not None:
        env["ORT_DISABLE_TELEMETRY"] = start
    out = subprocess.run(
        [sys.executable, "-c",
         "import os, vori; print(os.environ.get('ORT_DISABLE_TELEMETRY'))"],
        cwd=ROOT, env=env, capture_output=True, text=True).stdout.strip()
    ok = out == "1"
    failed += not ok
    print(f"  {'ok  ' if ok else 'FAIL'} importing vori turns telemetry off "
          f"(started as {start!r}, now {out!r})")

sys.exit(1 if failed else 0)
