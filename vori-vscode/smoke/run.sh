#!/bin/sh
# Smoke run of the packaged extension in a real, isolated VS Code (its own
# user-data and extensions dirs; the user's VS Code and vori are untouched).
# Unpacks the VSIX built by `pnpm package`, points it at a fake vori on its
# own port, and checks activation, the iframe relay, `open` and
# `confirmPaths` end to end. Opens a VS Code window for ~15 s. macOS only.
#
#   pnpm package && sh smoke/run.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(dirname "$HERE")
PORT=18766
CODE_BIN="/Applications/Visual Studio Code.app/Contents/MacOS/Code"
VSIX=$(ls "$ROOT"/vori-*.vsix 2>/dev/null | head -1)
[ -n "$VSIX" ] || { echo "no VSIX; run pnpm package first"; exit 1; }
[ -x "$CODE_BIN" ] || { echo "VS Code not found at $CODE_BIN"; exit 1; }

T=$(mktemp -d /tmp/vori-smoke.XXXXXX)
mkdir -p "$T/user/User" "$T/ext" "$T/ws/src" "$T/pkg"
printf '{"vori.port": %s}\n' "$PORT" > "$T/user/User/settings.json"
printf 'one\ntwo\nthree\nfour\nfive\n' > "$T/ws/src/a.txt"
echo secret > "$T/outside.txt"
(cd "$T/pkg" && unzip -q "$VSIX") || exit 1

node "$HERE/fake-vori.mjs" "$PORT" > "$T/fake.log" 2>&1 &
FAKE=$!
trap 'kill $FAKE 2>/dev/null' EXIT
i=0
until curl -sf "http://127.0.0.1:$PORT/health" > /dev/null; do
  i=$((i+1)); [ $i -gt 50 ] && { echo "fake vori never answered"; exit 1; }
  sleep 0.2
done

VORI_SMOKE_PORT=$PORT VORI_SMOKE_OUT="$T/results.json" "$CODE_BIN" \
  --user-data-dir="$T/user" --extensions-dir="$T/ext" \
  --disable-extensions --skip-welcome --skip-release-notes --disable-workspace-trust \
  --extensionDevelopmentPath="$T/pkg/extension" --extensionTestsPath="$HERE/runner.js" \
  "$T/ws" > "$T/code.log" 2>&1
CODE_EXIT=$?
cat "$T/results.json" 2>/dev/null || tail -30 "$T/code.log"
echo "smoke: VS Code exit $CODE_EXIT (dir $T)"
exit $CODE_EXIT
