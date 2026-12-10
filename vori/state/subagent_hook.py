#!/usr/bin/env python3
"""The PreToolUse hook on a VS Code tab's sub-agent tool (vscode design §13.3).

Runs inside a Claude Code CLI process vori spawned — any workdir, any
Python, NO vori imports: stdlib only, and fail-open like `lease_hook`: a hook
that can't reach vori must never strand a worker.
Contract (proved by the T3 spike, CLI 2.1.x):
- stdin: the hook input JSON. `tool_name` is `Agent` (the init list says
  `Task`); `tool_input.run_in_background` is always present and
  `tool_input.model` only when set; `tool_use_id` names the call, and
  `prompt_id` the turn.
- env: VORI_LEASE_PORT — the state server's port; VORI_LEASE_ID — the tab's
  lease id. A caller with none is not a tab, and the server says so.
- On deny: print the modern hook schema with the readable reason. On
  allow: print nothing.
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
    port = os.environ.get("VORI_LEASE_PORT", "")
    if not port:
        return 0
    tool_input = payload.get("tool_input") or {}
    query = {
        "lease": os.environ.get("VORI_LEASE_ID", ""),
        "background": "1" if tool_input.get("run_in_background") else "0",
        "model": str(tool_input.get("model") or ""),
        "id": str(payload.get("tool_use_id") or ""),
        "turn": str(payload.get("prompt_id") or ""),
        "nested": "1" if payload.get("agent_id") else "0",
    }
    try:
        q = urllib.parse.urlencode(query)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/subagent-check?{q}",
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
            "reason", "Sub-agents aren't available here."),
    }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
