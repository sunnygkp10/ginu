# Architecture

Ginu is one long-running Python process, the **engine** (`vori/`), plus
clients that talk to it. Everything that hears, speaks, decides and remembers
runs in the engine on your machine. The clients only display and relay.

```
 microphone ─► audio unit ─► VAD ─► speech-to-text ─► turn end ─┐
 (+ echo cancellation)                                          ▼
 speakers  ◄── audio unit ◄── text-to-speech ◄── reply ◄── agent CLI (claude, codex, gemini)
                                                                │
        state store ──► WebSocket :8765 ──► vori-web (browser, desktop window, VS Code, phone)
        local socket ◄── python -m vori.taskctl (the agent drives tasks through it)
```

## The engine

`python -m vori` (the `ginu` command) parses flags in `vori/__main__.py` and
starts a `VoiceSession` (`vori/session.py`). The session owns the audio loop,
the conversation with the agent CLI, and a set of background threads: device
watching, the state server, the task registry, memory, and the remote
controller.

### Audio

Audio input and output sit behind one interface, a duplex **audio unit**
(`vori/platform/audio.py`). Capture, playback and echo cancellation live in
one unit because a canceller needs to know what is being played. Each OS has
its own implementation, picked at start-up by `vori/platform/select.py`:

| OS | Audio unit | Echo cancellation |
|---|---|---|
| macOS | `coreaudio_vpio` (`vori/platform/darwin/audio.py`, with `native/aec_io.swift`) | Apple voice processing |
| Windows | `wasapi_comms` or `wasapi_apm` (`vori/platform/windows/`) | Windows communications processing, or WebRTC AEC3 (`native/aec3`) |
| Linux | `pipewire_echocancel` or `pipewire_apm` (`vori/platform/linux/`) | PipeWire's echo-cancel module, or WebRTC AEC3 |

The same module family covers device lists, the keychain, autostart, keeping
the machine awake and the terminal (`vori/platform/<os>/`).

### Models

Model work goes through the inference seam (`vori/inference/roles.py`), which
defines seven roles: speech-to-text, text-to-speech, voice activity
detection, turn ending, addressing, speaker fingerprint and text embedding.
`vori/inference/select.py` picks a backend for each role on this machine
(`vori/inference/backends/`). A role with no usable backend is reported as
absent rather than faked.

| Role | Backends |
|---|---|
| Speech-to-text | MLX Whisper on macOS. CTranslate2 (faster-whisper), ONNX or DirectML Whisper elsewhere, and torch Whisper as the last fallback on Windows ARM64 |
| Text-to-speech | Kokoro-82M, on torch or ONNX |
| Voice activity | Silero VAD |
| Turn ending | Smart Turn v3 (ONNX), on top of silence timing |
| Addressing | Qwen3-0.6B via MLX, macOS only: is this speech meant for Ginu? |
| Speaker fingerprint | Resemblyzer, to tell your voice from others and from Ginu's own |
| Embedding | all-MiniLM-L6-v2, for memory search |

`vori/inference/weights.py` downloads and verifies weights it manages into
`~/.vori/models/`. Models fetched through Hugging Face use the Hugging Face
cache.

### Turn-taking

`vori/ears.py` turns audio into utterances, `vori/endpoint.py`,
`vori/floor.py` and `vori/rhythm.py` decide when you have finished, and
`vori/barge.py` and `vori/wall.py` decide what to do when you speak while
Ginu is speaking. `vori/mouth.py` speaks. `vori/speech_filter.py` rewrites
agent output into something worth saying aloud: paths become file names, and
code is not read out.

### Agent CLIs

The engine does not call a model API itself. It runs an agent CLI as a
subprocess and talks to it over that CLI's own streaming protocol:

- `vori/cli_bridge.py`: Claude Code, and DeepSeek models through Claude Code
  pointed at DeepSeek's endpoint (`DeepSeekBridge`)
- `vori/codex_bridge.py`: Codex CLI
- `vori/gemini_bridge.py`: Gemini CLI

