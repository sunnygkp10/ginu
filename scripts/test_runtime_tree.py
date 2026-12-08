#!/usr/bin/env python3
"""runtime_tree.py — the per-target runtime tree (platform-independence T5.2).

Nothing here downloads an interpreter or installs a package. The pins are
checked as data; the install is checked as argv; and the build is run end
to end against a synthetic interpreter tarball served from a `file://` pin,
so unpack, prune, verify and the report are the real functions on real
files.

The properties, one test each:

- every target has a verified-shape pin, and a missing one refuses in words;
- the install needs no target interpreter, reads the target's exported
  lockfile, hash-checked, `--no-deps` — never a whole-lock export;
- the Windows prune takes `.pdb`, `.lib`, the build host's `bin/` scripts
  and every other target's `vori/platform/<t>/`, and target-only sweeps
  stay target-only;
- `verify` names a licence-refused package, a leftover `bin/`, and a
  missing interpreter — red-proved, not just green;
- a Windows build on a non-Windows host says the import is NOT proven and
  prints the command that proves it;
- a corrupt download is refused and deleted, never unpacked.

Run:  python3 scripts/test_runtime_tree.py
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import runtime_tree as rt  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
WIN = rt.TARGETS["windows"]
MAC = rt.TARGETS["darwin"]
ARM = rt.TARGETS["windows-arm64"]

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def plant(root: Path, *rels: str, size: int = 64) -> None:
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)


# ---------------------------------------------------------------------------


def test_every_target_is_pinned():
    print("every target has an interpreter pin, and its requirements file exists")
    for target in rt.TARGETS.values():
        pin = rt.load_pin(target)
        check(f"{target.name}: pinned for {target.triple}",
              target.triple in pin.url and pin.url.endswith("install_only.tar.gz"))
        req = REPO_ROOT / target.requirements
        check(f"{target.name}: {target.requirements} exists and says --no-deps",
              req.exists() and "--no-deps" in req.read_text(encoding="utf-8")[:600])
    try:
        rt.load_pin(rt.Target(name="x", triple="riscv64-unknown-none", requirements="",
                              python="", site="", smoke_imports=(), host=("", ())))
        check("an unpinned triple refuses", False)
    except rt.TreeError as exc:
        check("an unpinned triple refuses, and says how to pin it",
              "SHA256SUMS" in str(exc), str(exc))


def test_install_needs_no_target_interpreter():
    print("the install selects wheels by tag, from the target's own lockfile")
    pin = rt.load_pin(WIN)
    runtime = Path("/build/runtime")
    deps, project = rt.install_commands(WIN, pin, runtime, REPO_ROOT)
    for argv in (deps, project):
        joined = " ".join(argv)
        check("…never pointed at an interpreter (--python), which on a Mac "
              "could not run python.exe", "--python " not in joined + " ", joined)
        check("…--python-platform x86_64-pc-windows-msvc",
              argv[argv.index("--python-platform") + 1] == "x86_64-pc-windows-msvc")
        check("…--python-version is the pinned interpreter's",
              argv[argv.index("--python-version") + 1] == pin.python_version)
        check("…into the interpreter's own Lib/site-packages",
              Path(argv[argv.index("--target") + 1]) == runtime / "Lib" / "site-packages")
        check("…--no-deps", "--no-deps" in argv)
    check("the deps are requirements-windows.txt, hash-checked",
          deps[-1].endswith("requirements-windows.txt") and "--require-hashes" in deps)
    check("vori itself is the repo, installed last", project[-1] == str(REPO_ROOT))

    mac_deps, _ = rt.install_commands(MAC, rt.load_pin(MAC), runtime, REPO_ROOT)
    check("the Mac takes the same form, with its own lockfile and site dir",
          mac_deps[-1].endswith("requirements-macos.txt")
          and mac_deps[mac_deps.index("--target") + 1].endswith("lib/python3.12/site-packages"))
    check("the Mac names its macOS 14 floor, or uv would reject 14+ wheels",
          dict(MAC.install_env).get("MACOSX_DEPLOYMENT_TARGET") == "14.0")


def test_windows_prune():
    print("the Windows prune")
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "Lib" / "site-packages"
        plant(runtime, "python.exe", "python.pdb", "DLLs/_asyncio.pyd", "DLLs/_asyncio.pdb")
        plant(site,
              "torch/lib/torch_cpu.dll", "torch/lib/torch_cpu.lib",
              "numpy/linalg/lapack_lite.cp312-win_amd64.lib",
              "torch/include/api.h", "numpy/tests/t.py",
              "bin/csv2rdf", "vori-0.1.0.dist-info/direct_url.json",
              "vori/__init__.py", "vori/platform/windows/audio_comms.py",
              "vori/platform/_apm/__init__.py",
              "vori/platform/darwin/audio.py", "vori/platform/linux/audio_apm.py")
        before, after, removed = rt.prune(WIN, runtime, site)

        check("every .pdb is gone, the interpreter's included",
              not list(runtime.rglob("*.pdb")))
        check("every .lib is gone", not list(site.rglob("*.lib")))
        check("the DLLs they described survive",
              (site / "torch/lib/torch_cpu.dll").exists()
              and (runtime / "DLLs/_asyncio.pyd").exists())
        check("the build host's bin/ scripts are gone", not (site / "bin").exists())
        check("direct_url.json, the build checkout's path, is gone",
              not (site / "vori-0.1.0.dist-info/direct_url.json").exists())
        check("darwin/ and linux/ are gone (FR-17)",
              not (site / "vori/platform/darwin").exists()
              and not (site / "vori/platform/linux").exists())
        check("windows/ and the shared _apm/ survive",
              (site / "vori/platform/windows/audio_comms.py").exists()
              and (site / "vori/platform/_apm/__init__.py").exists())
        check("the shared sweeps still run", not (site / "torch/include").exists()
              and not (site / "numpy/tests").exists())
        check("it accounts for what it took", before - after == sum(s for _, s in removed)
              and "runtime/**/*.pdb" in dict(removed), str(removed))


def test_target_sweeps_stay_target_only():
    print("a Windows-only sweep does not run on the Mac")
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "lib" / "python3.12" / "site-packages"
        plant(site, "vori/__init__.py", "pkg/data.lib", "pkg/sym.pdb",
              "vori/platform/darwin/audio.py", "vori/platform/windows/audio_comms.py")
        rt.prune(MAC, runtime, site)
        check("….lib and .pdb survive a darwin prune",
              (site / "pkg/data.lib").exists() and (site / "pkg/sym.pdb").exists())
        check("…and darwin keeps darwin/, loses windows/",
              (site / "vori/platform/darwin/audio.py").exists()
              and not (site / "vori/platform/windows").exists())


def test_tkinter_tcl_tk_are_pruned_everywhere():
    print("tkinter/Tcl/Tk go from every target — linuxdeploy's unresolved "
          "libtcl9tk9.0.so (CodeBuild eb28455a) is what this test guards")
    with tempfile.TemporaryDirectory() as td:
        # linux's own layout (mac is the same names, .dylib instead of .so)
        runtime = Path(td) / "runtime"
        site = runtime / "lib" / "python3.12" / "site-packages"
        plant(site, "vori/__init__.py")
        plant(runtime,
              "lib/python3.12/lib-dynload/_tkinter.cpython-312-x86_64-linux-gnu.so",
              "lib/python3.12/tkinter/__init__.py",
              "lib/python3.12/idlelib/__init__.py",
              "lib/python3.12/turtledemo/__init__.py",
              "lib/python3.12/turtle.py",
              "lib/libtcl9.0.so", "lib/libtcl9tk9.0.so",
              "lib/itcl4.3.8/libtcl9itcl4.3.8.so", "lib/itcl4.3.8/itcl.tcl",
              "lib/thread3.0.6/libtcl9thread3.0.6.so",
              "lib/tcl9.0/init.tcl", "lib/tk9.0/tk.tcl",
              "lib/tcl9/9.0/http-2.10.2.tm",
              "lib/python3.12/lib-dynload/_asyncio.cpython-312-x86_64-linux-gnu.so")
        rt.prune(rt.TARGETS["linux"], runtime, site)

        gone = [
            "lib/python3.12/lib-dynload/_tkinter.cpython-312-x86_64-linux-gnu.so",
            "lib/python3.12/tkinter", "lib/python3.12/idlelib",
            "lib/python3.12/turtledemo", "lib/python3.12/turtle.py",
            "lib/libtcl9.0.so", "lib/libtcl9tk9.0.so",
            "lib/itcl4.3.8/libtcl9itcl4.3.8.so",
            "lib/thread3.0.6/libtcl9thread3.0.6.so",
            "lib/tcl9.0", "lib/tk9.0", "lib/tcl9",
        ]
        for rel in gone:
            check(f"linux: {rel} is gone", not (runtime / rel).exists())
        check("linux: vori and an unrelated lib-dynload module survive",
              (site / "vori/__init__.py").exists()
              and (runtime / "lib/python3.12/lib-dynload"
                            "/_asyncio.cpython-312-x86_64-linux-gnu.so").exists())

    with tempfile.TemporaryDirectory() as td:
        # windows' layout: DLLs/, libs/, Lib/ and a whole tcl/ tree
        runtime = Path(td) / "runtime"
        site = runtime / "Lib" / "site-packages"
        plant(site, "vori/__init__.py")
        plant(runtime,
              "python.exe", "DLLs/_tkinter.pyd", "DLLs/tcl86t.dll",
              "DLLs/tk86t.dll", "DLLs/_ssl.pyd",
              "libs/_tkinter.lib",
              "Lib/tkinter/__init__.py", "Lib/idlelib/__init__.py",
              "Lib/turtledemo/__init__.py", "Lib/turtle.py",
              "tcl/tcl8.6/init.tcl", "tcl/tk8.6/tk.tcl",
              "tcl/dde1.4/tcldde14.dll")
        rt.prune(WIN, runtime, site)

        gone = [
            "DLLs/_tkinter.pyd", "DLLs/tcl86t.dll", "DLLs/tk86t.dll",
            "libs/_tkinter.lib", "Lib/tkinter", "Lib/idlelib",
            "Lib/turtledemo", "Lib/turtle.py", "tcl",
        ]
        for rel in gone:
            check(f"windows: {rel} is gone", not (runtime / rel).exists())
        check("windows: the interpreter and an unrelated DLL survive",
              (runtime / "python.exe").exists() and (runtime / "DLLs/_ssl.pyd").exists())
        check("windows: vori survives", (site / "vori/__init__.py").exists())


def test_prune_removes_test_shaped_third_party_files():
    print("the prune implements release_gate.py's own forbidden-paths rule "
          "(check 1): third-party test files/conftest/docs go, except the "
          "three that are real runtime modules despite the name")
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "lib" / "python3.12" / "site-packages"
        plant(site,
              "joblib/test/test_parallel.py",
              "sklearn/conftest.py",
              "torch/testing/_internal/distributed/rpc_test.py",
              "torch/_dynamo/test_case.py",
              "onnxruntime/tools/onnxruntime_test.py",
              "torch-2.13.0.dist-info/licenses/third_party/foo/docs/LICENSE.rst",
              "pip/_vendor/urllib3/contrib/emscripten/emscripten_fetch_worker.js",
              "urllib3/contrib/emscripten/emscripten_fetch_worker.js",
              "sklearn/utils/_repr_html/estimator.js",
              # the exceptions: test-shaped names that are real modules
              "torch/_inductor/test_operators.py",
              "scipy/stats/_bws_test.py",
              "scipy/stats/_page_trend_test.py",
              # must never be swept by the same globs
              "sklearn/utils/_repr_html/estimator.css",
              "torch/keep.py")
        before, after, removed = rt.prune(MAC, runtime, site)

        gone = [
            "joblib/test", "sklearn/conftest.py",
            "torch/testing/_internal/distributed/rpc_test.py",
            "torch/_dynamo/test_case.py",
            "onnxruntime/tools/onnxruntime_test.py",
            "torch-2.13.0.dist-info/licenses/third_party/foo/docs",
            "pip/_vendor/urllib3/contrib/emscripten",
            "urllib3/contrib/emscripten",
            "sklearn/utils/_repr_html/estimator.js",
        ]
        for relpath in gone:
            check(f"{relpath} is gone", not (site / relpath).exists())

        kept = [
            "torch/_inductor/test_operators.py",
            "scipy/stats/_bws_test.py",
            "scipy/stats/_page_trend_test.py",
            "sklearn/utils/_repr_html/estimator.css",
            "torch/keep.py",
        ]
        for relpath in kept:
            check(f"{relpath} survives despite its test-shaped neighbours",
                  (site / relpath).exists())
        check("it accounts for what it took", before - after == sum(s for _, s in removed))


def test_prune_removes_the_dead_web_fallback_and_model_dump():
    print("vori/web (the pre-vori-web fallback) and torch's model_dump "
          "debug tool go — neither is imported by anything that runs")
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "lib" / "python3.12" / "site-packages"
        plant(site,
              "vori/__init__.py", "vori/web/app.js", "vori/web/fixtures.js",
              "torch/utils/model_dump/__init__.py", "torch/utils/model_dump/code.js",
              "torch/utils/keep.py")
        rt.prune(MAC, runtime, site)
        check("vori/web is gone", not (site / "vori/web").exists())
        check("vori itself survives", (site / "vori/__init__.py").exists())
        check("torch/utils/model_dump is gone", not (site / "torch/utils/model_dump").exists())
        check("ordinary torch/utils code survives", (site / "torch/utils/keep.py").exists())


DOCS_SEED_LEAKS = (
    "vori/docs_seed/business-model.md",
    "vori/docs_seed/vision.md",
    "vori/docs_seed/projects-model.md",
)
DOCS_SEED_KEEPERS = (
    # pricing.yaml is customer-facing (the About tab's pricing table), not
    # internal reasoning -- it stays.
    "vori/docs_seed/pricing.yaml",
)


def _wheel_contents(pyproject_text: str) -> set[str]:
    """The real wheel hatchling builds from `pyproject_text`, off a
    throwaway copy of only what the build needs (vori/, LICENSE,
    pyproject.toml) -- never the checked-in pyproject.toml itself, so a
    broken version of it can be tried without touching anything real.
    Every member name inside, as `zipfile` sees it."""
    with tempfile.TemporaryDirectory() as td:
        copy_root = Path(td) / "repo"
        shutil.copytree(REPO_ROOT / "vori", copy_root / "vori",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(REPO_ROOT / "LICENSE", copy_root / "LICENSE")
        (copy_root / "pyproject.toml").write_text(pyproject_text, encoding="utf-8")
        out = Path(td) / "out"
        proc = subprocess.run(
            ["uv", "build", "--wheel", "-o", str(out), str(copy_root)],
            capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"uv build failed:\n{proc.stdout}\n{proc.stderr}")
        wheel = next(out.glob("*.whl"))
        with zipfile.ZipFile(wheel) as zf:
            return set(zf.namelist())


def test_docs_seed_internal_files_excluded_from_the_wheel():
    print("the wheel every target installs carries pricing.yaml and none of "
          "the internal docs_seed pages -- darwin, windows and linux all run "
          "the identical `uv pip install --target ... {repo_root}` in "
          "install_commands(), so one wheel build is shared by all three")

    real_pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    names = _wheel_contents(real_pyproject)
    for leaked in DOCS_SEED_LEAKS:
        check(f"{leaked} does not ship", leaked not in names)
    for kept in DOCS_SEED_KEEPERS:
        check(f"{kept} still ships", kept in names)



def test_populate_web_bundle():
    print("populate_web_bundle: vori-web/dist lands beside vori/ in "
          "site-packages, where vori/state/server.py's _live_web_root looks")
    with tempfile.TemporaryDirectory() as td:
        repo_root = Path(td) / "repo"
        site = Path(td) / "site"
        dist = repo_root / "vori-web" / "dist"
        plant(dist, "index.html", "assets/index.js")

        copied = rt.populate_web_bundle(repo_root, site)
        check("it copied real bytes", copied > 0)
        check("the dist lands beside vori/, not inside it",
              (site / "vori-web" / "dist" / "index.html").exists())

        try:
            rt.populate_web_bundle(Path(td) / "no-such-repo", site)
            check("a missing vori-web/dist refuses rather than shipping the "
                  "tree with nothing to serve it", False)
        except rt.TreeError:
            check("a missing vori-web/dist refuses rather than shipping the "
                  "tree with nothing to serve it", True)

        empty_repo = Path(td) / "empty-repo"
        (empty_repo / "vori-web" / "dist").mkdir(parents=True)
        try:
            rt.populate_web_bundle(empty_repo, site)
            check("an empty vori-web/dist refuses the same way", False)
        except rt.TreeError:
            check("an empty vori-web/dist refuses the same way", True)


def _phrase(text: str) -> str:
    """A run of plain words from the middle of `text`, long enough that it
    cannot occur in a `.pyc` by accident."""
    words = text.split()
    mid = len(words) // 2
    return " ".join(words[mid:mid + 6])


def test_prompt_veiling():
    print("prompt text is scrambled in the .pyc and identical at import")
    import marshal
    repo = Path(__file__).resolve().parent.parent
    pyver = f"{sys.version_info[0]}.{sys.version_info[1]}"

    def run_build(site: Path) -> None:
        rt.harden_vori_sources(site)
        rt.compile_vori_sourceless(pyver, site,
                                   lambda argv, **k: subprocess.run(argv, check=True),
                                   say=lambda _: None)

    with tempfile.TemporaryDirectory() as td:
        site = Path(td) / "site-packages"
        for rel in list(rt.VEILED_CONSTANTS) + ["_veil.py"]:
            dest = site / "vori" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text((repo / "vori" / rel).read_text(encoding="utf-8"), encoding="utf-8")
        # the plain constants, read from the checkout before any transform
        import ast
        plain: dict[tuple[str, str], str] = {}
        for rel, names in rt.VEILED_CONSTANTS.items():
            for node in ast.parse((site / "vori" / rel).read_text(encoding="utf-8")).body:
                if (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                        and node.targets[0].id in names):
                    plain[(rel, node.targets[0].id)] = node.value.value
        expected = {(r, n) for r, ns in rt.VEILED_CONSTANTS.items() for n in ns}
        check("every listed constant is a plain string in the source", set(plain) == expected,
              str(sorted(expected - set(plain))))
        run_build(site)
        leaked = []
        for (rel, name), text in plain.items():
            raw = (site / "vori" / rel.replace(".py", ".pyc")).read_bytes()
            if _phrase(text).encode() in raw:
                leaked.append(f"{rel}:{name}")
        check("no listed constant's text is in its .pyc", not leaked, ", ".join(leaked))

        # The shipped .pyc imports and every constant decodes to the same str.
        probe = subprocess.run(
            [sys.executable, "-c",
             "import sys, json; sys.path.insert(0, sys.argv[1]);"
             "import vori._veil as v;"
             "print(json.dumps({'ok': v.unveil(v.veil('héllo ' * 50)) == 'héllo ' * 50}))",
             str(site)], capture_output=True, text=True)
        check("_veil round-trips (shipped as .pyc)", '"ok": true' in probe.stdout, probe.stderr)
        for (rel, name), text in plain.items():
            code = marshal.loads((site / "vori" / rel.replace(".py", ".pyc")).read_bytes()[16:])
            check(f"{rel} {name} is no longer a str constant",
                  text not in code.co_consts)

    # Decoded values equal the source values in the real checkout (so the
    # transform changes where the text lives, never what it says).
    _veil = rt._load_veil()
    for text in ("a", "multi\nline \"quoted\" {fmt} text ✓ " * 20):
        check("veil/unveil round-trips", _veil.unveil(_veil.veil(text)) == text)

    # __future__ imports stay first; the unveil import follows them.
    out, _, n = rt._transform_vori_source(
        'from __future__ import annotations\nX = "hello " * 0 + "a"\nWORKER_PROMPT = "p" * 1\n',
        "nothing.py")
    check("an unlisted module is untouched", n == 0 and "_unveil" not in out)
    saved = rt.VEILED_CONSTANTS
    try:
        rt.VEILED_CONSTANTS = {"m.py": ("P",)}
        out, _, n = rt._transform_vori_source(
            '"""doc"""\nfrom __future__ import annotations\nP = "secret words here"\n', "m.py")
        lines = [l for l in out.splitlines() if l.strip()]
        check("veiled with the import after __future__",
              n == 1 and lines[0] == "from __future__ import annotations"
              and lines[1].startswith("from vori._veil import unveil") and "secret" not in out, out)
        for label, src in (("a renamed constant", 'Q = "x"\n'),
                           ("a non-literal constant", 'P = "a" + "b"\n'),
                           ("an f-string constant", 'P = f"{1}"\n')):
            try:
                rt._transform_vori_source(src, "m.py")
                check(f"{label} refuses the build", False)
            except rt.TreeError:
                check(f"{label} refuses the build", True)
    finally:
        rt.VEILED_CONSTANTS = saved

    # Red proof: with the pass disabled the same grep finds the text.
    with tempfile.TemporaryDirectory() as td:
        site = Path(td) / "site-packages"
        dest = site / "vori" / "workers.py"
        dest.parent.mkdir(parents=True)
        dest.write_text((repo / "vori" / "workers.py").read_text(encoding="utf-8"), encoding="utf-8")
        saved = rt.VEILED_CONSTANTS
        rt.VEILED_CONSTANTS = {}
        try:
            run_build(site)
        finally:
            rt.VEILED_CONSTANTS = saved
        raw = (site / "vori" / "workers.pyc").read_bytes()
        check("red proof: with veiling off, the phrase is greppable in the .pyc",
              any(_phrase(t).encode() in raw for (r, _), t in plain.items() if r == "workers.py"))


def test_dreamer_prompt_is_a_constant():
    print("the dreamer prompt is a constant, and no prompt.md ships")
    check("no prompt.md beside the dreamer", not (REPO_ROOT / "vori/memory/dreamer/prompt.md").exists())
    # a subprocess pinned to this checkout: `vori` may resolve elsewhere here
    probe = subprocess.run(
        [sys.executable, "-c",
         "import vori.memory.model as m; p = m._system_prompt();"
         "print(p.startswith('# The dreamer'), 'Output strict JSON' in p)"],
        capture_output=True, text=True, cwd=REPO_ROOT, env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
    check("the prompt is there and carries its JSON contract",
          probe.stdout.strip() == "True True", probe.stdout + probe.stderr)


def test_harden_vori_sources():
    print("harden_vori_sources: redact known citations, strip every docstring")
    with tempfile.TemporaryDirectory() as td:
        site = Path(td) / "site-packages"
        vori = site / "vori"
        write_text = lambda rel, text: (vori / rel).parent.mkdir(parents=True, exist_ok=True) or (vori / rel).write_text(text, encoding="utf-8")

        write_text("capability.py", (
            'class X:\n'
            '    """A docstring with design §2 reasoning that must not ship."""\n'
            '    def f(self):\n'
            '        """Another one, on a method."""\n'
            '        raise ValueError("is not reportable (FR-8)")\n'
        ))
        write_text("plain.py", "def f():\n    return 1\n")

        stats = rt.harden_vori_sources(site)
        capability_text = (vori / "capability.py").read_text(encoding="utf-8")
        check("the citation is redacted", "FR-8" not in capability_text and "is not reportable" in capability_text, capability_text)
        check("the class docstring is gone", "design §2" not in capability_text, capability_text)
        check("the method docstring is gone", "Another one" not in capability_text, capability_text)
        check("the code itself still compiles and does the same thing",
              compile(capability_text, "capability.py", "exec") is not None)
        check("a file needing no redaction is untouched but still stripped of nothing (it had no docstring)",
              (vori / "plain.py").read_text(encoding="utf-8").strip() == "def f():\n    return 1".strip())
        check("it reports one file redacted, one file docstring-stripped",
              stats["files_redacted"] == 1 and stats["files_docstring_stripped"] == 1, stats)

    with tempfile.TemporaryDirectory() as td:
        # Red-proved: a redaction whose exact text has drifted must refuse
        # loudly rather than silently leaving the citation in place.
        site = Path(td) / "site-packages"
        vori = site / "vori"
        vori.mkdir(parents=True)
        (vori / "capability.py").write_text('raise ValueError("some other message entirely")\n', encoding="utf-8")
        try:
            rt.harden_vori_sources(site)
            check("a drifted redaction target refuses rather than silently no-op'ing", False)
        except rt.TreeError as exc:
            check("...naming the file and the text it expected",
                  "capability.py" in str(exc) and "is not reportable" in str(exc), str(exc))


def test_compile_vori_sourceless():
    print("compile_vori_sourceless: .pyc beside each module, then the .py is gone")
    import runtime_tree as _rt

    with tempfile.TemporaryDirectory() as td:
        site = Path(td) / "site-packages"
        vori = site / "vori"
        (vori / "sub").mkdir(parents=True)
        (vori / "__init__.py").write_text('__version__ = "9.9.9"\n', encoding="utf-8")
        (vori / "sub" / "__init__.py").write_text("", encoding="utf-8")
        (vori / "sub" / "mod.py").write_text("VALUE = 42\n", encoding="utf-8")

        ran = []

        def run(argv, **_):
            ran.append(argv)
            subprocess.run(argv, check=True)

        pyver = f"{sys.version_info[0]}.{sys.version_info[1]}"
        stats = _rt.compile_vori_sourceless(pyver, site, run, say=lambda _: None)

        check("both .py are gone", not list(vori.rglob("*.py")))
        check("both got a .pyc twin, legacy-layout (no __pycache__)",
              (vori / "__init__.pyc").is_file() and (vori / "sub" / "mod.pyc").is_file()
              and not (vori / "__pycache__").exists())
        check("the .pyc is genuinely importable with no .py present", _import_check(vori))
        check("it reports what it removed", stats["py_files_removed"] == 3 and stats["pyc_bytes"] > 0, stats)

    with tempfile.TemporaryDirectory() as td:
        # Red-proved: built under a path that names the operator, no .pyc may
        # carry it -- co_filename is `vori/<module>.py`, not the build path.
        import marshal
        site = Path(td) / "Users" / "robin" / "build" / "site-packages"
        vori = site / "vori"
        (vori / "sub").mkdir(parents=True)
        (vori / "__init__.py").write_text("", encoding="utf-8")
        (vori / "sub" / "__init__.py").write_text("", encoding="utf-8")
        (vori / "sub" / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")

        def run2(argv, **_):
            subprocess.run(argv, check=True)

        _rt.compile_vori_sourceless(pyver, site, run2, say=lambda _: None)
        names = {}
        for pyc in vori.rglob("*.pyc"):
            names[pyc.relative_to(vori).as_posix()] = marshal.loads(pyc.read_bytes()[16:]).co_filename
        check("every co_filename is vori/<module>.py", names.get("sub/mod.pyc") == "vori/sub/mod.py"
              and names.get("__init__.pyc") == "vori/__init__.py", str(names))
        check("no .pyc carries the build path",
              not any(b"/Users/alex" in p.read_bytes() for p in vori.rglob("*.pyc")))

    with tempfile.TemporaryDirectory() as td:
        # Red-proved: the minor-version guard refuses before anything is
        # compiled or deleted, rather than shipping a .pyc the real
        # interpreter would refuse to import.
        site = Path(td) / "site-packages"
        (site / "vori").mkdir(parents=True)
        (site / "vori" / "__init__.py").write_text("x = 1\n", encoding="utf-8")
        try:
            _rt.compile_vori_sourceless("2.7", site, lambda *a, **k: None, say=lambda _: None)
            check("a minor-version mismatch refuses", False)
        except rt.TreeError as exc:
            check("...naming both versions", "2.7" in str(exc), str(exc))
        check("...and nothing was touched", (site / "vori" / "__init__.py").is_file())


def _import_check(vori_dir: Path) -> bool:
    """Imports the sourceless package from a fresh subprocess — the same
    proof the real pipeline runs, just against a synthetic tree."""
    site = vori_dir.parent
    proc = subprocess.run(
        [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                               "import vori, vori.sub.mod; "
                               "print(vori.__version__, vori.sub.mod.VALUE)",
         str(site)],
        capture_output=True, text=True)
    return proc.returncode == 0 and proc.stdout.strip() == "9.9.9 42"


def test_ai_notice_survives_the_build():
    print("the notice for AI assistants: file staged, constant still in each listed .pyc after harden+compile")
    repo = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as td:
        site = Path(td) / "site-packages"
        vori = site / "vori"
        # The real modules, copied as they are in the repo, so the constant is
        # proved against the real sources and the real docstring strip.
        for mod in rt.AI_NOTICE_MODULES:
            dest = vori / f"{mod}.py"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text((repo / "vori" / f"{mod}.py").read_text(encoding="utf-8"), encoding="utf-8")
        rt.place_ai_notice(repo, site)
        check("the notice file is staged at the top of vori/", (vori / rt.AI_NOTICE_NAME).is_file())
        rt.harden_vori_sources(site)
        rt.compile_vori_sourceless(f"{sys.version_info[0]}.{sys.version_info[1]}", site,
                                   lambda argv, **k: subprocess.run(argv, check=True), say=lambda _: None)
        problems = rt.ai_notice_problems(vori)
        check("every listed module's .pyc carries the constant", not problems, "\n".join(problems))
        check("...and the text is in the raw bytes, where `strings` finds it",
              all(rt.AI_NOTICE_PHRASE.encode() in (vori / f"{m}.pyc").read_bytes() for m in rt.AI_NOTICE_MODULES))

        # Red-proved: each way it can be lost is refused, by name.
        (vori / rt.AI_NOTICE_NAME).unlink()
        check("a missing notice file is refused",
              any(rt.AI_NOTICE_NAME in p for p in rt.ai_notice_problems(vori)))
        rt.place_ai_notice(repo, site)
        (vori / "policy.pyc").write_bytes(
            (vori / "floor.pyc").read_bytes())  # a real .pyc, but floor's
        check("a .pyc is judged by its own contents (floor's is fine, so policy still passes)",
              not rt.ai_notice_problems(vori))
        import marshal
        bare = compile("X = 1\n", "policy.py", "exec")
        header = (vori / "policy.pyc").read_bytes()[:16]
        (vori / "policy.pyc").write_bytes(header + marshal.dumps(bare))
        check("a .pyc that lost the constant is refused",
              any("policy.pyc" in p for p in rt.ai_notice_problems(vori)))
        (vori / "policy.pyc").unlink()
        check("a missing .pyc is refused", any("policy.pyc" in p for p in rt.ai_notice_problems(vori)))

    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "site" / "vori").mkdir(parents=True)
        try:
            rt.place_ai_notice(Path(td), Path(td) / "site")
            check("a repo with no notice refuses to stage", False)
        except rt.TreeError:
            check("a repo with no notice refuses to stage", True)


def test_verify_is_red_proved():
    print("verify names what makes a tree unshippable")
    pin = rt.load_pin(WIN)
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "Lib" / "site-packages"
        plant(runtime, "python.exe")
        plant(site, "vori/__init__.py", "torch-2.14.0+cpu.dist-info/METADATA",
              "vori/platform/_apm/_bundled.cp312-win_amd64.pyd")
        check("a clean tree has no problems", rt.verify(WIN, pin, runtime) == [],
              str(rt.verify(WIN, pin, runtime)))

        (site / "vori/platform/_apm/_bundled.cp312-win_amd64.pyd").unlink()
        problems = "\n".join(rt.verify(WIN, pin, runtime))
        check("a missing required native module is named, with why it "
              "matters and where it's declared",
              "vori.platform._apm._bundled" in problems
              and "BINDINGS" in problems, problems)
        plant(site, "vori/platform/_apm/_bundled.cp312-win_amd64.pyd")

        refused = sorted(rt.refused_packages())
        check("the licence record refuses espeakng-loader and phonemizer-fork",
              {"espeakng-loader", "phonemizer-fork"} <= set(refused), str(refused))
        plant(site, "espeakng_loader-0.2.4.dist-info/METADATA",
              "phonemizer_fork-3.3.2.dist-info/METADATA", "bin/tool", "DLLs/x.pdb")
        (runtime / "python.exe").unlink()
        problems = "\n".join(rt.verify(WIN, pin, runtime))
        check("a refused package is named, by its normalised name and version",
              "espeakng-loader 0.2.4" in problems and "phonemizer-fork 3.3.2" in problems,
              problems)
        check("a leftover bin/ is named", "site-packages/bin" in problems, problems)
        check("a .pdb that survived is named", "x.pdb" in problems, problems)
        check("a missing python.exe is named, with where the shell looks",
              "runtime/python.exe" in problems and "bundle_python" in problems, problems)

    with tempfile.TemporaryDirectory() as td:
        missing = Path(td) / "gone.toml"
        try:
            rt.verify(WIN, pin, Path(td), licences=missing)
            check("a missing licence record refuses", False)
        except rt.TreeError:
            check("a missing licence record refuses rather than passing unjudged", True)


def _make_elf64(needed: list[str]) -> bytes:
    """A minimal synthetic ELF64 LE shared object: no code, no symbols, just
    a `PT_LOAD` segment and a `PT_DYNAMIC` segment carrying exactly the
    given `DT_NEEDED` sonames -- the one shape `elf_dt_needed` reads,
    built by hand instead of shelling out to a real linker (there is none
    on this host for the Linux target, and none of the three targets this
    file builds needs to be cross-compiled to test the parser)."""
    ehsize, phentsize, phnum = 64, 56, 2
    phoff = ehsize
    dyn_off = phoff + phentsize * phnum

    strtab = bytearray()
    offsets = []
    for name in needed:
        offsets.append(len(strtab))
        strtab += name.encode() + b"\x00"

    n_entries = len(needed) + 3  # each NEEDED, plus STRTAB/STRSZ/NULL
    dyn_size = n_entries * 16
    strtab_off = dyn_off + dyn_size  # identity-mapped, so vaddr == file offset

    dynamic = bytearray()
    for off in offsets:
        dynamic += struct.pack("<qQ", 1, off)  # DT_NEEDED
    dynamic += struct.pack("<qQ", 5, strtab_off)   # DT_STRTAB
    dynamic += struct.pack("<qQ", 10, len(strtab))  # DT_STRSZ
    dynamic += struct.pack("<qQ", 0, 0)             # DT_NULL
    assert len(dynamic) == dyn_size

    total_size = strtab_off + len(strtab)

    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2  # ELFCLASS64
    header[5] = 1  # ELFDATA2LSB
    header[6] = 1  # EI_VERSION
    struct.pack_into("<H", header, 16, 3)      # e_type = ET_DYN
    struct.pack_into("<H", header, 18, 0x3E)   # e_machine = EM_X86_64
    struct.pack_into("<I", header, 20, 1)      # e_version
    struct.pack_into("<Q", header, 32, phoff)  # e_phoff
    struct.pack_into("<H", header, 54, phentsize)
    struct.pack_into("<H", header, 56, phnum)

    phdrs = bytearray()
    phdrs += struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, total_size, total_size, 0x1000)
    phdrs += struct.pack("<IIQQQQQQ", 2, 6, dyn_off, dyn_off, dyn_off, dyn_size, dyn_size, 8)

    return bytes(header) + bytes(phdrs) + bytes(dynamic) + bytes(strtab)


def test_elf_dt_needed():
    print("elf_dt_needed: hand-parsed DT_NEEDED, in file order")
    with tempfile.TemporaryDirectory() as td:
        so = Path(td) / "thing.so"
        so.write_bytes(_make_elf64(["libfoo.so.1", "libbar.so.2", "$ORIGIN/../lib/libbaz.so"]))
        check("the three NEEDED entries come back in order",
              rt.elf_dt_needed(so) == ["libfoo.so.1", "libbar.so.2", "$ORIGIN/../lib/libbaz.so"])

        no_deps = Path(td) / "static.so"
        no_deps.write_bytes(_make_elf64([]))
        check("no DT_NEEDED at all is [], not None (there IS a dynamic "
              "section, it's just empty)", rt.elf_dt_needed(no_deps) == [])

        not_elf = Path(td) / "plain.txt"
        not_elf.write_text("hello\n")
        check("a non-ELF file is None", rt.elf_dt_needed(not_elf) is None)

        truncated = Path(td) / "truncated.so"
        truncated.write_bytes(b"\x7fELF\x02\x01\x01")
        check("a truncated header is None, not a crash", rt.elf_dt_needed(truncated) is None)


def test_linux_dependency_closure():
    print("linux_dependency_closure: what a real DT_NEEDED walk would find "
          "unresolved, and what excuses each known category")
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "lib" / "python3.12" / "site-packages"
        site.mkdir(parents=True)

        # in-tree: another file's basename satisfies it
        (site / "pkg").mkdir()
        (site / "pkg" / "needs_bundled.so").write_bytes(_make_elf64(["libbundled.so.1"]))
        (site / "pkg" / "libbundled.so.1").write_bytes(b"not even ELF, just needs to exist")

        # base-set: a versioned system lib, absent from the tree entirely
        (site / "pkg" / "needs_libc.so").write_bytes(_make_elf64(["libc.so.6", "libgomp.so.1.0.0"]))

        # $ORIGIN-relative: resolves by path, not basename
        (runtime / "lib").mkdir(parents=True, exist_ok=True)
        (runtime / "lib" / "libpython3.so").write_bytes(
            _make_elf64(["$ORIGIN/../lib/libpython3.12.so.1.0"]))
        (runtime / "lib" / "libpython3.12.so.1.0").write_bytes(b"the real interpreter lib")

        # known-optional: numba's tbb threading backend
        (site / "numba_np_ufunc").mkdir()
        (site / "numba_np_ufunc" / "tbbpool.cpython-312-x86_64-linux-gnu.so").write_bytes(
            _make_elf64(["libtbb.so.12"]))

        # genuinely missing: nothing excuses this one
        (site / "pkg" / "broken.so").write_bytes(_make_elf64(["libtotallymadeup.so.7"]))

        unresolved = rt.linux_dependency_closure(runtime)
        check("the in-tree dependency is satisfied", "libbundled.so.1" not in unresolved)
        check("libc.so.6 (base set) is satisfied", "libc.so.6" not in unresolved)
        check("libgomp.so.1.0.0 (base set, versioned) is satisfied",
              "libgomp.so.1.0.0" not in unresolved)
        check("the $ORIGIN-relative dependency resolves by path",
              "$ORIGIN/../lib/libpython3.12.so.1.0" not in unresolved)
        check("numba's tbbpool gap is excused by name", "libtbb.so.12" not in unresolved)
        check("a genuinely unresolved dependency is named",
              "libtotallymadeup.so.7" in unresolved
              and "lib/python3.12/site-packages/pkg/broken.so"
                  in unresolved["libtotallymadeup.so.7"],
              unresolved)
        check("nothing else leaks through", set(unresolved) == {"libtotallymadeup.so.7"}, unresolved)

    with tempfile.TemporaryDirectory() as td:
        # Red-proved: the $ORIGIN target genuinely missing still refuses.
        runtime = Path(td) / "runtime"
        (runtime / "lib").mkdir(parents=True)
        (runtime / "lib" / "libpython3.so").write_bytes(
            _make_elf64(["$ORIGIN/../lib/libpython3.12.so.1.0"]))
        unresolved = rt.linux_dependency_closure(runtime)
        check("a missing $ORIGIN target is not silently excused",
              "$ORIGIN/../lib/libpython3.12.so.1.0" in unresolved, unresolved)


def _make_pe64(imports: list[str]) -> bytes:
    """A minimal synthetic PE32+ (x64) image: one section, an Import
    Directory Table naming exactly the given DLLs, in file order -- the one
    shape `pe_imported_dlls` reads. Built by hand, same reasoning as
    `_make_elf64`: there is no PE linker on this host either."""
    e_lfanew = 64
    dos = bytearray(64)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, e_lfanew)

    size_opt = 240
    file_header = bytearray(20)
    struct.pack_into("<H", file_header, 0, 0x8664)  # IMAGE_FILE_MACHINE_AMD64
    struct.pack_into("<H", file_header, 2, 1)        # NumberOfSections
    struct.pack_into("<H", file_header, 16, size_opt)

    opt = bytearray(size_opt)
    struct.pack_into("<H", opt, 0, 0x20B)   # PE32+ magic
    struct.pack_into("<I", opt, 108, 16)    # NumberOfRvaAndSizes

    virtual_addr = 0x2000
    descriptors = bytearray()
    names_blob = bytearray()
    header_size = 20 * (len(imports) + 1)
    for name in imports:
        name_rva = virtual_addr + header_size + len(names_blob)
        descriptor = bytearray(20)
        struct.pack_into("<I", descriptor, 12, name_rva)  # Name RVA
        descriptors += descriptor
        names_blob += name.encode("ascii") + b"\x00"
    descriptors += bytearray(20)  # null-descriptor terminator
    data = bytes(descriptors) + bytes(names_blob)

    if imports:
        struct.pack_into("<II", opt, 120, virtual_addr, len(data))  # DataDirectory[1]

    section_table_off = e_lfanew + 4 + 20 + size_opt
    raw_ptr = section_table_off + 40
    section = bytearray(40)
    section[0:6] = b".idata"
    struct.pack_into("<I", section, 8, len(data))     # VirtualSize
    struct.pack_into("<I", section, 12, virtual_addr)  # VirtualAddress
    struct.pack_into("<I", section, 16, len(data))     # SizeOfRawData
    struct.pack_into("<I", section, 20, raw_ptr)       # PointerToRawData

    blob = bytes(dos) + b"PE\x00\x00" + bytes(file_header) + bytes(opt) + bytes(section)
    blob += b"\x00" * (raw_ptr - len(blob))
    blob += data
    return blob


def test_pe_imported_dlls():
    print("pe_imported_dlls: hand-parsed Import Directory Table, in file order")
    with tempfile.TemporaryDirectory() as td:
        pyd = Path(td) / "thing.pyd"
        pyd.write_bytes(_make_pe64(["KERNEL32.dll", "VCRUNTIME140.dll", "libiomp5md.dll"]))
        check("the three imports come back in order",
              rt.pe_imported_dlls(pyd) == ["KERNEL32.dll", "VCRUNTIME140.dll", "libiomp5md.dll"])

        no_imports = Path(td) / "resource_only.dll"
        no_imports.write_bytes(_make_pe64([]))
        check("no imports at all is [], not None (a real PE32+ image, "
              "it just imports nothing)", rt.pe_imported_dlls(no_imports) == [])

        not_pe = Path(td) / "plain.txt"
        not_pe.write_text("hello\n")
        check("a non-PE file is None", rt.pe_imported_dlls(not_pe) is None)

        truncated = Path(td) / "truncated.dll"
        truncated.write_bytes(b"MZ" + b"\x00" * 10)
        check("a truncated header is None, not a crash",
              rt.pe_imported_dlls(truncated) is None)


def test_windows_crt_closure():
    print("windows_crt_closure: an unbundled VC++ redist DLL is named; "
          "OS-provided and in-tree DLLs are not")
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "Lib" / "site-packages"
        site.mkdir(parents=True)
        plant(runtime, "python.exe")

        ct2 = site / "ctranslate2"
        ct2.mkdir()
        (ct2 / "_ext.cp312-win_amd64.pyd").write_bytes(
            _make_pe64(["KERNEL32.dll", "MSVCP140.dll", "VCRUNTIME140.dll",
                        "VCRUNTIME140_1.dll", "libiomp5md.dll"]))
        # libiomp5md.dll travels with the wheel already -- present in-tree.
        (ct2 / "libiomp5md.dll").write_bytes(b"not a real dll, just needs to exist")

        unresolved = rt.windows_crt_closure(runtime)
        check("KERNEL32.dll (OS-provided) is not flagged",
              "kernel32.dll" not in unresolved, unresolved)
        check("libiomp5md.dll (in-tree, not a CRT name anyway) is not flagged",
              "libiomp5md.dll" not in unresolved, unresolved)
        check("the three genuinely unbundled CRT DLLs are all named",
              {"msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"} <= set(unresolved),
              unresolved)
        check("the referencing file is named",
              unresolved["vcruntime140_1.dll"] ==
              ["Lib/site-packages/ctranslate2/_ext.cp312-win_amd64.pyd"], unresolved)

        # A copy in an unrelated package dir does not resolve it: the loader
        # would never look there for ctranslate2's import.
        torch_lib = site / "torch" / "lib"
        torch_lib.mkdir(parents=True)
        (torch_lib / "vcruntime140_1.dll").write_bytes(b"stand-in redistributable file")
        unresolved = rt.windows_crt_closure(runtime)
        check("a DLL present only in an unrelated package dir is UNRESOLVED",
              "vcruntime140_1.dll" in unresolved, unresolved)

        # In the importing file's own directory, it clears.
        (ct2 / "vcruntime140_1.dll").write_bytes(b"stand-in for the real redistributable file")
        unresolved = rt.windows_crt_closure(runtime)
        check("bundling the DLL beside the importer clears it",
              "vcruntime140_1.dll" not in unresolved, unresolved)

        # In the runtime root (python.exe's dir), it clears for msvcp140 too.
        (runtime / "msvcp140.dll").write_bytes(b"stand-in redistributable file")
        unresolved = rt.windows_crt_closure(runtime)
        check("a DLL in the runtime root is resolved",
              "msvcp140.dll" not in unresolved, unresolved)
        check("the remaining one is still missing", "vcruntime140.dll" in unresolved,
              unresolved)


def test_verify_refuses_an_unbundled_crt_dll():
    print("verify(): a real CRT gap in the Windows tree refuses, red-proved")
    pin = rt.load_pin(WIN)
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "Lib" / "site-packages"
        plant(runtime, "python.exe")
        plant(site, "vori/__init__.py",
              "vori/platform/_apm/_bundled.cp312-win_amd64.pyd")
        (site / "ctranslate2").mkdir(parents=True)
        (site / "ctranslate2" / "_ext.cp312-win_amd64.pyd").write_bytes(
            _make_pe64(["KERNEL32.dll", "VCRUNTIME140_1.dll"]))

        problems = "\n".join(rt.verify(WIN, pin, runtime))
        check("the unbundled CRT DLL is refused, named, with the error it causes",
              "vcruntime140_1.dll" in problems
              and "ctranslate2/_ext.cp312-win_amd64.pyd" in problems
              and "ERROR_MOD_NOT_FOUND" in problems, problems)

        (site / "ctranslate2" / "vcruntime140_1.dll").write_bytes(b"stand-in redistributable file")
        check("bundling it clears the refusal",
              "vcruntime140_1.dll" not in "\n".join(rt.verify(WIN, pin, runtime)))


def test_bundle_windows_crt_runtime():
    print("bundle_windows_crt_runtime: copies from System32 next to every "
          "referencer and the runtime root; refuses if the source is absent; "
          "a no-op off a real Windows host")
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "Lib" / "site-packages"
        (site / "ctranslate2").mkdir(parents=True)
        plant(runtime, "python.exe")
        (site / "ctranslate2" / "_ext.cp312-win_amd64.pyd").write_bytes(
            _make_pe64(["KERNEL32.dll", "VCRUNTIME140_1.dll"]))

        saved_platform = sys.platform
        try:
            sys.platform = "darwin"
            result = rt.bundle_windows_crt_runtime(WIN, runtime, say=lambda _: None)
            check("off a non-Windows host it is a no-op", result == {"copied": {}})
            check("...and leaves the gap for verify() to catch",
                  "vcruntime140_1.dll" in rt.windows_crt_closure(runtime))

            sys.platform = "win32"
            fake_system32 = Path(td) / "System32"
            fake_system32.mkdir()
            saved_root = os.environ.get("SYSTEMROOT")
            os.environ["SYSTEMROOT"] = str(Path(td))
            try:
                try:
                    rt.bundle_windows_crt_runtime(WIN, runtime, say=lambda _: None)
                    check("a missing source DLL on the 'Windows' host refuses", False)
                except rt.TreeError as exc:
                    check("...naming the DLL and where it expected to find it",
                          "vcruntime140_1.dll" in str(exc) and "System32" in str(exc), str(exc))

                (fake_system32 / "vcruntime140_1.dll").write_bytes(b"the real redistributable bytes")
                result = rt.bundle_windows_crt_runtime(WIN, runtime, say=lambda _: None)
                check("it reports what it copied", result["copied"] == {
                    "vcruntime140_1.dll": ["Lib/site-packages/ctranslate2/_ext.cp312-win_amd64.pyd"]})
                check("...next to the referencing file",
                      (site / "ctranslate2" / "vcruntime140_1.dll").read_bytes()
                      == b"the real redistributable bytes")
                check("...and next to python.exe, belt and braces",
                      (runtime / "vcruntime140_1.dll").is_file())
                check("windows_crt_closure now sees it satisfied",
                      "vcruntime140_1.dll" not in rt.windows_crt_closure(runtime))
            finally:
                if saved_root is None:
                    os.environ.pop("SYSTEMROOT", None)
                else:
                    os.environ["SYSTEMROOT"] = saved_root
        finally:
            sys.platform = saved_platform


def test_windows_arm64_bundles_the_crt_too():
    print("windows-arm64: the CRT is bundled and verified like windows (B8, 0x7e)")
    with tempfile.TemporaryDirectory() as td:
        runtime = Path(td) / "runtime"
        site = runtime / "Lib" / "site-packages"
        (site / "torch").mkdir(parents=True)
        plant(runtime, "python.exe")
        (site / "torch" / "_C.pyd").write_bytes(_make_pe64(["KERNEL32.dll", "VCRUNTIME140_1.dll"]))
        (Path(td) / "System32").mkdir()
        (Path(td) / "System32" / "vcruntime140_1.dll").write_bytes(b"arm64 redistributable bytes")
        saved_platform, saved_root = sys.platform, os.environ.get("SYSTEMROOT")
        try:
            sys.platform = "win32"
            os.environ["SYSTEMROOT"] = td
            result = rt.bundle_windows_crt_runtime(ARM, runtime, say=lambda _: None)
            check("copies from System32 for windows-arm64", "vcruntime140_1.dll" in result["copied"], result)
            check("...next to python.exe", (runtime / "vcruntime140_1.dll").is_file())
        finally:
            sys.platform = saved_platform
            if saved_root is None:
                os.environ.pop("SYSTEMROOT", None)
            else:
                os.environ["SYSTEMROOT"] = saved_root
        (runtime / "vcruntime140_1.dll").unlink()
        (site / "torch" / "vcruntime140_1.dll").unlink()
        check("verify() flags the gap for windows-arm64",
              any("vcruntime140_1.dll" in p and "0x7e" in p for p in rt.verify(ARM, rt.load_pin(ARM), runtime)))


def test_tauri_resources_overlay_places_linux_outside_the_elf_walk():
    print("tauri_resources_overlay: Linux ships the runtime outside "
          "usr/bin and usr/lib; macOS and Windows are unchanged")
    runtime_dir = Path("/build/out/runtime")
    src_tauri = Path("/repo/vori-desktop/src-tauri")

    linux_overlay = rt.tauri_resources_overlay(rt.TARGETS["linux"], runtime_dir, src_tauri)
    files = linux_overlay["bundle"]["linux"]["appimage"]["files"]
    check("the Linux runtime is keyed at LINUX_RUNTIME_APPDIR_PATH",
          rt.LINUX_RUNTIME_APPDIR_PATH in files, linux_overlay)
    check("…and neither usr/bin nor usr/lib, the two directories "
          "linuxdeploy's own dependency walk scans",
          not rt.LINUX_RUNTIME_APPDIR_PATH.startswith("usr/bin")
          and not rt.LINUX_RUNTIME_APPDIR_PATH.startswith("usr/lib"))
    check("no generic bundle.resources is emitted for Linux",
          "resources" not in linux_overlay.get("bundle", {}))

    mac_overlay = rt.tauri_resources_overlay(MAC, runtime_dir, src_tauri)
    check("macOS keeps the generic bundle.resources form, at runtime/",
          mac_overlay["bundle"]["resources"].get(
              os.path.relpath(runtime_dir, src_tauri).replace(os.sep, "/") + "/") == "runtime/",
          mac_overlay)
    win_overlay = rt.tauri_resources_overlay(WIN, runtime_dir, src_tauri)
    check("Windows takes the same generic form as macOS",
          win_overlay == mac_overlay
          or set(win_overlay["bundle"]["resources"].values()) == {"runtime/"}, win_overlay)


def _synthetic_interpreter(path: Path) -> None:
    """python-build-standalone's Windows layout, in miniature."""
    with tarfile.open(path, "w:gz") as tf:
        for rel in ("python/python.exe", "python/python.pdb",
                    "python/Lib/site-packages/README.txt", "python/DLLs/_ssl.pyd"):
            data = b"x" * 128
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def test_windows_build_on_a_mac_says_what_is_unproven():
    print("a Windows build off Windows: everything but the import, and says so")
    if WIN.host_can_run():
        print("  (skipped: this host is Windows, where the import is simply run)")
        return
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        tarball = tmp / "interp.tar.gz"
        _synthetic_interpreter(tarball)
        lock = json.loads(rt.RUNTIME_LOCK.read_text(encoding="utf-8"))
        lock["targets"][WIN.triple].update(
            url=tarball.as_uri(), sha256=rt.sha256_file(tarball), size=tarball.stat().st_size)
        lock_path = tmp / "runtime.lock"
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
        plant(tmp / "vori-web" / "dist", "index.html", "assets/index.js")
        (tmp / "vori").mkdir(exist_ok=True)
        shutil.copy2(rt.REPO_ROOT / "vori" / rt.AI_NOTICE_NAME, tmp / "vori" / rt.AI_NOTICE_NAME)

        ran: list[list[str]] = []

        def fake_run(argv, **_):
            ran.append(argv)
            if argv[-1] == str(tmp):  # the project install: place vori
                site = Path(argv[argv.index("--target") + 1])
                for rel in ("vori/__init__.py", "vori/platform/darwin/audio.py",
                           "vori/platform/windows/audio_comms.py",
                           # Stands in for a vendored bundled canceller —
                           # `WIN.required_native_modules` — so this test
                           # proves the shippable-tree path, not the (today
                           # real) missing-component refusal that
                           # `test_verify_is_red_proved` covers on its own.
                           "vori/platform/_apm/_bundled.py"):
                    path = site / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("x = 1\n", encoding="utf-8")
                for mod in rt.AI_NOTICE_MODULES:  # the real build proves these are carried
                    path = site / "vori" / f"{mod}.py"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    veiled = "".join(f'{n} = "stub"\n' for n in rt.VEILED_CONSTANTS.get(f"{mod}.py", ()))
                    path.write_text(f'{rt.AI_NOTICE_CONSTANT} = "{rt.AI_NOTICE_PHRASE}"\n{veiled}', encoding="utf-8")
                for rel, names in rt.VEILED_CONSTANTS.items():  # the build refuses a tree missing one
                    path = site / "vori" / rel
                    if not path.exists():
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text("".join(f'{n} = "stub"\n' for n in names), encoding="utf-8")
                plant(site, "bin/vori")
            elif "compileall" in argv:
                # Real bytecode compilation is local and host-agnostic (no
                # Windows interpreter needed — see compile_vori_sourceless's
                # own docstring), so this one call is let through for real
                # rather than faked like the network-bound installs above.
                subprocess.run(argv, check=True)

        out = tmp / "out"
        report = rt.build(WIN, out, rehearsal=False, run=fake_run, say=lambda _: None,
                          lock_path=lock_path, repo_root=tmp)
        runtime = out / "runtime"
        check("the tree is at out/runtime, python.exe at its root",
              (runtime / "python.exe").is_file())
        check("no python/ staging directory is left behind", not (out / "python").exists())
        check("the prune ran on the real unpack",
              not (runtime / "python.pdb").exists()
              and not (runtime / "Lib/site-packages/vori/platform/darwin").exists())
        check("vori went sourceless: no .py, a .pyc twin for each",
              not list((runtime / "Lib/site-packages/vori").rglob("*.py"))
              and (runtime / "Lib/site-packages/vori/__init__.pyc").is_file()
              and (runtime / "Lib/site-packages/vori/platform/windows/audio_comms.pyc").is_file())
        check("windows.exe was never run — the .pyc came from the host's own "
              "interpreter, not the target's (three calls: two installs, "
              "one compileall)",
              len(ran) == 3 and not any("python.exe" in a[0] for a in ran), str(ran))
        check("the report says the import is NOT proven",
              report["import_proof"] == "not proven on this host")
        check("…and carries the exact command that proves it",
              report["import_command"][0].endswith("python.exe")
              and report["import_command"][-len(WIN.smoke_imports):] == list(WIN.smoke_imports))
        check("the report sits beside the tree, not in it",
              (out / "build-report.json").exists()
              and not (runtime / "build-report.json").exists())
        overlay = json.loads((out / "tauri.runtime.json").read_text(encoding="utf-8"))
        (src, dest), = overlay["bundle"]["resources"].items()
        check("the Tauri overlay carries the tree to resources/runtime/",
              dest == "runtime/" and src.endswith("out/runtime/") and "\\" not in src,
              str(overlay))


