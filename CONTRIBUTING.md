# Contributing

Bug reports, fixes and documentation are all welcome. Reports from Windows and
Linux are especially useful, because nobody has tried this repository there yet.

For anything larger than a small fix, please open an issue first so we can
agree on the approach. Report security problems privately: see
[SECURITY.md](SECURITY.md).

## Set up

Follow the quick start in the [README](README.md#quick-start-on-a-mac). To run
every test you also need:

```sh
brew install minisign tmux
pnpm --filter vori-site exec playwright install chromium
```

and [Rust](https://rustup.rs/) for the desktop app. Without
[minisign](https://jedisct1.github.io/minisign/) `test_minisign_signing` fails,
and without the Chromium download four website tests fail. On Ubuntu and
Debian, install minisign and tmux with `apt`.

## Run the tests

```sh
pnpm lint                                    # web page and website style rules
pnpm --filter vori-web typecheck             # the tests don't check types
pnpm --filter vori-web test                  # web page
uv run python scripts/run_offline_tests.py   # engine, about 26 minutes
uv run python scripts/test_turnstate.py      # or just one engine test
pnpm --filter vori-site test                 # website
cargo test --manifest-path vori-desktop/src-tauri/Cargo.toml   # desktop app
(cd vori-vscode && pnpm install && pnpm test)                  # VS Code extension
```

Run the ones for the part you changed. Each engine test is a separate script
that exits non-zero when it fails. A few need a microphone or a signed-in
agent, so the runner skips those and says why.

Six speech tests need real models. They use the folder named in
`VORI_OFFLINE_WEIGHTS`; `scripts/ci_stt_weights.py` prepares one.

## Work on the web page

Run the engine in one terminal and the development server in another:

```sh
uv run ginu
pnpm --filter vori-web dev
```

Use <http://localhost:5173>. Port 8765 shows the last thing you built, which
may be out of date.

`pnpm lint` checks the design rules:

- text sizes come from `text-label`, `text-body`, `text-subhead`,
  `text-heading`, `text-title` and `text-display`
- colours, spacing, dividers and surfaces come from the tokens in
  `vori-web/src/index.css`
- each info panel's text in `vori-web/src/infopanel/content.ts` matches
  `docs/info-panel-copy.md` word for word, in at most 60 words

Two sets of files are generated:

- **Message types.** After changing the state schema in Python, run
  `pnpm generate`. `pnpm generate:check` fails if you forget.
- **Help text.** It is made from `vori-site/src/content/` when you build, test
  or lint. Don't edit or commit the output.

## Work on the desktop app

See [docs/mac.md](docs/mac.md#work-on-the-desktop-app).

## Measure speech and turn-taking

These scripts need real hardware or models, so run them by hand:

| Script | What it measures |
|---|---|
| `scripts/eval_ears.py` | Accuracy and speed of different Whisper sizes, on your voice |
| `scripts/eval_mouth.py` | Speed of several speaking voices |
| `scripts/eval_addressing.py` | Whether Ginu can tell it is being spoken to |
| `scripts/bench_stt_role.py --clips DIR` | Speed and word error rate on a folder of clips |
| `scripts/compactbench.py` | How a long conversation is handed to a fresh agent |
| `scripts/check_voice_id.py` | Whether your pitch differs from the speaking voice, used to ignore echo |

## Send a change

1. Make one change per pull request.
2. Add or update a test. If you fixed a bug, the test should fail without your
   fix. Don't loosen a test to make it pass.
3. If users will notice, add a line under `Unreleased` in
   [CHANGELOG.md](CHANGELOG.md).
4. Say what you changed, why, how you tested it, and on which system.

Don't commit passwords, tokens, recordings, or anything from `~/.vori`.

Some comments mention files in a `notes/` folder, or documents under `docs/`,
that aren't in this repository. They are the project's older internal notes,
and you don't need them.

By sending a change you agree to license it under the
[Apache License 2.0](LICENSE), as section 5 of that licence describes. Please
follow the [code of conduct](CODE_OF_CONDUCT.md).