`vori/models.py` (`REGISTRY`) declares the four engines (claude, codex,
deepseek, gemini) and their models. Claude is the default.
`vori/cli_discovery.py` (`CLIS`) checks which CLIs are installed, and
whether Claude Code and Codex are signed in. It also probes for the Kiro CLI, which has no engine of its own. Each engine's own memory and instruction files are declared
in `vori/engine_memory.py`.

### Tasks and workers

The conversation can hand work to background **workers**: further agent CLI
processes, each in its own git worktree under `~/.vori/worktrees/`
(`vori/workers.py`, `vori/tasks.py`). The agent drives them by running
`python -m vori.taskctl` (spawn, queue, send, list, cancel and more). That
command sends one JSON line to the engine's local socket (`vori/ipc.py`).
`vori/permissions.py` classifies each tool call a worker makes and decides
whether it runs, is reported, or waits for your yes.

### Memory, vault and desk

`~/.vori/vault/` is a git repository holding everything you can read and
edit: memory notes, projects, products, settings. The memory system
(`vori/memory/`) retrieves relevant notes into each turn. A background
"dreamer" (`vori/memory/dreamer/`) proposes new notes from past sessions.
`~/.vori/desk/` is a separate git repository for workers' deliverables.
Secrets go to the OS keychain through `keyring` (`vori/storage/secrets.py`).
The one exception is the phone remote's bearer secret, kept owner-only in
`~/.vori/secrets/remote`.

### Extensions

`vori/extensions/` holds user-installable extensions: workflows (multi-step
agent runs with checkpoints), triggers (conditions that start actions),
integrations, skills, hooks, vocabulary and UI surfaces. Extensions are
files in the vault, validated before they run.

## The state server and the UI

The engine keeps one state store (`vori/state/`). With `VORI_STATE_SERVER`
on (the default), `vori/state/server.py` serves on `127.0.0.1:8765`:

- `/`: the UI, from `vori-web/dist/` if it has been built, otherwise the
  fallback page in `vori/web/`
- `/ws`: a WebSocket that sends state snapshots and diffs and takes commands
- `/audio`: a second WebSocket for browser audio

Every private route also needs the launch key, a secret the engine writes to
`run/launch-key` for its owner at each start (`vori/state/launch_key.py`). The
desktop shell and the VS Code extension read it; a browser tab is handed it.
Browser origins other than the app's own are refused. The Vite dev server on
`localhost:5173` is allowed only when running from a source checkout.

`vori-types/` holds the TypeScript types for this protocol, generated from the
Python schema (`pnpm generate`).

## Clients

- **vori-web**: the UI. React, Vite, Tailwind, with zustand stores per
  surface.
- **vori-desktop**: a Tauri shell. Its supervisor
  (`vori-desktop/src-tauri/src/supervisor.rs`) finds a Python runtime, starts
  the engine as a child process, waits for port 8765, and owns stopping and
  restarting it. The window shows the same UI, and the tray shows listening,
  speaking, thinking or muted.
- **vori-vscode**: finds or starts the local Ginu and shows its chat in an
  editor sidebar.
- **vori-ios, vori-android**: phone apps for the remote session.

## Remote session

`vori/remote/` lets a phone join a running session. The engine registers the
session with a relay server and exchanges WebRTC signalling through it
(`vori/remote/client.py`). Media and state then flow over WebRTC (`aiortc`),
peer to peer where possible and through TURN otherwise. The relay is a
separate service and is not in this repository, and neither is the account
service that pairing calls. The relay's URL is `VORI_REMOTE_URL`, and `VORI_REMOTE=0` switches the feature off.

## Packaging

`scripts/runtime_tree.py` builds a self-contained Python runtime per target
from `requirements-<target>.txt` (exported from `uv.lock` by
`scripts/export_target_lockfiles.py`). `scripts/release.py` assembles,
signs and checks the macOS app around that runtime and the Tauri shell.
`scripts/release_gate.py` runs the checks a release must pass: licences
against `build/licence-exceptions.toml`, no secrets, no operator identity
(`build/operator-identity.txt`), the generated help and the notices.