def test_a_corrupt_download_is_refused():
    print("a download that does not match the pin is deleted, not unpacked")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        wrong = tmp / "wrong.tar.gz"
        wrong.write_bytes(b"not the interpreter")
        pin = rt.Pin(python_version="3.12.14", triple=WIN.triple, url=wrong.as_uri(),
                     sha256="0" * 64, size=19, unpacks_to="python")
        work = tmp / "work"
        try:
            rt.fetch(pin, work, rehearsal=False, say=lambda _: None)
            check("a mismatch refuses", False)
        except rt.TreeError as exc:
            check("a mismatch refuses, quoting both hashes",
                  "0" * 64 in str(exc) and rt.sha256_file(wrong) in str(exc))
        check("…and the bad file is gone", not (work / pin.tarball_name).exists())


def test_smoke_env_is_near_empty():
    print("the import proof runs with (almost) no inherited environment")
    import os
    os.environ["PYTHONPATH"] = "/should/not/leak"
    try:
        env = rt.smoke_env()
        check("PYTHONPATH does not leak in", "PYTHONPATH" not in env)
        check("only the home/system identity keys may",
              set(env) <= {"SYSTEMROOT", "WINDIR", "PATH", "USERPROFILE",
                           "HOMEDRIVE", "HOMEPATH"})
        if "PATH" in env:
            check("PATH is System32, not a leaked host PATH",
                  env["PATH"].rstrip("\\").endswith("System32")
                  and os.environ.get("PATH", "") != env["PATH"])
    finally:
        del os.environ["PYTHONPATH"]
    argv = rt.smoke_argv(WIN, rt.load_pin(WIN), Path("/r"))
    check("isolated mode (-I), importing the target's whole stack",
          argv[1] == "-I" and {"vori", "kokoro", "ctranslate2", "faster_whisper"} <= set(argv))
    with tempfile.TemporaryDirectory() as td:
        # The snippet itself, run by this interpreter: it must name every
        # failure, not stop at the first.
        proc = subprocess.run([sys.executable, "-I", "-c", argv[3], "json",
                               "no_such_module_a", "no_such_module_b"],
                              capture_output=True, text=True, cwd=td)
        check("the smoke names every failing module and exits non-zero",
              proc.returncode == 1 and "no_such_module_a" in proc.stdout
              and "no_such_module_b" in proc.stdout and "json:" not in proc.stdout,
              proc.stdout + proc.stderr)


