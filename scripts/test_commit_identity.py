"""Harness commits are authored by whoever git resolves for the repo; the
vori identity appears only when git has none, and is never written to config."""
import os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from vori import branches  # noqa: E402
from vori.storage import git as sgit  # noqa: E402

fails = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


def git(root, *a, env=None):
    return subprocess.run(["git", "-C", root, *a], capture_output=True, text=True,
                          env=env).stdout.strip()


home = tempfile.mkdtemp()
env_base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
env_base.update(HOME=home, XDG_CONFIG_HOME=home, GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL=os.path.join(home, "gitconfig"))
os.environ.clear(); os.environ.update(env_base)


def repo(name, email=None):
    r = tempfile.mkdtemp()
    git(r, "init", "-q", "-b", "main")
    if email:
        git(r, "config", "user.name", name)
        git(r, "config", "user.email", email)
    return r


def author(r):
    return git(r, "log", "-1", "--format=%an <%ae>|%cn <%ce>|%B")


# 1. repo identity wins, even when the first attempt fails (rejecting hook)
r = repo("Example Developer", "robin@example.com")
hook = os.path.join(r, ".git", "hooks", "pre-commit")
open(hook, "w").write("#!/bin/sh\nexit 1\n"); os.chmod(hook, 0o755)
open(os.path.join(r, "f"), "w").write("x")
ok, _ = branches.commit_all(r, "uncommitted work at finish")
a = author(r)
check("rescue commit past a rejecting hook keeps the repo identity",
      ok and a.startswith("Example Developer <robin@example.com>|Example Developer <robin@example.com>"))
check("no Co-Authored-By / generated-with trailer",
      "Co-Authored" not in a and "enerated with" not in a)

# 2. global identity is used when the repo has none
open(os.path.join(home, "gitconfig"), "w").write("[user]\n\tname = Glob\n\temail = g@example.com\n")
r = repo("x")
open(os.path.join(r, "f"), "w").write("x")
branches.commit_all(r, "m")
check("global identity used", author(r).startswith("Glob <g@example.com>"))
os.remove(os.path.join(home, "gitconfig"))

# 3. nothing configured at all: vori fallback, logged, config untouched
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_AUTHOR_NAME"] = ""  # placeholder removed below
del os.environ["GIT_AUTHOR_NAME"]
r = repo("x")
git(r, "config", "user.useConfigOnly", "true")
open(os.path.join(r, "f"), "w").write("x")
import logging
msgs = []
h = logging.Handler(); h.emit = lambda rec: msgs.append(rec.getMessage())
logging.getLogger("vori.storage.git").addHandler(h)
ok, _ = branches.commit_all(r, "m")
check("fallback commits when git has no identity",
      ok and author(r).startswith("vori <vori@localhost>"))
check("fallback is logged", any("no identity" in m for m in msgs))
check("fallback never written to repo config",
      git(r, "config", "--local", "user.email") == "")

# 4. the storage-layer commit too
r = repo("Example Developer", "robin@example.com")
open(os.path.join(r, "f"), "w").write("x")
sgit.add(Path(r)); sgit.commit(Path(r), "m")
check("storage.git.commit uses the repo identity",
      author(r).startswith("Example Developer <robin@example.com>"))

sys.exit(1 if fails else 0)
