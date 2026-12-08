#!/usr/bin/env bash
# Virtual audio rig for a headless Linux session (L07, D13).
#
#   linux_audio_rig.sh [--dry-run] up
#   linux_audio_rig.sh [--dry-run] mic <file.wav>        play a clip into the virtual microphone
#   linux_audio_rig.sh [--dry-run] record <secs> <out>   record from the virtual microphone
#   linux_audio_rig.sh [--dry-run] status
#   linux_audio_rig.sh [--dry-run] down
#
# `up` starts PipeWire, pipewire-pulse and WirePlumber if no sound server answers yet, then
# loads: two null sinks (ginu_spk_a, ginu_spk_b: speakers) and a virtual microphone, ginu_mic,
# which is the monitor of a third null sink (ginu_mic_feed) that `mic` plays a wav into.
# `down` unloads exactly the modules `up` loaded and stops exactly the daemons `up` started.
#
# Limits: server start 15 s, every pactl call 5 s, `mic` 120 s, `record` its own seconds + 5.
# Exit codes: 0 ok, 124 timed out, 2 usage, otherwise the failing command's own code.
#
# Environment overrides: GINU_RIG_DIR (state), PACTL, PAREC, PAPLAY, PIPEWIRE, PIPEWIRE_PULSE,
# WIREPLUMBER, GINU_RIG_START_LIMIT, GINU_RIG_PACTL_LIMIT.
set -u

PACTL=${PACTL:-pactl}
PAREC=${PAREC:-parecord}
PAPLAY=${PAPLAY:-paplay}
PIPEWIRE=${PIPEWIRE:-pipewire}
PIPEWIRE_PULSE=${PIPEWIRE_PULSE:-pipewire-pulse}
WIREPLUMBER=${WIREPLUMBER:-wireplumber}
START_LIMIT=${GINU_RIG_START_LIMIT:-15}
PACTL_LIMIT=${GINU_RIG_PACTL_LIMIT:-5}
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
DIR=${GINU_RIG_DIR:-$XDG_RUNTIME_DIR/ginu-rig}
MODULES=$DIR/modules     # one loaded module id per line
DAEMONS=$DIR/daemons     # one pid per line, only those this script started

DRY=0
if [ "${1:-}" = "--dry-run" ]; then DRY=1; shift; fi

die() { echo "linux_audio_rig: $*" >&2; exit "${2:-1}"; }
show() { local out="" a; for a in "$@"; do out+="$(printf '%q' "$a") "; done; echo "${out% }"; }

# bounded N cmd... : kill at N seconds, exit 124 (GNU timeout, else perl alarm; macOS has neither).
bounded() {
  local n=$1; shift
  if command -v timeout >/dev/null 2>&1; then timeout "$n" "$@"
  elif command -v gtimeout >/dev/null 2>&1; then gtimeout "$n" "$@"
  else
    perl -e '$n=shift; $p=fork; if(!$p){setpgrp(0,0); exec @ARGV; exit 127}
             $SIG{ALRM}=sub{kill "TERM",-$p; sleep 1; kill "KILL",-$p; waitpid($p,0); exit 124};
             alarm $n; waitpid($p,0); exit($? >> 8)' "$n" "$@"
  fi
}

# run cmd...: print it on a dry run, otherwise run it.
run() { if [ $DRY = 1 ]; then show "$@"; else "$@"; fi; }
pa() { run bounded "$PACTL_LIMIT" "$PACTL" "$@"; }

server_up() { bounded "$PACTL_LIMIT" "$PACTL" info >/dev/null 2>&1; }

start_daemon() {   # start_daemon <binary>: detached, log beside the state, pid recorded
  local bin=$1 log=$DIR/$(basename "$1").log
  if [ $DRY = 1 ]; then echo "nohup $(show "$bin") >$(printf '%q' "$log") 2>&1 &"; return; fi
  nohup "$bin" >"$log" 2>&1 &
  echo $! >>"$DAEMONS"
}

load() {   # load <module> <args...>: load a module, record its id
  local id
  if [ $DRY = 1 ]; then pa load-module "$@"; return 0; fi
  id=$(pa load-module "$@") || die "pactl load-module $1 failed" $?
  echo "$id" >>"$MODULES"
}

cmd_up() {
  [ $DRY = 1 ] || mkdir -p "$DIR" || die "cannot create $DIR"
  if [ $DRY = 1 ] || ! server_up; then
    start_daemon "$PIPEWIRE"; start_daemon "$PIPEWIRE_PULSE"; start_daemon "$WIREPLUMBER"
    if [ $DRY = 0 ]; then
      local s=$SECONDS
      until server_up; do
        [ $((SECONDS - s)) -ge "$START_LIMIT" ] && { cmd_down >/dev/null 2>&1; die "no sound server within ${START_LIMIT}s (logs in $DIR)" 124; }
        sleep 0.5
      done
    fi
  fi
  load module-null-sink sink_name=ginu_spk_a "sink_properties=device.description=ginu_spk_a"
  load module-null-sink sink_name=ginu_spk_b "sink_properties=device.description=ginu_spk_b"
  load module-null-sink sink_name=ginu_mic_feed "sink_properties=device.description=ginu_mic_feed"
  load module-remap-source source_name=ginu_mic master=ginu_mic_feed.monitor "source_properties=device.description=ginu_mic"
  [ $DRY = 1 ] || echo "rig up: sinks ginu_spk_a ginu_spk_b, microphone ginu_mic"
}

cmd_mic() {
  [ $# = 1 ] || die "usage: mic <file.wav>" 2
  [ $DRY = 1 ] || [ -f "$1" ] || die "no such file: $1" 2
  run bounded 120 "$PAPLAY" --device=ginu_mic_feed "$1"
}

cmd_record() {
  [ $# = 2 ] || die "usage: record <secs> <out>" 2
  run bounded "$(( $1 + 5 ))" "$PAREC" --device=ginu_mic --rate=16000 --channels=1 --file-format=wav "$2" &
  local pid=$!
  [ $DRY = 1 ] || sleep "$1"
  [ $DRY = 1 ] || kill -INT "$pid" 2>/dev/null
  wait "$pid"; local rc=$?
  [ $rc = 130 ] || [ $rc = 143 ] && rc=0
  return $rc
}

cmd_status() {
  pa list short sinks; pa list short sources
}

cmd_down() {
  local id pid rc=0
  if [ -f "$MODULES" ]; then
    # unload in reverse: the remap source before the sink it reads from
    while read -r id; do [ -n "$id" ] && { pa unload-module "$id" || rc=$?; }; done < <(sed '1!G;h;$!d' "$MODULES")
    [ $DRY = 1 ] || rm -f "$MODULES"
  elif [ $DRY = 1 ]; then pa unload-module '<id>'
  fi
  if [ -f "$DAEMONS" ]; then
    while read -r pid; do [ -n "$pid" ] && run kill "$pid" 2>/dev/null; done <"$DAEMONS"
    [ $DRY = 1 ] || rm -f "$DAEMONS"
  fi
  return $rc
}

verb=${1:-}; [ -n "$verb" ] && shift
case "$verb" in
  up) cmd_up ;;
  mic) cmd_mic "$@" ;;
  record) cmd_record "$@" ;;
  status) cmd_status ;;
  down) cmd_down ;;
  *) die "usage: linux_audio_rig.sh [--dry-run] up|mic <wav>|record <secs> <out>|status|down" 2 ;;
esac
