# Page ↔ host messages, v1

The contract between vori-web's `/ide/:id` route (design T16) and this
extension's host. The types and the validator are `src/protocol.ts`; this file
is the readable copy. Not shipped in the VSIX.

## How messages travel

```
/ide page (iframe, http://127.0.0.1:<port>)
   ⇅ window.parent.postMessage / message events
outer webview script (src/html.ts)
   ⇅ acquireVsCodeApi().postMessage / webview.postMessage
extension host (src/extension.ts)
```

- The page posts to `window.parent` with target origin `*` (the webview's own
  origin is not knowable from inside the frame). Every message is an object
  with `v: 1` and a `type`.
- The outer script relays only messages whose `source` is the iframe and whose
  `origin` is vori's. The host validates every field again and drops anything
  that doesn't parse. Nothing is coerced.
- Host messages arrive in the page as `message` events with origin
  `vscode-webview://…`. The page should accept only `v: 1` objects from
  `window.parent`.

## The frame URL

`/ide/<tab id or "new">?host=vscode&scheme=<uriScheme>&folder=<abs path>&win=<window id>`

The address also ends in `#key=<launch key>`, read from `run/launch-key`. The engine's socket wants it; the page takes it out of its address as it loads.

`win` is the window's id (`vscode.env.sessionId`). The page sends `ide_alive {win, folder}` every ~15 s and `ide_detach {win}` when it unloads; the extension also `POST /ide-detach?win=` from `deactivate`. A folder with no live window for 45 s (+15 s grace) has its open chats closed by the engine, so a closed or crashed window leaves nothing listed. A reload re-attaches inside the grace and keeps them.

`<tab id>` is the tab last in front in this folder, from the page's own
`status` messages. If it doesn't resolve, the page refuses and offers a new
chat (decision 0035). It never rebinds.

## Page → host

| type | fields | host does |
|---|---|---|
| `ready` | `acts: string[]` | Marks the page live (cancels the 10 s "Can't show Ginu here." deadline), then sends `hello`, `focus` and the current `selection`. Send it once the socket's hello arrives. |
| `status` | `state: idle\|busy\|needs-you`, `tabs: {id, title, state}[]`, `front: id\|null` | Status bar dot; remembers `front` for the next frame URL; the URI handler checks tab ids against `tabs`. Tab `state`: `idle`, `busy`, `needs-you`, `parked`, `error`. Send on every change. |
| `open` | `path`, `line: number\|null` | Opens the file at the line, if its real path is inside a workspace folder; otherwise refused and logged. |
| `confirmPaths` | `id: int`, `paths: string[]` (≤100) | Answers `confirmed` with the subset that are real files inside the workspace. Inline code becomes a link only after this. |
| `reveal` | — | Shows the panel without taking focus. |
| `focusEditor` | — | Moves focus back to the editor. |
| `notify` | `key`, `level: info\|warning`, `text`, `actions: {id, label}[]` (≤3), `when: always\|hidden` | A VS Code notification. `hidden` shows only while the panel isn't visible (permission asks); one per `key` while it is on screen. A picked action comes back as `notifyAction`. |
| `openExternal` | `url` (absolute `http:`, `https:` or `mailto:`; ≤2000 chars) | A link in a reply. Opened with VS Code's `openExternal` (which asks before opening a site). Any other scheme is dropped. |
| `openVori` | `path` (starts with one `/`) | Opens `http://127.0.0.1:<port><path>` in the browser (the board, a task). |

## Host → page

| type | fields |
|---|---|
| `hello` | `host: "vscode"`, `scheme`, `folder`, `theme` |
| `selection` | `ref: {path, from, to} \| null`, `ask: boolean`. `path` is a real path inside the workspace; lines are 1-based and inclusive. `ask: true` means **Ask Ginu about this**: focus the composer with the chip. |
| `focus` | `focused: boolean`, `ts: number` (ms since epoch). The page forwards it as the engine act `ide_focus {focused, tab, ts}` (tab = the one in front; a tab switch re-reports with the page's clock). The engine keeps the last 64 and answers "focus at onset"; a stamp after the onset never counts. |
| `theme` | `theme: light\|dark\|high-contrast\|high-contrast-light` |
| `showTab` | `tab`: bring that tab to the front. Only ids the page reported in `status`. |
| `confirmed` | `id`, `paths: {path, abs}[]` |
| `notifyAction` | `key`, `action` |
| `vars` | `kind: light\|dark\|high-contrast\|high-contrast-light`, `vars: {"--vscode-…": value}`. Sent by the outer webview script itself (not the extension host) when the page says `ready` and whenever the editor theme changes: the page is another origin and can't inherit the editor's CSS variables. The page keeps only `--vscode-*` names with plain values and maps its tokens onto them. |

## Compatibility

The engine serves the page, so the page and the engine always match. The host
detects an engine too old for the extension from `hello.acts` (no `ide_open`)
before framing anything. A message type the host doesn't know is dropped, so
a newer page degrades rather than breaks against an older extension.
