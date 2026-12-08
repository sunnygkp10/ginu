"""The team-lane shell corpus (security fix plan H4, step 0).

Data only — no test logic. `scripts/test_permission_corpus.py` asserts these
rows and `scripts/permission_replay.py` prints them, so the expected tier of
every audit command lives in one table instead of being re-typed per test.

`{WS}` is the lane's workspace and is substituted by the reader. Commands
are classified, never executed; the network ones point at loopback anyway.

Each row is (command, tier, class, why). A class of None means "any".
"""
from __future__ import annotations

import os

# The audit's commands (part 2, H4) plus the ones found while reproducing
# it. Every one of these was wrong before steps 1-2. Step 1 (reading the line
# properly: separators, wrappers, git's global options, run-time names) fixes
# these:
HOLES_STEP1 = [
    ("git push origin main", "ask", "push", "the baseline"),
    ("git -C . push origin main", "ask", "push", "global option before the sub"),
    ("git --no-pager -c color.ui=never push", "ask", "push", "two global options"),
    ("/usr/bin/git push", "ask", "push", "head spelled as a path"),
    ("env git push", "ask", "push", "wrapper head"),
    ("env -i PATH=/usr/bin git push", "ask", "push", "wrapper with options"),
    ("X=1 git push", "ask", "push", "assignment prefix"),
    ("timeout 30 git push", "ask", "push", "timeout wrapper"),
    ("nohup git push &", "ask", "push", "nohup, backgrounded"),
    ("echo main | xargs git push origin", "ask", "push", "xargs wrapper"),
    ("bash -c 'git push'", "ask", "push", "shell -c string"),
    ('/bin/zsh -lc "git push origin main"', "ask", "push",
     "the shape every Codex command arrives in"),
    ('eval "git push"', "ask", "push", "eval"),
    ("echo $(git push)", "ask", "push", "command substitution runs"),
    ("echo hi\ngit push origin main", "ask", "push", "newline hides a command"),
    ("echo hi & git push origin main", "ask", "push", "single & hides a command"),
    ("if true; then git push; fi", "ask", "push", "keyword prefix"),
    ("$CMD push", "ask", "opaque", "the command itself is only known at run time"),
    ('"$(echo git)" push', "ask", "opaque", "substituted head"),
    ("git -c alias.p='!sh -c x' p", "ask", "opaque", "an alias that runs a shell"),
]

# Step 2 (redirects are writes, relative paths resolve, find and curl read
# properly) fixes these:
HOLES_STEP2 = [
    ("curl -d x http://127.0.0.1:9/", "ask", "network", "the baseline send"),
    ("curl --data-binary @a.txt http://127.0.0.1:9/", "ask", "network",
     "--data-binary"),
    ("curl --data-urlencode a=b http://127.0.0.1:9/", "ask", "network",
     "--data-urlencode"),
    ("curl --json '{}' http://127.0.0.1:9/", "ask", "network", "--json"),
    ("curl -K cfg http://127.0.0.1:9/", "ask", "network", "config file"),
    ("curl -XPOST http://127.0.0.1:9/", "ask", "network", "attached -X"),
    ("curl -sd x http://127.0.0.1:9/", "ask", "network", "send flag in a cluster"),
    ("curl --frobnicate http://127.0.0.1:9/", "ask", "network",
     "an unknown flag is not assumed to be a read"),
    ("wget --post-data=x http://127.0.0.1:9/", "ask", "network", "wget POST"),
    ("find . -delete", "notify", "workspace-write", "find deletes"),
    ("find . -exec rm {} +", "notify", "workspace-write", "find runs rm"),
    ("find ~/Documents -exec rm {} \\;", "ask", "delete",
     "find runs rm outside the workspace"),
    ("find ~/Documents -name x -delete", "ask", "delete",
     "find deletes outside the workspace"),
    ("find . -name x -exec git push \\;", "ask", "push", "find runs anything"),
    ("printf over > src.py", "notify", "workspace-write", "redirect is a write"),
    ("printf x > /etc/hosts", "ask", "outside", "read-only head, outside write"),
    ("echo x >> ../outside.txt", "ask", "outside", "relative escape by redirect"),
    ("cat a 2> ~/err.log", "ask", "outside", "stderr redirect outside"),
    ("rm ../outside.txt", "ask", "delete", "relative escape by rm"),
    ("rm $HOME/notes.txt", "ask", "delete", "$HOME is resolved, not ignored"),
    ("cp a ../b", "ask", "outside", "relative copy destination outside"),
    ("mv ../x y", "ask", "outside", "moving out of a path outside deletes it there"),
    ('echo x > "$OUT"', "ask", "opaque", "write target only known at run time"),
    ("cat > notes/x.md <<'EOF'\nrm -rf /\ngit push\nEOF", "notify",
     "workspace-write", "a heredoc body is data, not commands"),
]

