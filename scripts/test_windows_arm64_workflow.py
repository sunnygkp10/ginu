#!/usr/bin/env python3
"""Offline checks on .github/workflows/windows-arm64.yml (plan step B8).

Nobody can run the workflow from a laptop, so the properties that must never
regress are pinned here by parsing the YAML: it is dispatch-only, `publish`
defaults to false, the S3 upload is gated on that input, and the build
targets aarch64-pc-windows-msvc. Each assertion is also proven red by
mutating an in-memory copy of the parsed workflow and requiring it to fail.

Run tests:  python3 scripts/test_windows_arm64_workflow.py
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "windows-arm64.yml"
WHEELS = WORKFLOW.with_name("windows-arm64-wheels.yml")
TRIPLE = "aarch64-pc-windows-msvc"


def load(path: Path = WORKFLOW) -> dict:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as boolean True.
    if True in doc and "on" not in doc:
        doc["on"] = doc.pop(True)
    return doc


def steps(doc: dict) -> list[dict]:
    return [s for job in doc["jobs"].values() for s in job["steps"]]


def s3_steps(doc: dict) -> list[dict]:
    return [s for s in steps(doc) if "aws s3" in str(s.get("run", ""))]


def check_dispatch_only(doc: dict) -> None:
    on = doc["on"]
    assert isinstance(on, dict) and set(on) == {"workflow_dispatch"}, f"triggers are {on!r}"


def check_publish_defaults_false(doc: dict) -> None:
    pub = doc["on"]["workflow_dispatch"]["inputs"]["publish"]
    assert pub.get("type") == "boolean", f"publish type is {pub.get('type')!r}"
    assert pub.get("default") is False, f"publish default is {pub.get('default')!r}"


def check_s3_gated(doc: dict) -> None:
    found = s3_steps(doc)
    assert found, "no step runs `aws s3`"
    for s in found:
        cond = str(s.get("if", ""))
        assert "inputs.publish" in cond, f"S3 step {s.get('name')!r} is not gated on inputs.publish: {cond!r}"
        assert "aws_present" in cond, f"S3 step {s.get('name')!r} is not gated on the secrets check: {cond!r}"
    check = next((s for s in steps(doc) if s.get("id") == "aws_present"), None)
    assert check is not None, "no step checks that the AWS secrets exist"
    assert "secrets.AWS_ACCESS_KEY_ID" in str(check.get("env")), "secrets check does not read the AWS secrets"


def check_target_triple(doc: dict) -> None:
    assert doc["env"]["TARGET_TRIPLE"] == TRIPLE, f"env TARGET_TRIPLE is {doc['env'].get('TARGET_TRIPLE')!r}"
    tauri = [s for s in steps(doc) if "tauri build" in str(s.get("run", ""))]
    assert tauri, "no `tauri build` step"
    for s in tauri:
        assert f"--target {TRIPLE}" in s["run"], f"tauri build without --target {TRIPLE}"
        assert "--bundles nsis" in s["run"], "tauri build without --bundles nsis"
    for job in doc["jobs"].values():
        assert job["runs-on"] == "windows-11-arm", f"runs-on is {job['runs-on']!r}"


def check_cython_constrained(doc: dict) -> None:
    tree = [s for s in steps(doc) if "runtime_tree.py windows-arm64" in str(s.get("run", ""))]
    assert tree, "no runtime tree step"
    for s in tree:
        run = s["run"]
        assert "cython<3.3" in run, "runtime tree step does not constrain cython below 3.3"
        assert run.index("UV_BUILD_CONSTRAINT") < run.index("runtime_tree.py"), "UV_BUILD_CONSTRAINT is set after the build"


def smoke_run(doc: dict) -> str:
    smoke = next((s for s in steps(doc) if s.get("id") == "smoke"), None)
    assert smoke is not None, "no launch smoke step"
    return str(smoke.get("run", ""))


def check_smoke_serves_window_origin(doc: dict) -> None:
    run = smoke_run(doc)
    for needle in ("127.0.0.1:8765/health", '"vori"', "Origin", "http://tauri.localhost", "http://evil.example"):
        assert needle in run, f"launch smoke does not contain {needle!r}"
    assert "403" in run, "launch smoke never compares against a 403"
    assert run.index("/health") < run.index('Get-WsStatus "http://tauri.localhost"'), "origin check runs before the health poll"


def check_smoke_seeds_agreement_before_launch(doc: dict) -> None:
    run = smoke_run(doc)
    assert "first-run.json" in run, "launch smoke never seeds the accepted agreement"
    assert "accepted_at" in run, "seeded record carries no accepted_at"
    assert "legal.json" in run, "seeded record is not taken from the shipped legal.json"
    assert run.index("first-run.json") < run.index("Start-Process -FilePath $app"), "agreement is seeded after the app is launched"


def check_smoke_runs_dtls_selftest(doc: dict) -> None:
    run = smoke_run(doc)
    assert "-m vori.remote.selftest" in run, "launch smoke never runs the remote DTLS self-test"
    after = run[run.index("-m vori.remote.selftest"):]
    assert "$LASTEXITCODE -ne 0" in after.split("\n", 2)[1], "the DTLS self-test's exit code is not checked"


CHECKS = (check_dispatch_only, check_publish_defaults_false, check_s3_gated, check_target_triple,
          check_cython_constrained, check_smoke_serves_window_origin,
          check_smoke_seeds_agreement_before_launch, check_smoke_runs_dtls_selftest)


# -- windows-arm64-wheels.yml -------

def wheel_runs(doc: dict) -> str:
    return "\n".join(str(s.get("run", "")) for s in steps(doc))


def check_wheels_openssl_like_upstream(doc: dict) -> None:
    runs = wheel_runs(doc)
    assert "vcpkg" not in runs.lower(), "the wheels workflow still builds OpenSSL with vcpkg"
    assert "VC-WIN64-ARM " in runs + " " and "CLANGASM" not in runs, "OpenSSL is not configured VC-WIN64-ARM"
    assert "OPENSSL_STATIC=1" in runs and "OPENSSL_DIR=" in runs, "cryptography is not pointed at the built OpenSSL"
    assert doc["env"].get("OPENSSL_SHA256"), "the OpenSSL tarball is not hash-pinned"


def check_wheels_dtls_selftest(doc: dict) -> None:
    runs = wheel_runs(doc)
    assert "selftest.py --dtls-only" in runs, "the built cryptography wheel never runs the DTLS self-test"
    assert "openssl_version_text" in runs, "nothing checks the wheel links the OpenSSL this job built"


WHEEL_CHECKS = (check_wheels_openssl_like_upstream, check_wheels_dtls_selftest)


def wheel_mutations(doc: dict) -> dict:
    out = {}
    m = copy.deepcopy(doc)
    for s in steps(m):
        if "VC-WIN64-ARM" in str(s.get("run", "")):
            s["run"] = s["run"].replace("VC-WIN64-ARM", "VC-WIN64-CLANGASM-ARM")
    out[check_wheels_openssl_like_upstream] = m
    m = copy.deepcopy(doc)
    for job in m["jobs"].values():
        job["steps"] = [s for s in job["steps"] if "selftest.py" not in str(s.get("run", ""))]
    out[check_wheels_dtls_selftest] = m
    return out


def mutations(doc: dict) -> dict:
    """check -> a broken copy of `doc` that check must reject."""
    out = {}
    m = copy.deepcopy(doc); m["on"]["push"] = {"branches": ["main"]}
    out[check_dispatch_only] = m
    m = copy.deepcopy(doc); m["on"]["workflow_dispatch"]["inputs"]["publish"]["default"] = True
    out[check_publish_defaults_false] = m
    m = copy.deepcopy(doc)
    for s in s3_steps(m):
        s.pop("if", None)
    out[check_s3_gated] = m
    m = copy.deepcopy(doc)
    for s in steps(m):
        if "tauri build" in str(s.get("run", "")):
            s["run"] = s["run"].replace(f"--target {TRIPLE}", "--target x86_64-pc-windows-msvc")
    out[check_target_triple] = m
    m = copy.deepcopy(doc)
    for s in steps(m):
        if "runtime_tree.py windows-arm64" in str(s.get("run", "")):
            s["run"] = s["run"].replace("cython<3.3", "cython")
    out[check_cython_constrained] = m
    m = copy.deepcopy(doc)
    for s in steps(m):
        if s.get("id") == "smoke":
            s["run"] = s["run"].replace("http://tauri.localhost", "http://localhost")
    out[check_smoke_serves_window_origin] = m
    m = copy.deepcopy(doc)
    for s in steps(m):
        if s.get("id") == "smoke":
            s["run"] = s["run"].replace("first-run.json", "first-run.seed")
    out[check_smoke_seeds_agreement_before_launch] = m
    m = copy.deepcopy(doc)
    for s in steps(m):
        if s.get("id") == "smoke":
            s["run"] = s["run"].replace("-m vori.remote.selftest", "-c pass")
    out[check_smoke_runs_dtls_selftest] = m
    return out


def main() -> int:
    failed = 0
    for doc, checks, muts in ((load(), CHECKS, mutations),
                              (load(WHEELS), WHEEL_CHECKS, wheel_mutations)):
        for check in checks:
            try:
                check(doc)
                print(f"  ok  {check.__name__}")
            except AssertionError as exc:
                failed += 1
                print(f"  FAIL  {check.__name__}: {exc}")
        for check, broken in muts(doc).items():
            try:
                check(broken)
            except AssertionError:
                print(f"  ok  {check.__name__} goes red on a mutated workflow")
            else:
                failed += 1
                print(f"  FAIL  {check.__name__} accepted a mutated workflow")
    print(f"{failed} failed" if failed else "all passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
