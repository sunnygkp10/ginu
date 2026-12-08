# Files Ginu keeps on your machine

The vault (`~/.vori/vault/`) is the part of Ginu you can read, edit and
revert. This page lists everything else Ginu writes under its home
directory: `VORI_HOME` if set, otherwise `~/.vori` (`vori/storage/paths.py`).
Each row says which module writes the file and what it means when the file
is missing, which is the state of a machine that has never run Ginu.

`scripts/test_machine_local_doc.py` fails if a path in
`vori/storage/paths.py`, or a `CFG.*_PATH` / `CFG.*_DIR` default under the
home, is missing from these tables.

The last column is the file's entry in `vori/purge.py`'s manifest:

- `purge`: removed by `ginu logs purge`. What you said, and what was
  written down about your sessions.
- `nuclear`: removed only by `ginu logs purge --all`. Derived from your voice
  or your machine, or a cache.
- `keep`: never purged. The manifest gives the reason.
- `undeclared`: not in the purge manifest, so neither command removes it.

## The vault and its derived layer

| path | owner module | absence means | purge class |
|---|---|---|---|
| `vault/` | `vori/storage/vault.py` | no vault yet — `bootstrap.start()` creates and seeds one | `undeclared` — it is yours; git and `memory forget` are its delete paths |
| `vault.lock` | `vori/storage/bootstrap.py` | no session is holding the vault | `undeclared` (an `flock` the kernel releases on exit) |
| `index/vault.json` | `vori/storage/index.py` | the catalogue is rebuilt from the vault on next boot | `undeclared` |
| `cache/` | `vori/storage/cache.py` | re-derivable data is re-derived | `undeclared` |
| `models/` | `vori/storage/paths.py`, `vori/memory/embeddings.py` | weights are downloaded on first use | `undeclared` |
| `logs/` | `vori/storage/logs.py` | no append-only firehose has been written | `purge` |
| `pages/` | `vori/pages/` | no scratchpad page has been stored; each page is a directory with `manifest.json` and a fragment per version (plus audio and timeline once recorded), pruned after 30 days | `purge` |

## The first run

| path | owner module | absence means | purge class |
|---|---|---|---|
| `first-run.json` | `vori/onboarding/record.py` | **no agreement has been accepted** — the gate shows | `keep` |
| `runtime.json` | the desktop shell (`supervisor.rs`, written by `python -m vori dev link`) | only matters without a bundled runtime (a dev build): the shell then reports that it found no runtime. An installed app uses its bundle and never reads this file | `undeclared` |

## Settings and preferences you set

| path | owner module | absence means | purge class |
|---|---|---|---|
| `install.json` | `vori/installation.py` | no statistics send has minted an installation identifier or anonymous-feedback key | `nuclear` |
| `local.json` | `vori/work.py`, `vori/extensions/update_check.py`, `vori/extensions/integration_probe.py`, `vori/notices/check.py` (`service_notice`: the last good notice list and the ids you have closed) | machine-local server-side values are at their defaults; no service notice is cached and none has been closed | `undeclared` |
| `permission-mode.json` (`CFG.PERMISSION_MODE_PATH`) | `vori/permissions.py` | no mode remembered — the session starts in the default mode | `undeclared` (a setting you chose, not data about you) |
| `permissions.toml` (`CFG.PERMISSIONS_GRANTS_PATH`) | `vori/permissions.py` | no standing grants — every ask is asked | `keep` (policy you set, not data about you) |
| `speech-rate.json` (`CFG.SPEECH_RATE_PATH`) | `vori/mouth.py` | default speaking speed | `keep` |
| `volume.json` (`CFG.VOLUME_PATH`) | `vori/volume.py` | default output volume | `keep` |
| `audio-choice.json` (`CFG.AUDIO_CHOICE_PATH`) | `vori/audio_choice.py` | both microphone and speaker follow the system default | `keep` |
| `voice.json` | `vori/session.py` | default voice and tone | `keep` |
| `owner-detection.json` (`CFG.OWNER_PREF_PATH`) | `vori/owner.py` | owner detection follows its default: on once a guided voiceprint is recorded, off otherwise | `undeclared` |
| `avatar/` (`prefs.json` sits beside the photo) | `vori/avatar.py` | no preset or photo has been chosen — the account's own picture is shown, else the default preset | `undeclared` |
| `avatar/photo.jpg` | `vori/avatar.py` | no custom photo on this Mac — a preset is shown instead. Never uploaded and never in the vault, which is a git repo that syncs | `undeclared` |
| `worker_cap.json` | `vori/session.py` | `CFG.WORKER_CAP`'s default | `undeclared` |
| `runtime-prompt/` (one `<engine>.json` each) | `vori/runtime_prompt.py` | only the shipped starter rules apply; no learned or own rules, and the dreamer's correction ledger starts empty | `undeclared` |
| `secrets/remote` (`CFG.REMOTE_SECRET_PATH`) | `vori/remote/` | remote is not paired | `keep` (rotate deliberately, never as a side effect) |