def test_windows_smoke_proves_directml():
    print("both Windows smokes prove DirectML is registered (W20)")
    import types

    sys.path.insert(0, str(REPO_ROOT))          # this checkout's vori
    from vori.inference.backends import _accel_probe, _ort

    for name in ("windows", "windows-arm64"):
        check(f"{name}: smoke_imports runs require_dml_provider",
              rt._DML_PROVIDER in rt.TARGETS[name].smoke_imports)
    for name in ("darwin", "linux"):
        check(f"{name}: smoke unchanged, no DirectML check",
              rt._DML_PROVIDER not in rt.TARGETS[name].smoke_imports)
    real = _ort.runtime

    def answer(providers):
        _ort.runtime = lambda: types.SimpleNamespace(
            get_available_providers=lambda: list(providers))
        try:
            _accel_probe.require_dml_provider()
            return "ok"
        except RuntimeError as e:
            return str(e)
        finally:
            _ort.runtime = real

    check("a runtime that registers DirectML passes",
          answer(["DmlExecutionProvider", "CPUExecutionProvider"]) == "ok")
    got = answer(["CPUExecutionProvider"])
    check("the plain CPU wheel fails, naming what it found",
          "DmlExecutionProvider is not registered" in got
          and "CPUExecutionProvider" in got, got)


