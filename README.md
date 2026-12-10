# Ginu

Talk to the coding agent you already use, and hear it answer.

Ginu listens through your microphone, works out when you have finished
speaking, passes your words to Claude Code, Codex CLI or Gemini CLI, and speaks
the reply. You can interrupt it mid-sentence. The speech models run on your own
computer.

![Ginu's main window: a conversation on the left, five running tasks on the right](vori-site/src/assets/video/product-desktop.png)

*The real app, showing made-up data.*

## Why it exists

Coding agents work on their own for minutes at a time, then need an answer.
Typing ties you to the keyboard for that whole time. With Ginu you can say what
you want, hand several jobs to background agents, and be told out loud when one
finishes or needs you.

It uses the agent, sign-in and plan you already have. Ginu doesn't call a model
itself for the conversation. It runs your agent's command-line program.

## Read this first

**The agent acts without asking.** Ginu starts in a mode called Full auto: the
agent edits files and runs commands by itself. It still asks before pushing,
publishing, using `sudo`, deleting outside the project, rewriting git history
or changing system settings. Gemini is the exception: it can't ask, so nothing
stops it.

**It can reach your whole home folder**, not just the project.

For a more careful first run:

```sh
VORI_PERMISSION_MODE=ask VORI_EXTRA_DIRS= uv run ginu -C path/to/project
```

This asks before every change, and doesn't hand over your home folder. It isn't
a sandbox. The agent can still read files anywhere without asking, and
anything your Claude Code settings already allow won't prompt. Use Claude Code
or Codex for this, since Gemini has no Ask mode.

**Anonymous usage statistics are on by default.** The switch on the first screen
starts on, and nothing is sent until you accept that screen. Turn it off there,
or in Settings under Data, or start Ginu with `VORI_STATS=0`.

**What leaves your computer.** Your speech is turned into text locally. The
text goes to your agent's provider, as if you had typed it. A few optional
features talk to ginu.ai; see [Online features](#online-features).

## Which computers it runs on

| Computer | From source | Building an installer |
|---|---|---|
| Mac with Apple silicon | Works | Works, unsigned ([guide](docs/mac.md)) |
| Windows | Not tested from this repository | Not tested ([guide](docs/windows.md)) |
| Linux | Not tested from this repository | Not tested ([guide](docs/linux.md)) |

If you only want to use Ginu, get the ready-made app from
[ginu.ai/download](https://ginu.ai/download). The rest of this page is about
running it from source.

## Quick start on a Mac

You need:

- Python 3.12 (`uv` can fetch it), [uv](https://docs.astral.sh/uv/),
  Node.js 22 or newer and [pnpm](https://pnpm.io/installation) 11
- one agent, installed and signed in: Claude Code (`claude`), Codex CLI
  (`codex`) or Gemini CLI (`gemini`)
- a microphone, and ideally headphones

Open a terminal in your copy of this repository, then:

```sh
uv sync                          # Python packages, about 1.3 GB
pnpm install                     # JavaScript packages
pnpm --filter vori-web build     # the web page Ginu shows
uv run ginu -C path/to/project   # start, working in that project
```

Open <http://127.0.0.1:8765> in your usual browser. The first time, Ginu opens
the page in a second tab, which is how it tells your browser from any other
program. Either tab works. Accept the agreement, and choose your agent. Allow the
microphone when macOS asks. Then say "hey Ginu", and ask what the project
does.

The first start downloads speech models. The main one is over 1 GB, so give it a
few minutes. Later starts are much quicker.

Useful variations:

| Command | What it does |
|---|---|
| `uv run ginu --text` | Type instead of talking. `/voice` switches back |
| `uv run ginu --text --no-mic` | Also leave the microphone closed. It still opens the speaker |
| `uv run ginu --model sonnet` | Use another model |
| `uv run ginu --help` | List every option |

For loudspeakers instead of headphones, build the echo canceller once. See
[docs/mac.md](docs/mac.md#using-loudspeakers).

For Windows and Linux, follow [docs/windows.md](docs/windows.md) or
[docs/linux.md](docs/linux.md).

## Stop, update, uninstall

**Stop:** press Ctrl-D in the terminal.

**Update:**

```sh
git pull
uv sync
pnpm install
pnpm --filter vori-web build
```

**Uninstall:** delete your copy of the repository, then delete `~/.vori`. That
folder holds your conversations, notes, settings and some of the models, and
the installed Ginu app uses the same one, so keep it if you still use the app.
It can also hold unfinished work by background agents, in `~/.vori/worktrees`.
Models from Hugging Face are in `~/.cache/huggingface`.
Saved tokens are in your system keychain, under names that start with `ginu/`.
If you turned on starting at login, run `uv run ginu autostart disable` first.

## Settings

Most settings are in the app. You can also set them when you start Ginu, for
example `VORI_STATE_PORT=8766 uv run ginu`.

| Setting | Default | What it does |
|---|---|---|
| `VORI_PERMISSION_MODE` | `full_auto` | How much the agent does without asking: `read_only`, `ask`, `edit` or `full_auto` |
| `VORI_EXTRA_DIRS` | `~` | Folders the agent is given besides the project, separated by commas. Empty means none |
| `VORI_STATE_PORT` | `8765` | Port for the web page |
| `VORI_KOKORO_VOICE` | `af_heart` | The voice you hear |
| `VORI_HOME` | `~/.vori` | Where Ginu keeps its data |

The rest are in [docs/configuration.md](docs/configuration.md).

## Online features

Ginu works without any of these.

| Feature | What it needs | How to avoid it |
|---|---|---|
| Phone remote | A ginu.ai account, or your own relay and account service. Neither is in this repository | `VORI_REMOTE=0` |
| Usage statistics | Nothing; on by default | `VORI_STATS=0` |
| Update check and service notices | Nothing; on by default, read from ginu.ai | Point `VORI_RELEASES_BASE_URL` at your own host |
| Bug reports | Nothing; sent only when you press send | Don't send one |

## Troubleshooting

**"state server failed to start: OSError(48…)" and no web page.** Something
else is using port 8765, often the installed Ginu app. Quit it, or use another
port: `VORI_STATE_PORT=8766 uv run ginu`, then open
<http://127.0.0.1:8766>.

**It can't hear you.** On a Mac, open System Settings, Privacy & Security,
Microphone, and allow your terminal. Then start Ginu again. Say "hey Ginu"
first: it waits for its name.

**It hears itself.** Use headphones, or
[build the echo canceller](docs/mac.md#using-loudspeakers).

**It listens but never answers.** Run `claude` (or your agent) on its own and
check it is signed in.

**The web page stays on "starting Ginu".** It only connects in your computer's
default browser. Open it there, and not in a private window.

**It sits on "warming up".** The first start is downloading models.

**The web page looks plain or out of date.** Run
`pnpm --filter vori-web build`, then reload.

**A word is skipped when spoken.** Ginu leaves out a GPL-licensed pronunciation
fallback, so words missing from its dictionary are not read out. See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md#dependency-licence-audit).

## How it works

```
microphone → speech to text → "have they finished?" → your agent
speakers   ← text to speech ←        reply          ←
```

One Python program, the engine, does all of this and serves the web page. The
desktop app, the VS Code extension and the phone apps are windows onto it.
[docs/architecture.md](docs/architecture.md) explains the parts.

| Folder | What's in it |
|---|---|
| `vori/` | The engine (Python). `vori` is the project's internal name |
| `vori-web/` | The web page (React) |
| `vori-desktop/` | The desktop app (Tauri, Rust) |
| `vori-vscode/` | The VS Code extension |
| `vori-ios/`, `vori-android/` | The phone apps |
| `vori-site/` | The ginu.ai website and user guide |
| `vori-types/` | Message formats shared by the engine and the web page |
| `native/` | Echo-cancelling audio code |
| `scripts/` | Tests and build tools |

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers setting up, testing and sending a
change. Please report security problems privately, as described in
[SECURITY.md](SECURITY.md). Changes are listed in
[CHANGELOG.md](CHANGELOG.md).

## Licence

Ginu is open source under the [Apache License, Version 2.0](LICENSE).
Copyright 2026 Sunny Prakash Tiwari; see [NOTICE](NOTICE).

The licence gives no right to use the Ginu name or logo. If you distribute a
modified version, give it your own name and mark.

Software by others that ships inside the app is listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