## Live session plumbing

| path | owner module | absence means | purge class |
|---|---|---|---|
| `run/` | `vori/workers.py` (the session socket) | no session is running | `keep` |
| `state/` (`CFG.STATE_DIR`) | `vori/state/` | no state snapshot — the page starts from the session's live view | `purge` |
| `pause.json` | `vori/pause.py` | nothing is paused | `undeclared` |
| `review_pending.json` | `vori/review_queue.py` | nothing is waiting for review | `undeclared` |
| `acks/` (`CFG.ACK_DIR`) | `vori/acks.py` | no acknowledgement cursors | `undeclared` |
| `shells.json` | `vori/shell/registry.py` | no tmux shells are registered | `undeclared` |
| `triggers.json` | `vori/extensions/trigger_state.py` | every trigger is due — none has fired on this machine | `undeclared` |
| `last_used.json` | `vori/extensions/last_used.py` | nothing has been used yet | `undeclared` |
| `context-windows.json` | `vori/context.py` | nothing has been reported yet — windows come from the registry's declared values until the engine states one | `undeclared` |
| `memory-retrieval.json` | `vori/memory/retrieval_log.py` | no note has ever been recorded as retrieved — every count starts at zero, and this history cannot be backfilled | `undeclared` |
| `workflows/vars/<slug>.json` | `vori/extensions/workflows.py` | that workflow's vars are at their declared defaults | `undeclared` |
| `workflows/runs/` | the workflow runner — one `<run_id>.json` per live or suspended run | no run is live or suspended | `undeclared` |

## Work: worktrees, tasks, primers

| path | owner module | absence means | purge class |
|---|---|---|---|
| `worktrees/` | `vori/workers.py` | no worker has a working copy checked out | `keep` (working copies of *your* repos — clean them up with git) |
| `tasks/` | `vori/tasks.py` | no worker task records | `purge` |
| `task-log.jsonl` (`CFG.TASK_LOG_PATH`) | `vori/tasklog.py` | no task status history | `undeclared` |
| `desk/` (`paths.desk()`) | `vori/storage/paths.py` | no lane deliverables yet — `desk.ensure()` creates the repo at boot | `nuclear` |
| `primers/` | `vori/primer.py` | primers are rebuilt on demand | `purge` |
| `nightwatch/` | `vori/nightwatch.py` | nightwatch has never run | `undeclared` |
| `oneshot/` | `vori/oneshot.py` | no one-shot scratch work | `nuclear` |
| `notes/` | legacy (continuity notes and greetings), moved into `state/runtime/` at boot by `vori/janitor.py` | nothing left to move | `undeclared` |

## What was said, and what was measured about the saying