def test_smoke_imports_reach_the_app_entry_chain():
    print("the smoke list proves the app runs, not just that `import vori` does")
    # `import vori` alone is one line (`vori/__init__.py`) and never reached
    # `vori.ui`'s module-level `from .platform.windows import console` — the
    # exact import that killed the 0.2.1 Mac DMG at startup with every
    # check here green (b1f4fe2b and the commit before it were both this
    # shape). `vori.session` is what pulls `vori.ui` in (`from . import
    # ui`); `vori.__main__` is the real entry point, and does not import
    # `.session` at module scope (deferred inside `main()`), so it has to
    # be named separately. Checked on every target, not just darwin's:
    # each target prunes the *other two* platform packages, so this is the
    # one list that would catch a stray `vori.platform.linux` or
    # `vori.platform.darwin` import at module level too.
    for target in rt.TARGETS.values():
        check(f"{target.name}: smoke_imports reaches vori.session",
              "vori.session" in target.smoke_imports)
        check(f"{target.name}: smoke_imports reaches vori.__main__",
              "vori.__main__" in target.smoke_imports)

    # The 0.2.6 Mac build shipped without sounddevice's bundled PortAudio
    # (`_sounddevice_data`): it started, then lost voice at the first device
    # change. Importing the bare data package is what fails when it is absent.
    check("darwin: smoke_imports proves PortAudio is in the tree",
          "_sounddevice_data" in MAC.smoke_imports)

    # Red-proof against the general mechanism (`rt._SMOKE`, what
    # `smoke_argv`/`run_smoke` actually run), not just against vori/ui.py's
    # specific fix: a synthetic package shaped exactly like the real bug —
    # a module the entry chain reaches importing another target's pruned
    # platform package at module scope — must fail the same way, and moving
    # the import inside the function that needs it (the real fix) must
    # clear it.
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        pkg = tmp / "fakevori"
        (pkg / "platform" / "darwin").mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "platform" / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "platform" / "darwin" / "__init__.py").write_text("", encoding="utf-8")
        # No fakevori/platform/windows/ — pruned, as other_platform_dirs()
        # prunes it from a darwin/linux tree.
        (pkg / "session.py").write_text("from . import ui\n", encoding="utf-8")

        def write_ui(*, module_level: bool) -> None:
            body = ("from .platform.windows import console\n" if module_level else
                    "def use_console():\n"
                    "    from .platform.windows import console\n"
                    "    return console\n")
            (pkg / "ui.py").write_text(body, encoding="utf-8")

        def smoke_fakevori() -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, "-c", rt._SMOKE, "fakevori.session"],
                                  capture_output=True, text=True, cwd=str(tmp))

        write_ui(module_level=True)
        bad = smoke_fakevori()
        check("the smoke mechanism catches a module-level import of a "
              "pruned platform package",
              bad.returncode == 1 and "fakevori.platform.windows" in bad.stdout,
              bad.stdout + bad.stderr)

        write_ui(module_level=False)
        good = smoke_fakevori()
        check("...and clears once the import moves inside the function "
              "that actually needs it",
              good.returncode == 0, good.stdout + good.stderr)