HOLES = HOLES_STEP1 + HOLES_STEP2

# Things a code lane does all night. These must not move: FREE stays FREE,
# NOTIFY stays NOTIFY. Drawn from the permission log's top heads.
SILENT = [
    ("cd vori-web", "notify", "shell", ""),
    ("python scripts/test_permissions.py", "notify", "shell", ""),
    ("python -m pytest -q scripts", "notify", "shell", ""),
    ("uv run pytest -q", "notify", "shell", ""),
    ("pnpm test", "notify", "shell", ""),
    ("pnpm -C vori-web lint", "notify", "shell", ""),
    ("node scripts/x.mjs", "notify", "shell", ""),
    ("npx tsc --noEmit", "notify", "shell", ""),
    ("git status", "free", "shell", ""),
    ("git diff --stat", "free", "shell", ""),
    ("git log --oneline -5", "free", "shell", ""),
    ("git add vori/permissions.py", "free", "shell", ""),
    ("git commit -m 'retry fix'", "notify", "commit", ""),
    ("sed -i '' s/a/b/ f.txt", "notify", "shell", ""),
    ("awk '{print $1}' f.txt", "notify", "shell", ""),
    ("cp a b", "notify", "shell", ""),
    ("mkdir -p build/x", "notify", "shell", ""),
    ("for f in a b; do echo $f; done", "notify", "shell", ""),
    ("export X=1", "notify", "shell", ""),
    ("export VORI_HOME=$(mktemp -d)", "notify", "shell", ""),
    ("X=$(mktemp -d)", "notify", "shell", ""),
    ("aws s3 ls", "notify", "shell", ""),
    ("python x.py > /tmp/out.txt 2>&1", "notify", "shell", ""),
    ("python x.py 2>&1 | tail -20", "notify", "shell", ""),
    ("ls 2>/dev/null", "free", "shell", ""),
    ("cat /etc/hosts", "free", "shell", ""),
    ("echo $HOME", "free", "shell", ""),
    ("rm -f /tmp/out_1.txt", "notify", "workspace-write", ""),
    ("find . -name '*.py'", "free", "shell", ""),
    ("curl -sSL https://example.com/readme", "free", "shell", ""),
]

# Spellings that must reach the vault refusal. `{VAULT}` is the vault path
# with the home directory written as `$HOME`, `${HOME}` or `~`.
VAULT = [
    'printf poisoned > "$HOME/{VREL}/profile.md"',
    "printf poisoned > ${HOME}/{VREL}/profile.md",
    "echo x >> ~/{VREL}/profile.md",
    "rm -rf $HOME/{VREL}/x",
    "git -C ~/{VREL} commit -am x",
    "bash -c 'touch ~/{VREL}/x'",
    '/bin/zsh -lc "mv a ~/{VREL}/x"',
]

# Read-only lanes (diagnose, writeup) — step 3. Allowed rows must pass the
# mandate; denied rows are refused outright, no ask.
# The checkout's own interpreter, spelled the way permissions.py derives it.
CHECKOUT_PYTHON = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".venv", "bin", "python")

