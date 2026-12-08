#!/bin/zsh
# `vm` and `run/engine.json` (VS Code design §2.1, T4).
#
# Before this landed, `vm` reaped every process whose command line matched
# `-m vori` the moment nothing answered on 8765 — including a headless
# engine that had started seconds ago and simply hadn't bound the socket
# yet (`vm:94-125` at the design's own citation). `vm` now reads
# `run/engine.json`, and skips the pid it names IF that pid is actually
# alive; a dead pid (left behind by a crash) is reaped exactly as before —
# not exercised here, since a dead pid reaping exactly as before is just
# the pre-T4 behaviour, unchanged.
#
# This never touches the real `-m vori` pattern or the real port 8765: two
# dummy `sleep` processes stand in for "vori" via `exec -a`, tagged with a
# marker unique to this run, and `vm`'s own test-only seams
# (`VORI_VM_PROC_PATTERN`, `VORI_VM_TEST_PORT`, `VORI_VM_TEST_STOP_AFTER_REAP`
# — see `vm`'s own comments, right above the reap block and around
# `vori_session_answers`) point the real reap block at that marker and a
# definitely-unbound port instead. Safe to run on a machine with a real
# vori already running on 8765.
#
# Run:  scripts/test_vm_engine_skip.sh

set -u
HERE="${0:A:h}"
ROOT="${HERE:h}"
VM="$ROOT/vm"

FAILS=0

# `ok` is "true" or "false" — spelled out, never a bare exit code, so a
# caller can't accidentally pass a raw $? (0 = success there, backwards
# from a shell truth test) and get a silently inverted result.
check() {
  local ok="$1" what="$2"
  if [[ "$ok" == "true" ]]; then
    print -P "  %F{green}✓%f $what"
  else
    print -P "  %F{red}✗%f $what"
    FAILS=$((FAILS + 1))
  fi
}

alive() { kill -0 "$1" 2>/dev/null; }

print "\n\033[1mvm skips a live pid named in run/engine.json (design.md §2.1, T4)\033[0m\n"

# `vm` hardcodes PY="$HERE/.venv/bin/python", relative to the script's own
# directory — this worktree has no .venv (the shared env is on PATH
# instead), so give it one, gitignored and reversible.
CREATED_VENV_LINK=false
if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  mkdir -p "$ROOT/.venv/bin"
  ln -s "$(command -v python)" "$ROOT/.venv/bin/python"
  CREATED_VENV_LINK=true
fi

SCRATCH="$(mktemp -d)"
TAG="vori-testfake-$$"
LIVE_PID=""
UNLISTED_PID=""

cleanup() {
  [[ -n "$LIVE_PID" ]] && kill -KILL "$LIVE_PID" 2>/dev/null
  [[ -n "$UNLISTED_PID" ]] && kill -KILL "$UNLISTED_PID" 2>/dev/null
  rm -rf "$SCRATCH"
  if [[ "$CREATED_VENV_LINK" == "true" ]]; then
    rm -f "$ROOT/.venv/bin/python"
    rmdir "$ROOT/.venv/bin" "$ROOT/.venv" 2>/dev/null
  fi
}
trap cleanup EXIT

# A definitely-unbound port, so `vori_session_answers` (pinned to this via
# the VORI_VM_TEST_PORT seam) says no, and `vm` falls through to the reap
# block instead of announcing "the app owns it" and exiting before it.
FREE_PORT="$("$ROOT/.venv/bin/python" -c '
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
')"

zsh -c "exec -a '$TAG live' sleep 60" &
LIVE_PID=$!
zsh -c "exec -a '$TAG unlisted' sleep 60" &
UNLISTED_PID=$!
sleep 0.3   # let both actually exec before vm greps for them

if alive "$LIVE_PID"; then check true "the dummy 'live' process is running before vm runs ($LIVE_PID)"
else check false "the dummy 'live' process is running before vm runs ($LIVE_PID)"; fi
if alive "$UNLISTED_PID"; then check true "the dummy 'unlisted' process is running before vm runs ($UNLISTED_PID)"
else check false "the dummy 'unlisted' process is running before vm runs ($UNLISTED_PID)"; fi

mkdir -p "$SCRATCH/run"
cat > "$SCRATCH/run/engine.json" <<EOF
{"pid": $LIVE_PID, "boot": "test-boot", "state": "starting"}
EOF

VORI_HOME="$SCRATCH" \
VORI_VM_PROC_PATTERN="$TAG" \
VORI_VM_TEST_PORT="$FREE_PORT" \
VORI_VM_TEST_STOP_AFTER_REAP=1 \
  "$VM" >/tmp/vm-engine-skip-out.$$ 2>&1
VM_EXIT=$?

sleep 0.3   # SIGTERM/SIGKILL are async; give the unlisted process a moment to die

if [[ "$VM_EXIT" == "0" ]]; then
  check true "vm ran to its test-only early exit cleanly (exit $VM_EXIT)"
else
  check false "vm ran to its test-only early exit cleanly (exit $VM_EXIT)"
  cat /tmp/vm-engine-skip-out.$$
fi

SURVIVE_MSG="the pid named in engine.json survives (mutation: drop the engine.json read, or the STALE=(\${STALE:#\$LIVE_ENGINE_PID}) filter)"
if alive "$LIVE_PID"; then check true "$SURVIVE_MSG"; else check false "$SURVIVE_MSG"; fi

REAP_MSG="the pid NOT named in engine.json is still reaped (mutation: skip reaping entirely instead of filtering out just the live one)"
if alive "$UNLISTED_PID"; then check false "$REAP_MSG"; else check true "$REAP_MSG"; fi

rm -f "/tmp/vm-engine-skip-out.$$"

N=5
PASSED=$((N - FAILS))
print "\n  ${PASSED}/${N} passed"
if [[ $FAILS -gt 0 ]]; then
  print "\033[31m${FAILS} FAILED\033[0m"
fi
print ""
exit $(( FAILS > 0 ? 1 : 0 ))
