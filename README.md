<p align="center">
  <a href="https://ginu.ai"><img src="docs/assets/hero.png" width="100%" alt="Ginu. Talk to the coding agent you already use. Works with Claude Code, Codex CLI and Gemini CLI."></a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache_2.0-b3561a?style=flat-square" alt="License: Apache 2.0"></a>
  <a href="#which-computers-it-runs-on"><img src="https://img.shields.io/badge/status-open_beta-3e5f86?style=flat-square" alt="Status: open beta"></a>
  <a href="#quick-start-on-a-mac"><img src="https://img.shields.io/badge/python-3.12-2f6f58?style=flat-square" alt="Python 3.12"></a>
  <a href="CONTRIBUTING.md"><img src="https://img.shields.io/badge/contributions-welcome-5f5c55?style=flat-square" alt="Contributions welcome"></a>
</p>

<p align="center">
  <a href="https://ginu.ai/download"><b>Download</b></a> &nbsp;·&nbsp;
  <a href="#quick-start-on-a-mac"><b>Run from source</b></a> &nbsp;·&nbsp;
  <a href="https://ginu.ai/guide"><b>Guide</b></a> &nbsp;·&nbsp;
  <a href="docs/architecture.md"><b>Architecture</b></a> &nbsp;·&nbsp;
  <a href="CONTRIBUTING.md"><b>Contribute</b></a>
</p>

---

Your coding agent works for minutes, then stops to ask a question. If you've
walked away, it sits there waiting.

**Ginu gives it a voice.** Say what you want, hand off a few jobs, and go make
lunch. Ginu tells you out loud when something finishes or needs a decision, and
you can cut in while it's talking.

It's free, and it runs on the Claude Code, Codex CLI or Gemini CLI you already
have.

<p align="center">
  <img src="docs/assets/demo.gif" width="100%" alt="Ginu splits a spoken request into five background tasks, then shows an explanation on its scratchpad">
</p>

<p align="center"><sub>The real app, showing made-up data.</sub></p>

## What you get

<table>
<tr>
<td width="50%" valign="top"><h3>🎙️ A real conversation</h3>Ginu works out when you've finished speaking. Interrupt it mid-sentence and it stops to listen.</td>
<td width="50%" valign="top"><h3>🧵 A team, not one chat</h3>Hand work to background agents. Each gets its own git branch and folder, so they don't trip over each other.</td>
</tr>
<tr>
<td width="50%" valign="top"><h3>🔒 Speech stays local</h3>Your voice is turned into text, and replies into speech, on your own computer.</td>
<td width="50%" valign="top"><h3>🔑 Your agent, your plan</h3>No new model subscription. Ginu runs the command-line agent you're already signed in to.</td>
</tr>
<tr>
<td width="50%" valign="top"><h3>🧠 Memory you can read</h3>What it remembers is kept as notes on your computer. Open them, fix them or delete them.</td>
<td width="50%" valign="top"><h3>📱 Desk, editor or phone</h3>Use the desktop app, a browser, VS Code, or your phone. The phone needs a ginu.ai account.</td>
</tr>
</table>

## How it works

```mermaid
flowchart LR
    You([You speak]) --> STT[Speech to text]
    STT --> Turn{Finished?}
    Turn -- yes --> Agent[Your agent<br/>Claude · Codex · Gemini]
    Agent --> TTS[Text to speech]
    TTS --> Hear([You hear it])
    Agent --> Tasks[Background tasks]
    Tasks -. done, or needs you .-> Agent
    subgraph local [On your computer]
      STT
      Turn
      TTS
      Tasks
      Agent
    end
    Agent <--> Cloud[(Your agent's provider)]
```

More in [docs/architecture.md](docs/architecture.md).

## Read this first

> [!WARNING]
> **The agent acts without asking.** Ginu starts in Full auto: the agent edits
> files and runs commands by itself, and can reach your whole home folder.

It still asks before pushing, publishing, using `sudo`, deleting outside the
project, rewriting git history or changing system settings. Gemini is the
exception: it can't ask, so nothing stops it.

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
features talk to ginu.ai; see [Online features](docs/help.md#online-features).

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

More ways to start it:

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

Stuck? See [docs/help.md](docs/help.md) for troubleshooting, updating and
uninstalling. Every setting is in [docs/configuration.md](docs/configuration.md).

## Contributing

Ginu is built in the open, and help is welcome. Testing on Windows and Linux
would help most right now.

[CONTRIBUTING.md](CONTRIBUTING.md) covers setting up, testing and sending a
change. Please report security problems privately, as described in
[SECURITY.md](SECURITY.md). Changes are listed in
[CHANGELOG.md](CHANGELOG.md).

<details>
<summary><b>What's in each folder</b></summary>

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

</details>

## Licence

Ginu is open source under the [Apache License, Version 2.0](LICENSE).
Copyright 2026 Sunny Prakash Tiwari; see [NOTICE](NOTICE).

The licence gives no right to use the Ginu name or logo. If you distribute a
modified version, give it your own name and mark.

Software by others that ships inside the app is listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

<p align="center"><br><a href="https://ginu.ai"><b>ginu.ai</b></a><br><sub>The work runs. The decisions wait for you.</sub></p>
