"""Run every scripts/test_*.py and report pass/fail/skip in one table.

The suite convention here is standalone scripts exiting non-zero on failure.
Some need hardware (earphones, a live mic) or model downloads; those are
listed in SKIP with the reason, so this runner is the offline subset — the
set every state/* task must keep green.

    python scripts/run_offline_tests.py            # run all offline tests
    python scripts/run_offline_tests.py --json out.json   # machine-readable
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from tmux_testkit import sweep as sweep_tmux, tmux_available  # noqa: E402

# Interactive or hardware-bound — not part of the offline gate.
SKIP = {
    "test_barge_in.py": "interactive — needs earphones and a live mic",
    "test_aec.py": "hardware — plays a real chime and measures the room; "
                   "verdict depends on ambient noise, run it deliberately",
    "test_switch.py": "live — two real Claude turns through a signed-in CLI "
                      "(its own docstring: costs two CLI startups and two "
                      "turns); it only ever passed where the CLI was real",
    "test_wall_replay.py": "needs this machine's real ~/.vori/turn-log.jsonl, "
                           "which the sandboxed VORI_HOME below deliberately "
                           "hides; run it directly",
}

# These five start a REAL tmux server at module scope, via
# tmux_testkit.private_socket() (each has its own `SOCK = private_socket()`
# a few lines under its imports) — genuinely cannot run without a tmux
# binary. Most commonly true on Windows, which has none at all; the same
# check also covers a POSIX box that never installed one. A static SKIP
# entry would be wrong here — these five run, unskipped, wherever tmux
# actually exists (every Mac and Linux CI box today), so the carve-out is
# conditional on `tmux_available()`, checked once, not hard-coded to a
# platform name.
if not tmux_available():
    _TMUX_SKIP_WHY = "starts a real tmux server via tmux_testkit.private_socket(); no tmux binary on PATH"
    for _name in ("test_shell_manager.py", "test_shell_registry.py",
                  "test_shell_verbs.py", "test_tmux.py", "test_tmux_leak.py"):
        SKIP[_name] = _TMUX_SKIP_WHY

TIMEOUT_S = 300

# Tests that need a real stt/ct2 model on disk. The sandboxed VORI_HOME below
# starts empty, which hides weights from them. When VORI_OFFLINE_WEIGHTS names a
# VORI_HOME-shaped directory (models/ tree + local.json, as
# scripts/ci_stt_weights.py leaves it), exactly these tests get it mirrored
# into their sandbox. Unset -- every dev machine -- changes nothing. Not
# seeded for the rest: tests that assert "no weights fetched" must keep
# seeing an empty home.
NEEDS_STT_WEIGHTS = {
    "test_wake_prompt.py", "test_stt_ct2.py", "test_transport_seam.py",
    "test_asr_budget.py", "test_inference_backends.py", "test_remote_audio.py",
}


def seed_weights(src: pathlib.Path, home: pathlib.Path) -> None:
    """Mirror `src`'s models tree into `home` as real directories holding
    symlinks to the files, and copy local.json (the persisted tier). Files
    are linked, not copied: model.bin is ~480 MB and six tests want it."""
    for f in (src / "models").rglob("*"):
        if f.is_file():
            dest = home / "models" / f.relative_to(src / "models")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(f)
    if (src / "local.json").is_file():
        shutil.copyfile(src / "local.json", home / "local.json")


def _stub_claude_dir(root: pathlib.Path) -> str | None:
    """A directory holding a stand-in `claude`, or None when a real one exists.

    A spawn is refused outright when the `claude` CLI is not installed
    (`workers.py`, "nothing to run the task with"), and some thirty tests spawn
    a worker through a fake bridge and so reach that gate. They passed on every
    developer machine only because Claude Code happened to be installed there
    -- on a bare Linux runner the same tests failed for a reason that has
    nothing to do with what they assert. The suite is the offline subset: it
    must not depend on the host's CLI install, or on being signed in to it.

    The stand-in answers the two probes `cli_discovery` makes (`--version`,
    `auth status`) and nothing else; any other call exits non-zero, so a test
    that tried to really *run* it would fail loudly rather than pass on a
    pretend answer. A machine with a real `claude` on PATH is left alone."""
    if shutil.which("claude"):
        return None
    bindir = root / "stub-bin"
    bindir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        (bindir / "claude.cmd").write_text(
            "@echo off\r\n"
            'if "%1"=="--version" (echo 0.0.0 offline-suite stub& exit /b 0)\r\n'
            'if "%1"=="auth" (echo {"loggedIn": true}& exit /b 0)\r\n'
            "exit /b 2\r\n")
    else:
        stub = bindir / "claude"
        stub.write_text(
            "#!/bin/sh\n"
            'case "$1" in\n'
            "  --version) echo '0.0.0 offline-suite stub'; exit 0;;\n"
            "  auth) echo '{\"loggedIn\": true}'; exit 0;;\n"
            "esac\n"
            "exit 2\n")
        stub.chmod(0o755)
    return str(bindir)


def utf8_env(env: dict) -> dict:
    """`env` with Python's stdio pinned to UTF-8.

    The suite's tests print check marks, arrows and box drawing. On a Windows
    runner a child's stdout is a pipe, so Python encodes it in the ANSI code
    page (cp1252) and every such `print` raises UnicodeEncodeError: nearly
    every test on platform-ci's Windows job died of it before it reached its
    own assertions. Reading the pipe back must agree, hence `encoding=` on
    the `subprocess.run` below."""
    return dict(env, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass          # not a text stream we can reconfigure
    out_json = None
    if "--json" in sys.argv:
        out_json = sys.argv[sys.argv.index("--json") + 1]
    tests = sorted((ROOT / "scripts").glob("test_*.py"))
    # check_seam_imports.py isn't named test_*, so the glob above misses it;
    # add it explicitly. It runs baselined against
    # scripts/seam_import_baseline.txt — it fails the gate only on a
    # violation NOT in that file, or on a baseline row whose violation is
    # gone (a fix landed and the row wasn't deleted). See the checker's
    # module docstring for the baseline's rules.
    tests = sorted(tests + [ROOT / "scripts" / "check_seam_imports.py"])
    # `--only a.py b.py` re-runs just those files, inside the same sandbox as
    # the full run -- so a red file can be re-run on its own without losing
    # the VORI_HOME, stub claude and weights mirroring it failed under.
    if "--only" in sys.argv:
        wanted = {a for a in sys.argv[sys.argv.index("--only") + 1:]
                  if not a.startswith("--")}
        tests = [t for t in tests if t.name in wanted]
    # Five of these start a real tmux server, which daemonises and outlives
    # anything that kills the runner. Sweeping at both ends means wreckage
    # from a run that died badly is reclaimed by the next one instead of
    # spinning `yes` at 100% of a core for eighteen hours
    # (scripts/tmux_testkit.py). Only `vori-test-*` sockets are ever touched.
    # A no-op, loudly, where there is no tmux to sweep after (Windows today).
    sweep_tmux(verbose=True)
    # Every durable path in the package resolves through VORI_HOME
    # (vori/storage/paths.py) — set it once here, to a scratch root outside
    # ~/.vori, so the offline suite can never read or write the real store.
    # A fresh subdirectory per test: one test's leftovers must not become
    # another test's fixture.
    home_root = pathlib.Path(tempfile.mkdtemp(prefix="vori-offline-tests-"))
    results = []
    stub_dir = _stub_claude_dir(home_root)
    try:
        for t in tests:
            if t.name in SKIP:
                results.append({"test": t.name, "status": "skip", "why": SKIP[t.name]})
                print(f"  skip  {t.name}  ({SKIP[t.name]})")
                continue
            test_home = home_root / t.stem
            test_home.mkdir(parents=True, exist_ok=True)
            if t.name in NEEDS_STT_WEIGHTS and os.environ.get("VORI_OFFLINE_WEIGHTS"):
                seed_weights(pathlib.Path(os.environ["VORI_OFFLINE_WEIGHTS"]),
                             test_home)
            # The trigger beat is off across the suite. `Session._work_start`
            # starts it at boot now (`vori/extensions/boot.py`), and several
            # tests boot a session — a background thread firing user
            # triggers on a clock is not something a test should have to
            # think about. The two tests that are ABOUT the engine set
            # `CFG.TRIGGERS` themselves, in-process, which wins over this.
            # M3: several fake bag-of-words encoders
            # bucket tokens with builtin hash(), which is randomised per
            # process. Pinning the seed does not fix that — it makes a red
            # run reproducible and a green run stable, now that the encoders
            # themselves are seed-stable (crc32, not hash()).
            env = dict(os.environ, VORI_HOME=str(test_home), VORI_TRIGGERS="0",
                       VORI_STATS="0", PYTHONHASHSEED="0")
            # VORI_HOME does not redirect vendor projections. A real boot
            # reconciles Claude's MCP config and skills, so leaving these
            # at their defaults imports personal integrations into fixtures
            # and starts real background probes (including during cleanup).
            # Tests of the adapters may still supply their own fixtures.
            for key, relative in {
                "VORI_CLAUDE_SKILLS": "claude/skills",
                "VORI_CLAUDE_JSON": "claude/config.json",
                "VORI_CLAUDE_DESKTOP_CONFIG": "claude/desktop.json",
                "VORI_CURSOR_MCP_CONFIG": "cursor/mcp.json",
                "VORI_WINDSURF_MCP_CONFIG": "windsurf/mcp.json",
                "VORI_WORKDIR_MCP_JSON": "workdir/mcp.json",
            }.items():
                env[key] = str(test_home / relative)
            # WF-15's marker is inherited, and it is a LIE about a test
            # process: a worker running this suite passes `VORI_WORKER=1`
            # down to every child, `workflow_failure.refuse_if_worker` reads
            # it back out, and `test_extensions_workflow_verbs` fails on a
            # refusal that has nothing to do with the code under test. That
            # is a false red only ever seen from inside a task — which is
            # where background tasks run this from. The suite is not
            # a worker, whoever started it.
            env.pop("VORI_WORKER", None)
            # ...and so is the lane label: taskctl stamps `parent_lane` onto
            # a spawn when it is set, which a worker running this suite would
            # otherwise hand to test_stream_flag, test_workers and
            # test_attention as an unexpected field.
            env.pop("VORI_LANE", None)
            env = utf8_env(env)
            if stub_dir:
                env["PATH"] = stub_dir + os.pathsep + env.get("PATH", "")
            start = time.monotonic()
            try:
                proc = subprocess.run(
                    [sys.executable, str(t)],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    encoding="utf-8", errors="replace",
                    timeout=TIMEOUT_S,
                )
                took = time.monotonic() - start
                status = "pass" if proc.returncode == 0 else "FAIL"
                results.append({
                    "test": t.name, "status": status, "seconds": round(took, 1),
                    "tail": proc.stdout[-2000:] + proc.stderr[-2000:] if status == "FAIL" else "",
                })
                print(f"  {status:4}  {t.name}  ({took:.1f}s)")
                if status == "FAIL":
                    # A failure that vanishes on re-run is only diagnosable
                    # from what it printed the one time it failed.
                    for line in results[-1]["tail"].splitlines()[-40:]:
                        print(f"        | {line}")
            except subprocess.TimeoutExpired as e:
                # A timeout is the failure that most needs its output — and
                # used to be the one that recorded none. `capture_output`
                # still fills the exception with whatever the process wrote
                # before it was killed.
                out = (e.stdout or "") if isinstance(e.stdout, str) else \
                    (e.stdout or b"").decode(errors="replace")
                err = (e.stderr or "") if isinstance(e.stderr, str) else \
                    (e.stderr or b"").decode(errors="replace")
                results.append({
                    "test": t.name, "status": "TIMEOUT", "seconds": TIMEOUT_S,
                    "tail": out[-2000:] + err[-2000:],
                })
                print(f"  TIMEOUT  {t.name}")
    finally:
        shutil.rmtree(home_root, ignore_errors=True)
    sweep_tmux(verbose=True)
    fails = [r for r in results if r["status"] in ("FAIL", "TIMEOUT")]
    print(f"\n{len([r for r in results if r['status'] == 'pass'])} passed, "
          f"{len(fails)} failed, {len([r for r in results if r['status'] == 'skip'])} skipped")
    if out_json:
        pathlib.Path(out_json).write_text(json.dumps(results, indent=1))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
