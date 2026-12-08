"""`~/.vori/runtime.json` — how the app finds a checkout's Python.

onboarding design §3.1. The desktop shell has to run `python -m vori` and it
cannot guess which Python: a Finder launch inherits no shell environment, so
`$PATH` is the system's and not the user's, `$VORI_PYTHON` would never be seen,
and a system Python without vori's dependencies fails halfway through the boot
rather than at the point of choice.

So the developer path is a file. `python -m vori dev link`, run once from a
checkout, records the interpreter it is running under and the repo root that
made it importable. The shell reads it as its second candidate, after the
relocatable runtime a released build carries inside its bundle — which means
this file is a development convenience that a shipped app never consults, and
a stale one is harmless the moment the bundle exists.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .storage import paths


def runtime_json() -> Path:
    return paths.home() / "runtime.json"


def repo_root() -> Path:
    """The directory that has to be on `PYTHONPATH` for `import vori` to work —
    the parent of this package, not the package itself."""
    return Path(__file__).resolve().parent.parent


def link() -> str:
    """Write the file and return the line to print.

    `sys.executable` rather than `shutil.which("python")`: the point is to
    record *this* interpreter, the one that already imported vori, not whatever
    a fresh shell would resolve later.
    """
    home = paths.home()
    home.mkdir(parents=True, exist_ok=True)
    try:
        home.chmod(0o700)
    except OSError:
        # An existing home with different permissions is not this command's
        # business to fix, and failing here would be failing for the wrong
        # reason.
        pass

    path = runtime_json()
    body = {"python": sys.executable, "pythonpath": str(repo_root())}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)
    return (f"wrote {path}\n"
            f"  python     {body['python']}\n"
            f"  pythonpath {body['pythonpath']}\n"
            "the Ginu app will now start this checkout")


def unlink() -> str:
    path = runtime_json()
    if not path.exists():
        return f"no {path} to remove"
    path.unlink()
    return f"removed {path} — the app will look for a bundled runtime only"


def status() -> str:
    path = runtime_json()
    if not path.exists():
        return f"no {path}; run `python -m vori dev link` from a checkout"
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"{path} is unreadable: {e}"
    python = Path(body.get("python", ""))
    ok = python.is_file()
    return (f"{path}\n"
            f"  python     {python} {'' if ok else '(MISSING — re-run `dev link`)'}\n"
            f"  pythonpath {body.get('pythonpath', '')}")