| path | owner module | absence means | purge class |
|---|---|---|---|
| `recordings/` (`CFG.TRANSCRIPT_DIR`) | `vori/session.py` | no transcripts or audio | `purge` |
| `turn-log.jsonl` (`CFG.TURN_LOG_PATH`) | `vori/turn_model.py` | no turn-taking tuning data — the gates run on their priors | `purge` |
| `drop-log.jsonl` (`CFG.DROP_LOG_PATH`) | `vori/drops.py` | nothing has been discarded, or nothing recorded it | `purge` |
| `context-log.jsonl` (`CFG.CTX_LOG_PATH`) | `vori/ctxswap.py` | no context-size history | `purge` |
| `permission-log.jsonl` (`CFG.PERMISSIONS_LOG_PATH`) | `vori/permissions.py` | no permission decisions recorded | `purge` |
| `remote-log.jsonl` (`CFG.REMOTE_LOG_PATH`) | `vori/remote/` | no remote connections recorded | `purge` |
| `ide-route-log.jsonl` (`CFG.IDE_ROUTE_LOG_PATH`) | `vori/ide_router.py` | no voice-router decisions recorded for VS Code chats | `undeclared` |
| `addressing-log.jsonl` (`CFG.ADDRESSING_LOG_PATH`) | `vori/addressing.py` | no addressing decisions recorded | `undeclared` |
| `owner-log.jsonl` (`CFG.OWNER_SHADOW_LOG_PATH`) | `vori/owner.py` | no shadow owner-print scoring | `undeclared` |
| `state-log.jsonl` (`CFG.STATE_LOG_PATH`) | `vori/state/` | no state-protocol history | `undeclared` |
| `rhythm.json` (`CFG.RHYTHM_PRIOR_PATH`) | `vori/rhythm.py` | the pause floor is learned from scratch this session | `nuclear` |
| `eagerness.json` (`CFG.EAGERNESS_OFFSET_PATH`) | `vori/eagerness.py` | the learned turn-taking eagerness offset starts from its default band and is re-learned from this session's commits and held pauses | `nuclear` |
| `wall.json` (`CFG.SMART_TURN_WALL_PRIOR_PATH`) | `vori/wall.py` | the absolute wall starts at `CFG.SMART_TURN_WALL_MS` and re-learns over `[SMART_TURN_WALL_MIN_MS, SMART_TURN_WALL_MAX_MS]` from scratch | `undeclared` (unlike `rhythm.json` and `eagerness.json`, which are `nuclear`) |
| `owner.json` (`CFG.OWNER_PRINT_PATH`) | `vori/owner.py` | no voiceprint — owner detection accepts every voice until a guided one is recorded. Version 2 holds one voiceprint per microphone, keyed by device id; a version 1 file is read as the one `unknown` print and not rewritten until something is saved | `nuclear` |
| `owner.json.v1` | `vori/owner.py` | the single voiceprint from before per-microphone prints was never rewritten (or was deleted) — nothing to go back to. Written once, by the first save after a version 1 file was read; never overwritten; deleted with the `unknown` print or the last one | `nuclear` |
| `coupling.json` | `vori/coupling.py` | no per-device acoustic measurements | `nuclear` |
| `tts-cache/` | `vori/mouth.py` | every phrase is synthesised fresh | `nuclear` |
| `corpus-capture/` (`CFG.CORPUS_RETAIN_DIR`) | `vori/corpus_retain.py` | nothing captured — `CFG.CORPUS_RETAIN` is off by default, and the dated subdirectories of wavs plus `capture-log.jsonl` appear only once it is deliberately turned on | `undeclared` |
| `session-tap/` (`CFG.SESSION_TAP_DIR`) | `vori/session_tap.py` | nothing recorded — `CFG.SESSION_TAP` is off by default, and the dated subdirectories of whole-session wavs plus `session-log.jsonl` appear only once it is deliberately turned on | `undeclared` |

## Notes

- **`*.bad-<date>`.** `vori/onboarding/record.py` and the voiceprint reader
  rename a file they cannot parse instead of refusing to start. Nothing
  reads a `*.bad-*` file, and it has the purge class of the file it came
  from.
