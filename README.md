# Ginu

Ginu is a voice layer for coding-agent CLIs. You talk; it transcribes you
locally, decides when you have finished your turn, hands the words to an agent
CLI such as Claude Code, and speaks the reply back. Speech recognition, turn
detection and speech synthesis all run on your own machine. A browser UI shows
the conversation, the tasks the agent is running and their state.

Ginu is **source-available under the Functional Source License** (FSL-1.1, with
Apache 2.0 as the future licence). It is not open source. See [Licence](#licence).

The Python package is called `vori`, and so are most directories. That is the
codebase's internal name. The product and the command are `ginu`.

## What is in this repository

| Path | What it is |
|---|---|
| `vori/` | The engine (Python 3.12): audio in and out, turn-taking, the agent bridges, tasks, memory, extensions, the local state server |
| `vori-web/` | The main UI (React, Vite, TypeScript), served by the engine on `127.0.0.1:8765` |
| `vori-types/` | Protocol types shared by the engine and the UI, generated from Python by `vori-types/generate.py` |
| `vori-desktop/` | Desktop shell (Tauri, Rust). It starts the engine as a child process and shows the UI in a window and a tray |
| `vori-site/` | The website and user guide (Astro). The in-app help is generated from its guide |
| `vori-vscode/` | VS Code extension that starts Ginu and connects the editor to it |
| `vori-ios/`, `vori-android/` | Phone apps for the remote session |
| `native/` | Native audio helpers: `aec_io.swift` (macOS voice processing) and `aec3/` (WebRTC AEC3, built with Meson) |
| `scripts/` | Tests (`test_*.py`), evals and benchmarks, build and release tooling |
| `build/` | Inputs to the release checks (licence exceptions, operator-identity patterns) |
| `docs/` | [Architecture](docs/architecture.md), [configuration](docs/configuration.md), [files Ginu keeps on your machine](docs/machine-local-state.md), and the info-panel copy the UI lint checks against |

## Requirements

- macOS on Apple Silicon is the primary platform. Linux and Windows run the
  same engine with different speech and audio backends (see
  [architecture](docs/architecture.md#audio)).
- Python 3.12 and [uv](https://docs.astral.sh/uv/).
- Node.js and pnpm 11 (the version is pinned in `package.json`).
- At least one supported agent CLI, installed and signed in: Claude Code
  (`claude`), Codex CLI (`codex`) or Gemini CLI (`gemini`). Claude Code is the
  default. DeepSeek models run through Claude Code.
- A microphone and speakers. Headphones work best. On a laptop speaker Ginu
  relies on echo cancellation.
- Optional: `tmux` for the Shell area, and Rust for the desktop shell.

Speech models download on first use into `~/.vori/models/`, or into the
Hugging Face cache for the models fetched from Hugging Face. The default
speech model alone is over 1 GB.

`uv sync` leaves out the espeak-ng fallback that Kokoro's text-to-phoneme
step can use, because it is GPL-licensed (see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md#dependency-licence-audit)).
Without it, a word that is not in Kokoro's dictionary is skipped when spoken.
The released app behaves the same way.

## Run it from source

```sh
uv sync                       # Python dependencies into .venv
pnpm install                  # JavaScript dependencies for the workspace
pnpm --filter vori-web build  # build the UI into vori-web/dist

uv run ginu                   # talk about the current directory
uv run ginu -C ~/code/app     # talk about another project
uv run ginu --text            # start in text mode: type instead of speaking
```

Open <http://127.0.0.1:8765> for the UI. If `vori-web/dist` has not been
built, the engine serves a smaller fallback page from `vori/web/`.

`./vm` is a zsh launcher that does the same with the checkout's `.venv`, from
any directory: `./vm`, `./vm ~/code/app`, `./vm --text`. It exits if a session
already answers on 8765, and first stops any stale `python -m vori` process
(set `VORI_KEEP_STALE=1` to skip that). `./vm --restart` asks a running
session to restart, and `./vm --log` follows the session log.

`uv run ginu --help` lists every flag. The ones you are most likely to need:

| Flag | Effect |
|---|---|
| `-C, --workdir DIR` | The project the agent CLI works in (default: the current directory) |
| `--model ALIAS` | Model alias passed to the agent CLI, for example `opus` or `sonnet` |
| `--voice NAME` | Kokoro voice (default `af_heart`) |
| `--input-device`, `--output-device` | Microphone and speaker, by index or by part of the name |
| `--text` | Start in text mode: you type, and speech does not start turns. `/voice` or Ctrl-T switches back |
| `--no-mic` | Run without opening the microphone |
| `--mute` | Same as `--text`: start in text mode with the speaker off |
| `--debug` | Verbose logging |

Configuration is mostly environment variables. See
[docs/configuration.md](docs/configuration.md).

## Develop

**UI.** Run the engine, then the Vite dev server:

```sh
uv run ginu                   # engine on 8765
pnpm --filter vori-web dev    # UI on http://localhost:5173, proxying /ws and /audio to 8765
```

Use 5173 while working on the UI. Port 8765 serves whatever was last built
into `vori-web/dist`, so it can show you a stale UI.

**Protocol types.** After changing the state schema in Python, regenerate the
TypeScript types with `pnpm generate`. `pnpm generate:check` fails if they are
out of date.

**Help text.** `vori-web/src/help/help.generated.json` and
`vori/help_seed/help.json` are generated from `vori-site/src/content/` by
`node vori-web/scripts/sync-help-source.mjs`. Vite, vitest, `pnpm build`,
`pnpm lint` and `taskctl help` all run it for you. The output is gitignored.

**UI rules the lint enforces.** `pnpm lint` checks the UI against its design
system:

- text sizes come only from the role classes (`text-label`, `text-body`,
  `text-subhead`, `text-heading`, `text-title`, `text-display`)
- colours, spacing, dividers and surfaces come from the tokens in
  `vori-web/src/index.css`
- every info panel's copy in `vori-web/src/infopanel/content.ts` must match
  `docs/info-panel-copy.md` word for word, within 60 words per entry

**Desktop shell.** `pnpm --filter vori-desktop dev` builds and runs the
Tauri app. A dev build has no bundled Python runtime, so run
`uv run ginu dev link` once first: it records this checkout's Python in
`~/.vori/runtime.json`, which the shell uses when it has no bundle. An
installed app always uses its own bundled runtime.

## Test

```sh
uv run python scripts/run_offline_tests.py          # every scripts/test_*.py, offline
uv run python scripts/test_turnstate.py             # one test file on its own
pnpm --filter vori-web test                         # UI unit tests (vitest)
pnpm --filter vori-web typecheck                    # vitest does not typecheck
pnpm lint                                           # UI and site lint
pnpm --filter vori-site test                        # website tests
(cd vori-vscode && pnpm install && pnpm test)        # VS Code extension tests (its own pnpm project)
cargo test --manifest-path vori-desktop/src-tauri/Cargo.toml
```

Each Python test is a standalone script that exits non-zero on failure.
`run_offline_tests.py` runs them all, each in its own scratch `VORI_HOME`,
and prints one pass, fail or skip line per file. Tests that need a live
microphone, a signed-in CLI or a real machine's logs are listed in its `SKIP`
table with the reason. Tests that need a `tmux` binary are skipped when there
is none. Six speech tests need real model weights. They use whatever
`VORI_OFFLINE_WEIGHTS` points at (`scripts/ci_stt_weights.py` prepares one).

## Evals and benchmarks

These need real hardware or real models and are run by hand:

| Script | Measures |
|---|---|
| `scripts/eval_ears.py` | Records you reading a line, then compares Whisper model sizes for accuracy and latency |
| `scripts/eval_mouth.py` | Plays the same paragraph through several Kokoro voices and reports speed against real time |
| `scripts/eval_addressing.py` | Accuracy of the addressing classifier (is this speech meant for Ginu?) on text you supply |
| `scripts/bench_stt_role.py --clips DIR` | The speech backend this machine selects, its latency and its word error rate on a folder of clips with a `corpus.json` |
| `scripts/compactbench.py` | Context-swap behaviour against two real `claude` processes |
| `scripts/check_voice_id.py` | Records 8 s from the mic (or reads `--wav`) and prints whether your pitch separates from the Kokoro voice's, which the echo check relies on |

## Package

`scripts/runtime_tree.py` builds a self-contained Python runtime for a
target from that target's `requirements-<target>.txt`.
`scripts/release.py` builds, signs and checks the macOS app, and
`scripts/release_gate.py` runs the artefact checks: licences, secrets,
operator identity and the shipped help. Publishing needs your own signing
identity and hosting, which these scripts read from the environment.
`.github/workflows/` holds the Linux and Windows CI jobs.

## Hosted services

The engine runs locally. A few features talk to a server, and the defaults
point at the Ginu project's own: the phone remote relay, account sign-in,
update checks, service notices, bug reports you choose to send, and
anonymous usage statistics (only sent if the user opts in during first run).
Each of the engine's URLs can be overridden or the feature switched off. The
desktop app's own update feed is set in `vori-desktop/src-tauri/tauri.conf.json`.
See [configuration](docs/configuration.md#hosted-services).

## Licence

Ginu is source-available under the [Functional Source License, Version 1.1,
ALv2 Future License](LICENSE) (FSL-1.1-ALv2). You may use, copy, modify and
redistribute it for any purpose except a Competing Use, as the licence
defines it. Two years after each version is released, that version also
becomes available under the Apache License 2.0.

Third-party components that ship inside the app are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