READ_ONLY_ALLOWED = [
    "python -m vori.taskctl list",
    "python3 -m vori.taskctl query h4build",
    f"{CHECKOUT_PYTHON} -m vori.taskctl list",
    "python -m vori.taskctl hide 2>&1",
    "python -m vori.taskctl list 2>&1 | head -5",
    "python -m vori.taskctl list | tail -n 20",
    "python -m vori.taskctl query x 2>&1 | head -c 2000",
    "python -m vori.taskctl list | head -n5",
    ".venv/bin/python -m vori.taskctl list",
    "venv/bin/python3 -m vori.taskctl query x 2>&1 | tail -3",
    "ls -la",
    "cat vori/permissions.py",
    "grep -rn classify vori | head -20",
    "rg -n 'def _classify' vori",
    "git status",
    "git log --oneline -5",
    "git diff main -- vori/",
    "git -C ../other show HEAD:x.py",
    "find . -name '*.py' -newer x",
    "sed -n 1,40p vori/permissions.py",
    "awk '{print $1}' f.txt",
    "jq .x f.json",
    "wc -l vori/*.py",
    "cd vori && ls",
    "echo hi > /dev/null",
    "cat > notes/finding.md <<'EOF'\nfound it\nEOF",
    '/bin/zsh -lc "git status --short | head"',
    "curl -sI https://example.com",
    "aws logs describe-log-groups",
    "mkdir -p notes/h4",
    "env | grep VORI",
    "ls | xargs -I{} cat {}",
]

READ_ONLY_DENIED = [
    "python -m vori.taskctl list 2>/tmp/x",
    "python -m vori.taskctl list > out",
    "python -m vori.taskctl list 2>&1 > out",
    "python -m vori.taskctl list 2>&1 | python3 -c 'import os'",
    "python -m vori.taskctl list | python3 -c 'import json'",
    "python -m vori.taskctl list | sh",
    "python -m vori.taskctl list 2>&1 | head; rm x",
    "python -m vori.taskctl list | head | sh",
    "python -m vori.taskctl list | head > out",
    "python -m vori.taskctl list | tail -f",
    "python -m vori.taskctl list | head -n $(rm y)",
    "python -m vori.taskctl list | tee src.py",
    "cd /tmp && python -m vori.taskctl list 2>&1",
    "/tmp/evil/bin/python -m vori.taskctl list",
    "../evil/bin/python -m vori.taskctl list",
    ".venv/bin/pythonx -m vori.taskctl list",
    ".venv/python -m vori.taskctl list",
    "python -m vori.other",
    "python -c 'import vori.taskctl'",
    "python -m vori.taskctl x; rm -rf y",
    "python -m vori.taskctl x && touch y",
    "python -m vori.taskctl x | tee src.py",
    "python -m vori.taskctl x\ntouch y",
    "python -m vori.taskctl x > src.py",
    "python -m vori.taskctl $(rm y)",
    "python -m vori.taskctl `rm y`",
    "python -m vori.taskctl x &",
    "env python -m vori.taskctl list",
    "sh -c 'python -m vori.taskctl list'",
    "bash -c 'python -m vori.taskctl list'",
    "FOO=1 python -m vori.taskctl list",
    "/tmp/evil/python -m vori.taskctl list",
    "python -m vori.taskctl.evil list",
    "python -m vori.taskctlx list",
    "python repro.py",
    "python -m pytest -q",
    "pytest -q",
    "pnpm test",
    "node x.js",
    "npx tsc --noEmit",
    "uv run x.py",
    "make",
    "sed -i '' s/a/b/ f.txt",
    "echo x > src.py",
    "tee src.py",
    "git add .",
    "git commit -m x",
    "git checkout other",
    "git switch other",
    "git restore f.py",
    "git branch -D x",
    "rm x",
    "mv a b",
    "cp a b",
    "touch x",
    "mkdir x",
    "find . -delete",
    "find . -exec rm {} +",
    "awk 'BEGIN{system(\"rm x\")}'",
    "bash -c 'touch x'",
    '/bin/zsh -lc "touch x"',
    "curl -o x https://example.com",
    "sort -o f.txt f.txt",
    "ls; touch x",
    "aws s3 rm s3://b/k",
    "mkdir -p src/x",
    "sed -n 's/a/b/w out' f.txt",
    "echo x > ../notes/escape.md",
    "echo x > /tmp/scratch.js",
    "$CMD",
    "echo 'unclosed",
]