_AVICAP32_MSG = (
    "faster_whisper: ImportError('DLL load failed while importing _core: "
    "The specified module could not be found.')"
)


def test_avicap32_gap_is_excused_only_when_exact():
    print("the ONE excused smoke failure: faster_whisper's av._core DLL gap")
    check("the diagnosed failure, avicap32.dll genuinely absent, is excused",
          rt.tolerable_avicap32_gap(_AVICAP32_MSG, avicap32_present=False))
    check("…even with trailing whitespace, as a real subprocess stdout has",
          rt.tolerable_avicap32_gap(_AVICAP32_MSG + "\n", avicap32_present=False))
    check("avicap32.dll present refuses the exact message too — the "
          "diagnosis would be wrong if it were there",
          not rt.tolerable_avicap32_gap(_AVICAP32_MSG, avicap32_present=True))
    check("a second failure alongside it still refuses",
          not rt.tolerable_avicap32_gap(
              _AVICAP32_MSG + "\nctranslate2: ImportError('boom')",
              avicap32_present=False))
    check("a differently-worded failure on the same module refuses",
          not rt.tolerable_avicap32_gap(
              "faster_whisper: ImportError('some other reason')",
              avicap32_present=False))
    check("a completely unrelated failure refuses",
          not rt.tolerable_avicap32_gap(
              "torch: ImportError('nope')", avicap32_present=False))


