# Configuration and setup

## Setup

For a fuller walk-through, see the guide for [Mac](mac.md),
[Windows](windows.md) or [Linux](linux.md).

1. Install Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js and pnpm 11.
2. Install and sign in to at least one agent CLI: Claude Code (`claude`),
   Codex CLI (`codex`) or Gemini CLI (`gemini`, or `agy`).
3. From the repository root:

   ```sh
   uv sync
   pnpm install
   pnpm --filter vori-web build
   uv run ginu
   ```

4. Open <http://127.0.0.1:8765>. On first run the UI asks you to accept the
   user agreement and shows the switch for anonymous usage statistics, which
   starts on. It then checks prerequisites and lets you pick an engine and
   import existing CLI settings.

On macOS, grant the terminal (or the desktop app) microphone access when
asked. The first start downloads speech models and takes a while.

## Where things are stored

Everything lives under `~/.vori/`, or under `VORI_HOME` if you set it
(`vori/storage/paths.py`).

| Path | Contents |
|---|---|
| `vault/` | A git repository: memory, products, projects, settings, extensions. Human-readable and revertible |
| `desk/` | A git repository for workers' deliverables |
| `worktrees/` | One git worktree per running worker |
| `models/` | Model weights Ginu downloads and verifies itself |
| `logs/` | Session log and other append-only logs |
| `state/` | Machine-local runtime state |
| `run/` | The engine's local socket |
| `recordings/` | Session transcripts, plus audio only if you turn it on |

Every file is listed in [machine-local-state.md](machine-local-state.md).

Secrets (account tokens, API keys) go to the OS keychain under the service
prefix `ginu/`. The one exception is the phone remote's bearer secret, which
is kept owner-only in `secrets/remote`.

The engine reads the Claude CLI's own transcripts from `~/.claude/projects`
(`VORI_CLAUDE_PROJECTS_DIR` overrides).

## Environment variables

Settings live on the `CFG` object in `vori/config.py`. Almost every one can
be set with an environment variable named `VORI_` plus the setting's name. Booleans
accept `1`, `true`, `yes` or `on`. There are several hundred, most of them
turn-taking tuning. These are the ones you are likely to want:

**Agent CLI**

| Variable | Default | Effect |
|---|---|---|
| `VORI_MODEL` | empty | Model for the main conversation. Empty means the engine's own default for the main role |
| `VORI_CLAUDE_BIN` | `claude` | Claude Code executable |
| `VORI_CODEX_BIN` | `codex` | Codex CLI executable |
| `VORI_GEMINI_BIN` | `gemini`, or `agy` if only that is installed | Gemini CLI executable |
| `VORI_PERMISSION_MODE` | `full_auto` | How much the main agent may do without asking: `read_only`, `ask`, `edit` or `full_auto`. Also settable in the UI |
| `VORI_EXTRA_DIRS` | `~` | Folders the agent is given besides the project, separated by commas. The default is your whole home folder; empty means none |
| `VORI_WORKER_PERMISSIONS` | on | Background workers always go through Ginu's permission gate |

**Speech**

| Variable | Default | Effect |
|---|---|---|
| `VORI_WHISPER_MODEL` | `mlx-community/whisper-large-v3-turbo` | Whisper model for speech-to-text on macOS |
| `VORI_KOKORO_VOICE` | `af_heart` | Kokoro voice |
| `VORI_TONE` | `warm` | Delivery tone for the spoken reply |
| `VORI_INPUT_DEVICE`, `VORI_OUTPUT_DEVICE` | system default | Microphone and speaker, by index or name fragment |
| `VORI_END_OF_TURN_SILENCE_MS` | `800` | Base silence before a turn may end |
| `VORI_SMART_TURN` | on | Use the Smart Turn model to judge whether you have finished |
| `VORI_ADDRESSING` | on | On macOS, classify whether speech is meant for Ginu before answering |
| `VORI_WAKE_WORD` | `Ginu` | The name that opens the microphone while the session waits for its name, which is how it starts |
| `VORI_BACKENDS` | empty | Force a backend per role or service, for example `stt=ct2,addressing=none`. A name that cannot be used here stops start-up with the reason |

