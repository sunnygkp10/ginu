# Help

Fixing problems, updating and uninstalling. For first-time setup, see the
[README](../README.md#quick-start-on-a-mac).

## Troubleshooting

**"state server failed to start: OSError(48…)" and no web page.** Something
else is using port 8765, often the installed Ginu app. Quit it, or use another
port: `VORI_STATE_PORT=8766 uv run ginu`, then open
<http://127.0.0.1:8766>.

**It can't hear you.** On a Mac, open System Settings, Privacy & Security,
Microphone, and allow your terminal. Then start Ginu again. Say "hey Ginu"
first: it waits for its name.

**It hears itself.** Use headphones, or
[build the echo canceller](mac.md#using-loudspeakers).

**It listens but never answers.** Run `claude` (or your agent) on its own and
check it is signed in.

**The web page never connects.** It works only in your computer's
default browser. Open it there, and not in a private window.

**It sits on "warming up".** The first start is downloading models.

**The web page looks plain or out of date.** Run
`pnpm --filter vori-web build`, then reload.

**A word is skipped when spoken.** Ginu leaves out a GPL-licensed pronunciation
fallback, so words missing from its dictionary are not read out. See
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md#dependency-licence-audit).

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

## Online features

Ginu works without any of these.

| Feature | What it needs | How to avoid it |
|---|---|---|
| Phone remote | A ginu.ai account, or your own relay and account service. Neither is in this repository | `VORI_REMOTE=0` |
| Usage statistics | Nothing; on by default | `VORI_STATS=0` |
| Update check and service notices | Nothing; on by default, read from ginu.ai | Point `VORI_RELEASES_BASE_URL` at your own host |
| Bug reports | Nothing; sent only when you press send | Don't send one |