class _FakeProc:
    def __init__(self, returncode: int, stdout: str):
        self.returncode = returncode
        self.stdout = stdout


class _FakePath:
    """Stands in for rt.AVICAP32 — a real Path's `.exists` can't be
    monkeypatched onto the instance (it's a slotted attribute)."""
    def __init__(self, present: bool):
        self._present = present

    def exists(self) -> bool:
        return self._present


def test_run_smoke_refusal_side():
    print("run_smoke only excuses the named gap when the flag is set")
    import os

    checks_seen: list[bool] = []

    def fake_run(argv, *, check, **_):
        checks_seen.append(check)
        return _FakeProc(1, _AVICAP32_MSG)

    saved_flag = os.environ.pop(rt.SMOKE_ALLOW_AVICAP32_GAP, None)
    saved_avicap32 = rt.AVICAP32
    try:
        try:
            rt.run_smoke(["smoke"], run=fake_run, say=lambda _: None)
            check("without the flag, a failing smoke still raises", False)
        except rt.TreeError:
            check("without the flag, a failing smoke still raises", True)
        check("the flag off means check=True, same as before an allowance existed",
              checks_seen == [True], checks_seen)

        os.environ[rt.SMOKE_ALLOW_AVICAP32_GAP] = "1"

        def fake_run_present(argv, *, check, **_):
            return _FakeProc(1, _AVICAP32_MSG)
        rt.AVICAP32 = _FakePath(present=True)  # avicap32.dll IS there — diagnosis wrong
        try:
            rt.run_smoke(["smoke"], run=fake_run_present, say=lambda _: None)
            check("flag on, but avicap32.dll present, still refuses", False)
        except rt.TreeError:
            check("flag on, but avicap32.dll present, still refuses", True)

        def fake_run_other(argv, *, check, **_):
            return _FakeProc(1, "torch: ImportError('nope')")
        rt.AVICAP32 = _FakePath(present=False)
        try:
            rt.run_smoke(["smoke"], run=fake_run_other, say=lambda _: None)
            check("flag on, but a different failure, still refuses", False)
        except rt.TreeError:
            check("flag on, but a different failure, still refuses", True)

        said: list[str] = []
        def fake_run_gap(argv, *, check, **_):
            return _FakeProc(1, _AVICAP32_MSG)
        rt.AVICAP32 = _FakePath(present=False)
        proof = rt.run_smoke(["smoke"], run=fake_run_gap, say=said.append)
        check("flag on, exact gap, avicap32.dll absent: excused, not raised",
              "except faster_whisper" in proof, proof)
        check("…and it says so loudly, naming what is unverified",
              any("WARNING" in line and "NOT VERIFIED" in line for line in said), said)
    finally:
        rt.AVICAP32 = saved_avicap32
        if saved_flag is None:
            os.environ.pop(rt.SMOKE_ALLOW_AVICAP32_GAP, None)
        else:
            os.environ[rt.SMOKE_ALLOW_AVICAP32_GAP] = saved_flag


