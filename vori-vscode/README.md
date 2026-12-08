# Ginu for VS Code

Talk to the Ginu running on your machine about the folder open in this window.
Ginu works in your real files, on the branch you have checked out. Memory,
projects and the team are shared with the Ginu app; conversations aren't.

The extension doesn't run Ginu itself. It finds the Ginu on this machine, or
starts the Ginu app in the background, and shows the chat Ginu serves.

## Using it

- Click the **Ginu** icon in the activity bar. The chat opens in the right-hand
  (secondary) sidebar, which needs VS Code 1.106 or newer; older versions show
  the chat in the left sidebar instead. If Ginu isn't running, press
  **Start Ginu**. A cold start can take a minute while its models load.
- **Ginu: Open Chat** (Command Palette, `⌥⌘G` on macOS, `Ctrl+Alt+G`
  elsewhere) opens the chat from anywhere.
- **Ask Ginu about this** (editor right-click menu, `⌥⌘K` on macOS,
  `Ctrl+Alt+K` elsewhere) sends your selection as a reference to the file and
  lines, not as pasted text.
- Paths in Ginu's replies open the file at that line. Only files inside this
  window's folders open.
- When Ginu needs a yes from you and the panel is hidden, VS Code shows a
  notification.

## Requirements

- The Ginu app, installed and set up on this machine.
- A local folder. Remote workspaces (SSH, WSL, containers) aren't supported in
  this version.

## Settings

| Setting | What it does |
|---|---|
| `vori.autoStart` | Start Ginu when the panel first opens. Off by default. |
| `vori.launchCommand` | Run this command in a terminal to start Ginu, instead of the app. For a source checkout. |
| `vori.port` | The port Ginu listens on. Default `8765`. |

All three are user settings only. A folder's `.vscode/settings.json` can't set
them.

---

## Development

The extension is glue: the chat UI is vori-web's `/ide/:id` route, served by
the running engine and framed in the webview, so the extension and the engine
never disagree about the UI. If the frame has not said `ready` within 10
seconds, the panel shows "Can't show Ginu here."

```sh
pnpm install          # in vori-vscode/ — its own pnpm root, outside the repo workspace
pnpm test             # vitest unit tests
pnpm typecheck        # tsc --noEmit (vitest does not typecheck)
pnpm package          # typecheck, test, bundle, vori-<version>.vsix, check its file list and size
sh smoke/run.sh       # macOS: the packaged VSIX in an isolated VS Code, against a fake vori
code --install-extension vori-0.1.0.vsix
```

`src/` is pure modules (`launcher`, `lock`, `probe`, `protocol`, `confine`,
`uri`, `html`, `layout`, `detach`, `constants`) and one glue file,
`extension.ts`.
The page ↔ host message contract the `/ide` route must speak is in
`vori-vscode/PROTOCOL.md`.

The publisher is the placeholder `vori-dev`. Changing it is `PUBLISHER` in `src/constants.ts` and
`publisher` in `package.json`; `pnpm package` fails if they differ.
