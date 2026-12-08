#!/usr/bin/env bash
# Hermetic checks for linux_audio_rig.sh: a fake pactl that keeps loaded modules in a file.
set -u
here=$(cd "$(dirname "$0")" && pwd)
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
fail=0
ok() { echo "ok   $1"; }
bad() { echo "FAIL $1"; fail=1; }

cat >"$t/pactl" <<'EOF'
#!/bin/sh
S=$FAKE_STATE
case "$1" in
  info) [ -f "$S/up" ] ;;
  load-module) n=$(( $(cat "$S/n" 2>/dev/null || echo 0) + 1 )); echo $n >"$S/n"
               echo "$n $2 $3" >>"$S/loaded"; echo $n ;;
  unload-module) grep -v "^$2 " "$S/loaded" >"$S/l2"; mv "$S/l2" "$S/loaded" ;;
  list) cat "$S/loaded" ;;
esac
EOF
printf '#!/bin/sh\nexec sleep 1000\n' >"$t/daemon"
printf '#!/bin/sh\nexec sleep 1000\n' >"$t/pactl_hang"
chmod +x "$t"/*
export FAKE_STATE=$t/state GINU_RIG_DIR=$t/rig PACTL=$t/pactl
mkdir -p "$FAKE_STATE"; : >"$FAKE_STATE/loaded"; touch "$FAKE_STATE/up"

rig() { "$here/linux_audio_rig.sh" "$@"; }

# 1. dry run prints the commands and loads nothing
out=$(rig --dry-run up 2>&1)
case "$out" in *ginu_spk_a*ginu_spk_b*ginu_mic*) ok "dry-run up names both sinks and the microphone";; *) bad "dry-run up";; esac
[ ! -s "$FAKE_STATE/loaded" ] && ok "dry-run loaded nothing" || bad "dry-run loaded modules"

# 2. up with a running server: three null sinks + the remap source
rig up >/dev/null 2>&1; rc=$?
[ $rc = 0 ] && [ "$(( $(wc -l <"$FAKE_STATE/loaded") ))" = 4 ] && ok "up loads four modules" || bad "up rc=$rc"
grep -q 'module-remap-source source_name=ginu_mic' "$FAKE_STATE/loaded" && ok "virtual microphone loaded" || bad "no virtual microphone"

# 3. down leaves no module loaded
rig down >/dev/null 2>&1
[ ! -s "$FAKE_STATE/loaded" ] && [ ! -e "$GINU_RIG_DIR/modules" ] && ok "down leaves no module loaded" || bad "down left modules"

# 4. no server and none will start: bounded, 124, and nothing left running
rm "$FAKE_STATE/up"
s=$SECONDS
PIPEWIRE=$t/daemon PIPEWIRE_PULSE=$t/daemon WIREPLUMBER=$t/daemon GINU_RIG_START_LIMIT=2 rig up >/dev/null 2>&1; rc=$?
[ $rc = 124 ] && [ $((SECONDS - s)) -lt 10 ] && ok "dead server: rc=124 in $((SECONDS - s))s" || bad "dead server rc=$rc"
sleep 0.5; pgrep -f "$t/daemon" >/dev/null && bad "daemon left running" || ok "daemons stopped after failed start"

# 5. a hanging pactl is killed at its limit
s=$SECONDS
touch "$FAKE_STATE/up"
PACTL=$t/pactl_hang GINU_RIG_PACTL_LIMIT=2 rig status >/dev/null 2>&1; rc=$?
[ $rc = 124 ] && [ $((SECONDS - s)) -lt 10 ] && ok "hung pactl killed at 2s, rc=124" || bad "hung pactl rc=$rc after $((SECONDS - s))s"

# 6. usage errors
rig bogus >/dev/null 2>&1; [ $? = 2 ] && ok "unknown verb exits 2" || bad "unknown verb"
rig mic /no/such.wav >/dev/null 2>&1; [ $? = 2 ] && ok "mic with a missing file exits 2" || bad "mic missing file"

exit $fail