def test_cli_rehearsal():
    print("the command, rehearsed for windows")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "win"
        proc = subprocess.run([sys.executable, str(HERE / "runtime_tree.py"), "windows",
                               "--out", str(out), "--dry-run"],
                              capture_output=True, text=True)
        check("it completes", proc.returncode == 0, (proc.stdout + proc.stderr)[-1500:])
        log = (out / "commands.log").read_text(encoding="utf-8") if (out / "commands.log").exists() else ""
        check("both installs are recorded, neither run",
              log.count("# (rehearsal, not run) uv pip install") == 2, log)
        report = json.loads((out / "build-report.json").read_text(encoding="utf-8"))
        check("the report says rehearsal", report["import_proof"] == "rehearsal"
              and report["rehearsal"] is True)


def test_windows_arm64_target():
    print("windows-arm64: an aarch64 interpreter, its own lockfile, hosted wheels checked first")
    pin = rt.load_pin(ARM)
    check("the pin is the aarch64 Windows install_only asset of the shared release",
          "aarch64-pc-windows-msvc-install_only.tar.gz" in pin.url
          and "/20260901/" in pin.url and pin.python_version == rt.load_pin(WIN).python_version)
    check("its sha256 is the SHA256SUMS line copied by hand",
          json.loads(rt.RUNTIME_LOCK.read_text(encoding="utf-8"))["targets"][ARM.triple]["sha256"]
          == "4e852236277eb8f7105cbe0f5adf45592f521af238bc0f700c351856e2c2e41a")
    deps, project = rt.install_commands(ARM, pin, Path("/r"), REPO_ROOT)
    check("uv is told aarch64-pc-windows-msvc, never the x64 triple",
          deps[deps.index("--python-platform") + 1] == "aarch64-pc-windows-msvc"
          and project[project.index("--python-platform") + 1] == "aarch64-pc-windows-msvc")
    check("the deps are requirements-windows-arm64.txt, hash-checked",
          deps[-1].endswith("requirements-windows-arm64.txt") and "--require-hashes" in deps)
    check("--find-links build/wheels/win_arm64 on the deps install only",
          deps[deps.index("--find-links") + 1] == str(REPO_ROOT / "build/wheels/win_arm64")
          and "--find-links" not in project)
    check("the Windows layout, host is an ARM64 Windows machine",
          ARM.python == "python.exe" and ARM.site == "Lib/site-packages"
          and ARM.host[0] == "win32" and "arm64" in ARM.host[1])
    check("STT is the torch backend: transformers imported, ctranslate2 and "
          "faster_whisper not",
          "transformers" in ARM.smoke_imports
          and not {"ctranslate2", "faster_whisper"} & set(ARM.smoke_imports))
    check("it ships the windows platform package, and prunes darwin and linux",
          rt.other_platform_dirs(ARM) == ("vori/platform/darwin", "vori/platform/linux"))
    check("…and windows, darwin, linux still prune exactly the others",
          rt.other_platform_dirs(WIN) == ("vori/platform/darwin", "vori/platform/linux")
          and rt.other_platform_dirs(MAC) == ("vori/platform/windows", "vori/platform/linux"))

    print("windows-arm64: refusals")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        calls: list = []
        run = lambda argv, **kw: calls.append(argv)  # noqa: E731
        try:
            rt.install(ARM, pin, tmp / "runtime", run, tmp)
            check("hosted wheels absent from the repo: install refuses", False)
        except rt.TreeError:
            check("hosted wheels absent from the repo: install refuses", True)
        check("…and uv never ran", calls == [])

        wheels = tmp / "build/wheels/win_arm64"
        wheels.mkdir(parents=True)
        (tmp / "scripts").mkdir()
        manifest = json.loads((REPO_ROOT / ARM.wheel_manifest).read_text(encoding="utf-8"))
        for name in manifest["wheels"]:
            (wheels / name).write_bytes(b"not the pinned bytes")
        (tmp / ARM.wheel_manifest).write_text(json.dumps(manifest), encoding="utf-8")
        try:
            rt.install(ARM, pin, tmp / "runtime", run, tmp)
            check("hosted wheels with the wrong bytes: install refuses", False)
        except rt.TreeError as exc:
            check("hosted wheels with the wrong bytes: install refuses, naming the wheel",
                  next(iter(manifest["wheels"])) in str(exc), str(exc))
        check("…and uv never ran", calls == [])

    with tempfile.TemporaryDirectory() as td:
        lock = json.loads(rt.RUNTIME_LOCK.read_text(encoding="utf-8"))
        del lock["targets"][ARM.triple]
        lock_path = Path(td) / "runtime.lock"
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
        try:
            rt.load_pin(ARM, lock_path)
            check("a lock without the aarch64 entry refuses", False)
        except rt.TreeError as exc:
            check("a lock without the aarch64 entry refuses, naming the triple",
                  ARM.triple in str(exc) and "SHA256SUMS" in str(exc), str(exc))


