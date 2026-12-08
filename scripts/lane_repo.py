"""For tests that spawn lanes without caring where: since workspace-boundaries
T7 a lane with nothing bound is refused with "Which repo should this go
in?" rather than run in the launch folder, so a test that just needs a lane
names a throwaway repo explicitly — the same `--repo` a person would pass.
"""
from __future__ import annotations

import subprocess
import tempfile


def temp_repo() -> str:
    """A fresh git repo with one commit, in a temp folder."""
    root = tempfile.mkdtemp()
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t"),
                 ("config", "user.name", "t"),
                 ("commit", "-q", "--allow-empty", "-m", "seed")):
        subprocess.run(["git", "-C", root, *args], check=True,
                       capture_output=True)
    return root


def bind(pool, repo: str | None = None) -> str:
    """Make every spawn through `pool` (including `run_queued`'s) default to
    `--repo <repo>`. Returns the repo. A caller's own `repo=`/`store=`
    still wins."""
    repo = repo or temp_repo()
    spawn = pool.spawn

    def bound(*a, **kw):
        if not kw.get("store") and not kw.get("repo"):
            kw["repo"] = repo
        return spawn(*a, **kw)

    pool.spawn = bound
    return repo
