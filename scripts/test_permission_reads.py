#!/usr/bin/env python3
"""A command is only free when every option on it is known to be a read.

A read command can be told to run a program or write a file by an option, by
an assignment in front of it, by a path in its name, or by words the shell
fills in. None of those may pass as free (vori/shell_reads.py). Commands here
are classified, never run.

Run:  python scripts/test_permission_reads.py
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori import permissions as P  # noqa: E402

# As in test_permission_corpus.py: not under a scratch root.
WS = os.path.expanduser("~/.vori/worktrees/corpus-ws-does-not-exist")

# Runs a program or writes a file, through an option nothing vouches for.
ASKS = [
    "git fetch --upload-pack=./x .", "git fetch --upload-pac=./x origin",
    "git fetch --upload-pack ./x origin", "git fetch ext::./x",
    "git -c core.fsmonitor=./x status", "git -ccore.fsmonitor=./x status",
    "git --config-env=core.fsmonitor=X status", "git --exec-path=. status",
    "git --git-dir=x status", "git -p log", "git --paginate log",
    "git diff --output=x", "git diff --outpu=x", "git log --output x",
    "git diff --ext-diff", "git show --textconv HEAD", "git add -e",
    "rg --pre ./x foo", "rg --pre=./x foo", "rg --hostname-bin=./x foo",
    "rg -z foo", "fd -Hx ./x", "fd --exec=./x", "find . -frobnicate",
    "less '+!./x' f", "less -o out f", "file -C -m x", "date 010100002030",
    "date -s x", "printf -v PATH x", "hostname other", "nm --plugin ./x f",
    "curl -H @f https://example.com", "curl --header @f https://example.com",
    "curl --url-query @f https://example.com",
    "curl --etag-compare f https://example.com",
    "curl -w '%output{x}' https://example.com",
    "wget -e use_askpass=./x https://example.com",
    "http --session=./x example.com", "http example.com X:@f",
    # a name that is not the command it looks like
    "./ls", "bin/cat f", "/tmp/x/git status", "../rg foo", "./find .",
    "/tmp/x/curl https://example.com", "/tmp/x/env ls", "./xargs ls",
    "/tmp/x/sh -c ls",
    # an environment that changes what it does
    "GIT_SSH_COMMAND=./x git fetch", "PATH=x ls", "env PATH=x ls",
    "LD_PRELOAD=./x cat f", "PAGER=./x git log", "env -P x ls",
    "PATH=x bash -c ls", "X=1 eval ls",
]

# Not free, and no worse than any other command run in the project.
NOTIFIES = [
    "git checkout -- .", "git checkout main", "git switch x", "git restore .",
    "git stash", "git stash clear", "git stash drop", "git branch new",
    "git branch -D x", "git remote add x y", "git remote set-url x y",
    "git fetch origin a:b", "git remote update",
    # options filled in when it runs
    "rg $OPTS foo", 'rg "$OPTS" foo', "rg $(cat opts) foo", "rg foo *",
    "rg {--pre=./x,foo} .", "rg $'\\x2d\\x2dpre=./x' foo", "git diff *.py",
    'rg $"--pre=./x" foo', "find * -name x", "curl $ARGS",
    "ls | xargs rg foo", "ls | xargs git fetch", "ls | xargs find",
    # downloads into the project
    "curl -O https://example.com/a", "curl --remote-name https://example.com/a",
    "wget https://example.com/a",
    # any script, whatever its arguments say
    "sh x.sh taskctl commands", "python x.py taskctl commands",
    "python x.py taskctl memory search", "./taskctl commands",
]

# Elsewhere in the family: never free, and they were not before.
NEVER_FREE = [
    "find . -exec ./x {} +", "find . -execdir ./x {} +", "find . -fprint x",
    "fd -x ./x", "sed e f", "awk 'BEGIN{system(\"./x\")}'", "tar -xf a.tar",
    "tar --to-command=./x -xf a", "sort -o x f", "sort --compress-program=./x f",
    "env -S './x'", "xargs ./x", "man -P ./x ls", "nice ./x",
]

# The everyday reads, which must stay silent.
FREE = [
    "git status", "git status --short --branch", "git status -sb",
    "git --no-pager log --oneline -5", "git -C sub status",
    "git -c color.ui=never diff", "git diff --stat HEAD~2 -- vori/",
    "git diff -U5 main...HEAD", "git diff --cached --name-only",
    "git log -p -S needle --since=2.weeks", "git log --format=%H -n 3",
    "git log --graph --all --decorate", "git show HEAD:a.py",
    "git show --stat -M HEAD", "git branch", "git branch -a", "git branch -vv",
    "git branch --show-current", "git branch --list 'x*'", "git remote -v",
    "git remote get-url origin", "git stash list", "git stash show -p",
    "git fetch", "git fetch origin", "git fetch --all --prune",
    "git fetch origin main", "git add -A", "git add a.py", "/usr/bin/git status",
    "rg -n 'def x' vori", "rg -il --glob '*.py' --hidden x", "rg -A3 -B 3 x f",
    "rg -n -- \"$PAT\" src", "rg '*x' f", "rg x src/*.py",
    "grep -rn --include=*.py x .", "ls -la *", "cat $F", "/bin/ls", "head -n 5 f",
    "fd -e py x", "find . -name '*.py' -type f -not -path '*/x/*'",
    "find . -mtime -7 -maxdepth 2 -print0", "find . -name x -exec cat {} +",
    "ls | xargs cat", "timeout 5 ls", "date", "date +%s", "date -u +%F",
    "date -r 1 +%F", "less -N f", "file f", "env", "LC_ALL=C ls", "NO_COLOR=1 rg x",
    "GIT_PAGER=cat git log", "env TZ=UTC date", "curl -sSL https://example.com",
    "curl -sI https://example.com", "curl -s -H 'A: b' https://example.com",
    "curl -s -o /dev/null -w '%{http_code}' https://example.com",
    "wget -qO- https://example.com", "http GET example.com",
    "python -m vori.taskctl commands", "python3 -m vori.taskctl memory search x",
    "bash -lc 'git status --short | head'",
]

READ_ONLY_REFUSED = [
    "git -c core.fsmonitor=./x status", "git grep -O./x y",
    "git config edit", "git log --output=x", "git cat-file --textconv HEAD:x",
    "rg --pre ./x y", "ag --pager ./x y", "tree -o x", "yq -i .x f",
    "sort -ox f", "sort --compress-program=./x f", "less '+!./x' f",
    "xxd a b", "./cat f", "GIT_SSH_COMMAND=./x git fetch", "PATH=x ls",
    "export PATH=x; ls", "PATH=x; ls", "ls | xargs rg y", "ls | xargs git show",
    "sed -n 1etouch f", "sed '1e touch x' f", "sed 's/a/b/e' f",
    "sed -f x f", "sed --in-plac s/a/b/ f", "sed 's|a|b|w x' f",
    "awk -f x f", "awk 'BEGIN{print \";\" > \"x\"}'",
    "awk 'BEGIN{f=\"sys\" \"tem\"; @f(\"x\")}'", "awk '{print | \"sh\"}' f",
    "awk -l x f", "gawk --load=x f", "man -P ./x ls", "tar -xf a",
]

READ_ONLY_ALLOWED = [
    "sed -n 1,40p f", "sed -n '/a/,/b/p' f", "sed 's/a/b/g; s/c/d/' f",
    "sed -n '$p' f", "sed -e s/a/b/ -e '/x/d' f", "sed '1!G;h;$!d' f",
    "awk '{print $1}' f", "awk -F: '$3 > 5 {print $1}' f",
    "awk 'NR>=2 && NR<=5' f", "sort -k2,2nr -t, f", "sort -u f | uniq -c",
    "tree -L 2", "rg -n x | sort | head -5", "SHA=$(git rev-parse HEAD); git show $SHA:a",
    "git grep -n x", "git blame -L 1,5 f", "git config --get user.name",
    "git ls-files '*.py'", "git rev-parse --show-toplevel", "git tag -l",
    "ls | xargs wc -l", "date -u", "base64 -d f", "yq .x f", "xxd f",
]


def tier(cmd: str) -> str:
    return P.classify("Bash", {"command": cmd}, WS).tier


class Reads(unittest.TestCase):
    def each(self, cmds, want):
        for c in cmds:
            with self.subTest(c):
                want(c)

    def test_an_option_nothing_vouches_for_asks(self):
        self.each(ASKS, lambda c: self.assertEqual(tier(c), P.ASK))

    def test_a_change_to_the_project_is_not_a_read(self):
        self.each(NOTIFIES, lambda c: self.assertEqual(tier(c), P.NOTIFY))

    def test_the_rest_of_the_family_is_never_free(self):
        self.each(NEVER_FREE, lambda c: self.assertNotEqual(tier(c), P.FREE))

    def test_everyday_reads_stay_silent(self):
        self.each(FREE, lambda c: self.assertEqual(tier(c), P.FREE))

    def test_every_one_of_them_reaches_the_user_in_ask_mode(self):
        for c in ASKS + NOTIFIES + NEVER_FREE:
            with self.subTest(c):
                d = P.classify("Bash", {"command": c}, WS)
                self.assertEqual(P.policy(P.ASK_MODE, d), P.USER)
                self.assertEqual(P.policy(P.READ_ONLY, d), P.DENY)

    def test_a_repository_inside_the_project_is_not_trusted_to_configure_git(self):
        import tempfile
        with tempfile.TemporaryDirectory() as ws:
            bare = Path(ws, "x")
            (bare / "objects").mkdir(parents=True)
            (bare / "HEAD").write_text("ref: refs/heads/main\n")
            for c in ("git -C x status",):
                self.assertEqual(P.classify("Bash", {"command": c}, ws).tier, P.ASK)
            d = P.classify("Bash", {"command": "git status", "cwd": str(bare)}, ws)
            self.assertEqual(d.tier, P.ASK)

    def test_a_read_only_role_is_refused_them(self):
        self.each(READ_ONLY_REFUSED,
                  lambda c: self.assertIsNotNone(P.read_only_shell_refusal(c, WS)))
        for c in ASKS:
            with self.subTest(c):
                self.assertIsNotNone(P.read_only_shell_refusal(c, WS))

    def test_a_read_only_role_keeps_its_reads(self):
        self.each(READ_ONLY_ALLOWED,
                  lambda c: self.assertIsNone(P.read_only_shell_refusal(c, WS)))


if __name__ == "__main__":
    unittest.main()