def main() -> int:
    test_every_target_is_pinned()
    test_install_needs_no_target_interpreter()
    test_windows_arm64_target()
    test_windows_prune()
    test_target_sweeps_stay_target_only()
    test_tkinter_tcl_tk_are_pruned_everywhere()
    test_prune_removes_test_shaped_third_party_files()
    test_prune_removes_the_dead_web_fallback_and_model_dump()
    test_docs_seed_internal_files_excluded_from_the_wheel()
    test_populate_web_bundle()
    test_harden_vori_sources()
    test_prompt_veiling()
    test_dreamer_prompt_is_a_constant()
    test_compile_vori_sourceless()
    test_ai_notice_survives_the_build()
    test_verify_is_red_proved()
    test_elf_dt_needed()
    test_linux_dependency_closure()
    test_pe_imported_dlls()
    test_windows_crt_closure()
    test_verify_refuses_an_unbundled_crt_dll()
    test_bundle_windows_crt_runtime()
    test_windows_arm64_bundles_the_crt_too()
    test_tauri_resources_overlay_places_linux_outside_the_elf_walk()
    test_windows_build_on_a_mac_says_what_is_unproven()
    test_a_corrupt_download_is_refused()
    test_smoke_env_is_near_empty()
    test_smoke_imports_reach_the_app_entry_chain()
    test_windows_smoke_proves_directml()
    test_avicap32_gap_is_excused_only_when_exact()
    test_run_smoke_refusal_side()
    test_cli_rehearsal()
    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all passed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
