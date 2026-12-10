#!/usr/bin/env python3
"""The PreToolUse hook that holds review leases (state/42).

Runs inside a Claude Code CLI process vori spawned — any workdir, any
Python, NO vori imports: stdlib only, fail-open everywhere. A hook that
can't reach vori must never strand a worker; the lease is a cooperative
lock, not a security boundary (spec §6.4).

Contract (proved by scripts/spike_pretooluse.py on CLI 2.1.238):
- stdin: the hook input JSON; the file being written is
  tool_input.file_path.
- env: VORI_LEASE_PORT — the state server's port; VORI_LEASE_ID — the
  caller's lease id, present only on processes the review session itself
  spawned (passed down like a session token, never prompt text).
- On deny: print the modern hook schema with the readable reason. On
  allow: print nothing.
- A `Bash` call (the main brain's hooks only, vscode design T15) is
  forwarded as `cmd` and the hook's `cwd` when it could be a `git merge`
  or `git pull` — the merge into a checkout a VS Code chat is working in.
  Everything else never leaves this process.
"""

import json
import os
import sys
import urllib.parse
import urllib.request


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    tool_input = payload.get("tool_input") or {}
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    cmd = tool_input.get("command") or ""
    port = os.environ.get("VORI_LEASE_PORT", "")
    if not port:
        return 0
    if path:
        query = {"path": path, "lease": os.environ.get("VORI_LEASE_ID", "")}
    elif isinstance(cmd, str) and "git" in cmd and (
            "merge" in cmd or "pull" in cmd):
        query = {"cmd": cmd, "cwd": payload.get("cwd") or os.getcwd()}
    else:
        return 0
    try:
        q = urllib.parse.urlencode(query)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/lease-check?{q}",
            headers={"X-Vori-Key": os.environ.get("VORI_LEASE_KEY", "")})
        with urllib.request.urlopen(req, timeout=2) as r:
            verdict = json.load(r)
    except Exception:
        return 0        # vori unreachable → fail open, always
    if verdict.get("allow", True):
        return 0
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": verdict.get(
            "reason", "This file is under review — work on something else."),
    }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
