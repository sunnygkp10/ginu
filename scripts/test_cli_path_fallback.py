"""GUI-launched app (minimal PATH): codex/gemini/claude in an npm global bin
must resolve; Windows .cmd shims; the login-shell merge is fail-soft."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from vori import cli_discovery
from vori.onboarding import pathprobe

failed = 0


def check(name, got, want):
    global failed
    ok = got == want
    failed += 0 if ok else 1
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))


def main() -> int:
    real_which, real_plat, env = shutil.which, sys.platform, dict(os.environ)
    tmp = tempfile.TemporaryDirectory()
    try:
        root = tmp.name
        home = os.path.join(root, "home")
        os.makedirs(home)
        os.environ["HOME"] = home
        os.environ["PATH"] = "/usr/bin:/bin"
        shutil.which = lambda n: None
        cli_discovery.reset_for_tests()

        # custom npm prefix reported by `npm prefix -g`
        prefix = os.path.join(root, "npmprefix")
        gbin = os.path.join(prefix, "bin")
        os.makedirs(gbin)
        cli_discovery._NPM_PREFIX[:] = [prefix]
        for n in ("codex", "gemini", "agy", "claude"):
            p = os.path.join(gbin, n)
            open(p, "w").close()
            os.chmod(p, 0o755)
        for n in ("codex", "gemini", "claude"):
            check(f"minimal PATH: {n} in npm global bin resolves",
                  cli_discovery.resolve_binary(n), os.path.join(gbin, n))
        os.remove(os.path.join(gbin, "gemini"))
        check("agy (Gemini's other binary) resolves when gemini is absent",
              cli_discovery.resolve_binary("agy"), os.path.join(gbin, "agy"))
        open(os.path.join(gbin, "gemini"), "w").close()
        os.chmod(os.path.join(gbin, "gemini"), 0o755)
        check("resolved codex dir is exposed so its node can be found",
              gbin in os.environ["PATH"].split(":"), True)
        check("kiro still gets no fallback", cli_discovery._fallback_candidates("kiro"), [])

        # ~/.npm-global default, no npm reachable
        os.environ["PATH"] = "/usr/bin:/bin"
        cli_discovery._NPM_PREFIX[:] = [""]
        ng = os.path.join(home, ".npm-global", "bin")
        os.makedirs(ng)
        p = os.path.join(ng, "codex")
        open(p, "w").close()
        os.chmod(p, 0o755)
        check("~/.npm-global/bin/codex resolves", cli_discovery.resolve_binary("codex"), p)
        check("gemini absent stays None", cli_discovery.resolve_binary("gemini"), None)

        # Windows .cmd shims
        sys.platform = "win32"
        appdata = os.path.join(root, "AppData")
        os.makedirs(os.path.join(appdata, "npm"))
        os.environ["APPDATA"] = appdata
        os.environ["USERPROFILE"] = home
        for n in ("codex", "gemini"):
            open(os.path.join(appdata, "npm", n + ".cmd"), "w").close()
            check(f"windows: {n}.cmd in %APPDATA%\\npm resolves",
                  cli_discovery.resolve_binary(n), os.path.join(appdata, "npm", n + ".cmd"))
        sys.platform = real_plat

        # bootstrap: login-shell PATH merged, failures soft
        os.environ["PATH"] = "/usr/bin:/bin"
        extra = os.path.join(root, "nvm", "bin")
        os.makedirs(extra)
        got = pathprobe.bootstrap_environ(login_shell=lambda: f"/usr/bin:{extra}")
        check("login-shell PATH merged into os.environ",
              extra in os.environ["PATH"].split(":"), True)
        os.environ["PATH"] = "/usr/bin"

        def boom():
            raise OSError("no shell")
        pathprobe.bootstrap_environ(login_shell=boom)
        check("a failing login shell leaves PATH intact",
              "/usr/bin" in os.environ["PATH"].split(":"), True)
        os.environ["SHELL"] = "/nonexistent/shell"
        check("real probe with a missing shell fails soft", pathprobe._login_shell_path(), "")
        os.environ["SHELL"] = "/bin/sh"
        check("real probe returns a PATH string", bool(pathprobe._login_shell_path()), True)
    finally:
        shutil.which = real_which
        sys.platform = real_plat
        os.environ.clear()
        os.environ.update(env)
        tmp.cleanup()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