**Local server and storage**

| Variable | Default | Effect |
|---|---|---|
| `VORI_HOME` | `~/.vori` | Root of all stored data |
| `VORI_STATE_SERVER` | on | Serve the UI and WebSocket |
| `VORI_STATE_PORT` | `8765` | Port for the UI and WebSocket, on 127.0.0.1 |
| `VORI_STATE_ALLOW_DEV_ORIGIN` | on in a source checkout, off in a packaged build | Accept the Vite dev server's origin (`localhost:5173`) |
| `VORI_TMUX_BIN` | `tmux` | tmux used by the Shell area |

**Logs and recordings**

| Variable | Default | Effect |
|---|---|---|
| `VORI_DEBUG` | off | Verbose logging. `--debug` also turns on `VORI_DIAGNOSTICS` |
| `VORI_TURN_LOG` | on | Log each turn-end decision (probability, threshold, outcome, latency) to `turn-log.jsonl` |
| `VORI_SAVE_AUDIO` | off | Keep each utterance's audio (same as `--save-audio`) |
| `VORI_SESSION_TAP` | off | Record the whole microphone stream of a session |
| `VORI_CORPUS_RETAIN` | off | Keep per-utterance clips for building a test corpus |

Some choices you make in the UI, such as the voice, the tone and the
permission mode, are saved under `~/.vori/`. For these, an environment
variable or flag set at start-up takes precedence over the saved value.

## Hosted services

The engine works without any server. These features talk to one, and their
defaults point at the Ginu project's own hosts (`vori/brand.py`):

| Feature | Variable | Default | Off switch |
|---|---|---|---|
| Phone remote: signalling relay | `VORI_REMOTE_URL`, `VORI_REMOTE_PUBLIC_URL` | `https://remote.ginu.ai` | `VORI_REMOTE=0` |
| Account sign-in | `VORI_API_BASE_URL` | `https://ginu.ai` | Don't sign in |
| Anonymous usage statistics | `VORI_API_BASE_URL` (`/api/stats`) | `https://ginu.ai` | On by default. Switch it off on the first-run screen, in Settings under Data, or with `VORI_STATS=0`. Nothing is sent before you accept the first-run screen |
| Update check, once a day | `VORI_RELEASES_BASE_URL` (`/releases/manifest.json`) | `https://ginu.ai` | Point it at your own host |
| Service notices | `VORI_RELEASES_BASE_URL` (`/releases/notice.json`) | `https://ginu.ai` | Point it at your own host |

The phone remote needs a ginu.ai account, or a relay and an account service of
your own. Neither is in this repository. Changing the two remote URLs isn't
enough, because pairing also calls the account service at
`VORI_API_BASE_URL`.

## Permissions

The default mode is `full_auto`, and the default `VORI_EXTRA_DIRS` is your home
folder. Together they let the agent change files and run commands across your
home folder without asking. It still asks before pushing, publishing,
using `sudo`, deleting outside the project, rewriting git history or changing
system settings, except on Gemini, which can't ask.

For a more careful start:

```sh
VORI_PERMISSION_MODE=ask VORI_EXTRA_DIRS= uv run ginu
```

This asks before every change. Reading files never asks, in any mode, and this
is not a sandbox. Gemini supports only `read_only` and `full_auto`.

## Desktop app

The desktop shell (`vori-desktop/`) bundles a Python runtime and starts the
engine itself. A dev build of the shell has no bundled runtime. For that,
`uv run ginu dev link` records this checkout's Python in
`~/.vori/runtime.json`, and `uv run ginu dev unlink` removes it. An installed
app always uses its bundled runtime and ignores the link.
