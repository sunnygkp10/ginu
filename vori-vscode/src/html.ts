// The webview's own HTML: either one of the host's small state pages
// (design §9), or the outer page that frames vori's `/ide` route and relays
// messages between it and the extension host (design §7, T20).
//
// CSP (design §8): scripts and styles by nonce only; the only frame allowed
// is the engine's own origin; nothing else loads. Text is sized and coloured
// by VS Code's theme variables, never by a number of our own.

import { IFRAME_READY_MS } from "./constants";

export type PanelView =
  | { kind: "checking" }
  | { kind: "launcher" }
  | { kind: "remote" }
  | { kind: "noFolder" }
  | { kind: "setup" }
  | { kind: "notRunning" }
  | { kind: "starting"; by: "this" | "other" | "command" }
  | { kind: "notInstalled" }
  | { kind: "didntStart"; by: "this" | "other" | "command" }
  | { kind: "portBusy"; port: number }
  | { kind: "tooOld"; version: string }
  | { kind: "stopped" }
  | { kind: "blocked" }
  | { kind: "connected"; src: string };

/** Commands the host pages' own buttons may send. A fixed set: the
 *  extension host ignores anything else. */
export const UI_COMMANDS = ["start", "openVori", "download", "showLog", "retry",
                            "openInBrowser", "blocked", "openChat"] as const;
export type UiCommand = typeof UI_COMMANDS[number];

/** The VS Code theme variables the chat page needs. The page is a different
 *  origin, so it can't inherit `--vscode-*` from this webview; the outer
 *  script reads these and sends them down (PROTOCOL.md, `vars`). A fixed
 *  list: the page maps its own tokens onto these and nothing else. */
export const THEME_VARS = [
  "--vscode-font-family", "--vscode-editor-font-family",
  "--vscode-foreground", "--vscode-descriptionForeground", "--vscode-disabledForeground",
  "--vscode-errorForeground", "--vscode-focusBorder", "--vscode-contrastBorder", "--vscode-contrastActiveBorder",
  "--vscode-sideBar-background", "--vscode-sideBar-foreground", "--vscode-editor-background",
  "--vscode-editorWidget-background", "--vscode-panel-border", "--vscode-widget-border", "--vscode-widget-shadow",
  "--vscode-input-background", "--vscode-input-foreground", "--vscode-input-border", "--vscode-input-placeholderForeground",
  "--vscode-button-background", "--vscode-button-foreground", "--vscode-button-hoverBackground",
  "--vscode-button-secondaryBackground", "--vscode-button-secondaryForeground", "--vscode-button-border",
  "--vscode-list-hoverBackground", "--vscode-list-activeSelectionBackground", "--vscode-list-activeSelectionForeground",
  "--vscode-textLink-foreground", "--vscode-textLink-activeForeground",
  "--vscode-textCodeBlock-background", "--vscode-textBlockQuote-background", "--vscode-textBlockQuote-border",
  "--vscode-editor-findMatchHighlightBackground", "--vscode-editor-findMatchBackground",
  "--vscode-charts-green", "--vscode-charts-blue", "--vscode-charts-yellow", "--vscode-charts-red",
  "--vscode-scrollbarSlider-background", "--vscode-scrollbarSlider-hoverBackground",
] as const;

function esc(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]!));
}

const STYLE = `
html,body{margin:0;padding:0;height:100%;color:var(--vscode-foreground);
  font-family:var(--vscode-font-family);background:transparent}
.state{padding:16px 14px;line-height:1.5}
.state p{margin:0 0 10px}
.state .quiet{color:var(--vscode-descriptionForeground)}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
button{font-family:inherit;font-size:inherit;border:1px solid var(--vscode-button-border,transparent);
  padding:4px 12px;border-radius:2px;cursor:pointer;
  color:var(--vscode-button-foreground);background:var(--vscode-button-background)}
button:hover{background:var(--vscode-button-hoverBackground)}
button.secondary{color:var(--vscode-button-secondaryForeground);background:var(--vscode-button-secondaryBackground)}
button.secondary:hover{background:var(--vscode-button-secondaryHoverBackground)}
iframe{border:0;width:100%;height:100%;display:block}
`;

function button(cmd: UiCommand, label: string, secondary = false): string {
  return `<button data-cmd="${cmd}"${secondary ? ' class="secondary"' : ""}>${esc(label)}</button>`;
}

function stateBody(v: Exclude<PanelView, { kind: "connected" }>): string {
  switch (v.kind) {
    case "launcher":
      return `<p>Ginu's chat opens in the right-hand sidebar.</p>
<div class="row">${button("openChat", "Open Ginu Chat")}</div>`;
    case "checking":
      return `<p class="quiet">Looking for Ginu…</p>`;
    case "remote":
      return `<p>Ginu works with local folders in this version.</p>`;
    case "noFolder":
      return `<p>Open a folder to talk to Ginu about it.</p>`;
    case "setup":
      return `<p>Finish setting up Ginu first.</p>
<p class="quiet">Open the Ginu app and follow its setup. This panel connects once Ginu is running.</p>
<div class="row">${button("openVori", "Open Ginu")}${button("download", "Get Ginu", true)}</div>`;
    case "notRunning":
      return `<p>Ginu isn't running.</p><div class="row">${button("start", "Start Ginu")}</div>`;
    case "starting":
      return v.by === "other"
        ? `<p>Starting Ginu…</p><p class="quiet">Another VS Code window is starting it.</p>`
        : `<p>Starting Ginu…</p><p class="quiet">This can take a minute while its models load.</p>`;
    case "notInstalled":
      return `<p>Ginu isn't installed.</p><div class="row">${button("download", "Get Ginu")}</div>`;
    case "didntStart":
      return `<p>Ginu didn't start.</p>${v.by === "command"
        ? `<p class="quiet">Check the Ginu terminal for what went wrong.</p>` : ""}
<div class="row">${button("showLog", "Show log", true)}${button("retry", "Try again")}</div>`;
    case "portBusy":
      return `<p>Port ${v.port} is in use by another program.</p>
<p class="quiet">Ginu needs it. Close that program, or change <code>vori.port</code> if you moved Ginu.</p>
<div class="row">${button("retry", "Try again")}</div>`;
    case "tooOld":
      return `<p>This Ginu is too old for the VS Code extension. Update Ginu.</p>${v.version
        ? `<p class="quiet">Running: ${esc(v.version)}</p>` : ""}
<div class="row">${button("retry", "Check again", true)}</div>`;
    case "stopped":
      return `<p>Ginu stopped.</p><div class="row">${button("start", "Start Ginu")}</div>`;
    case "blocked":
      return `<p>Can't show Ginu here.</p>
<p class="quiet">The panel couldn't load Ginu's page.</p>
<div class="row">${button("openInBrowser", "Open in browser")}${button("retry", "Try again", true)}</div>`;
  }
}

export function renderHtml(v: PanelView, nonce: string, origin: string): string {
  const csp = [`default-src 'none'`, `script-src 'nonce-${nonce}'`, `style-src 'nonce-${nonce}'`,
               `frame-src ${origin}`].join("; ");
  const head = `<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style nonce="${nonce}">${STYLE}</style></head>`;
  if (v.kind !== "connected") {
    return `${head}<body><div class="state">${stateBody(v)}</div>
<script nonce="${nonce}">
const vscode = acquireVsCodeApi();
document.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest("button[data-cmd]");
  if (b) vscode.postMessage({ from: "ui", cmd: b.dataset.cmd });
});
</script></body></html>`;
  }
  return `${head}<body><iframe id="f" src="${esc(v.src)}" allow="clipboard-read; clipboard-write"></iframe>
<script nonce="${nonce}">
const vscode = acquireVsCodeApi();
const ORIGIN = ${JSON.stringify(origin)};
const f = document.getElementById("f");
let ready = false;
// Theme: this document carries VS Code's variables; the framed page, being
// another origin, gets the ones it maps from, and again whenever they change.
const VARS = ${JSON.stringify(THEME_VARS)};
function themeKind() {
  const c = document.body.classList;
  return c.contains("vscode-high-contrast-light") ? "high-contrast-light"
    : c.contains("vscode-high-contrast") ? "high-contrast"
    : c.contains("vscode-light") ? "light" : "dark";
}
function pushTheme() {
  if (!f.contentWindow) return;
  const cs = getComputedStyle(document.documentElement);
  const vars = {};
  for (const n of VARS) { const v = cs.getPropertyValue(n).trim(); if (v) vars[n] = v; }
  f.contentWindow.postMessage({ v: 1, type: "vars", kind: themeKind(), vars }, ORIGIN);
}
f.addEventListener("load", pushTheme);
new MutationObserver(pushTheme).observe(document.documentElement, { attributes: true, attributeFilter: ["style", "class"] });
new MutationObserver(pushTheme).observe(document.body, { attributes: true, attributeFilter: ["class"] });
window.addEventListener("message", (ev) => {
  if (ev.source === f.contentWindow) {
    // Page to host: its own origin and the v1 envelope, or dropped here.
    // The host checks every field again.
    if (ev.origin !== ORIGIN) return;
    const d = ev.data;
    if (!d || typeof d !== "object" || d.v !== 1 || typeof d.type !== "string") return;
    if (d.type === "ready") { ready = true; pushTheme(); }
    vscode.postMessage({ from: "page", msg: d });
    return;
  }
  // Host to page: only the host's envelope, and only to vori's origin.
  const d = ev.data;
  if (d && typeof d === "object" && d.to === "page" && d.msg && f.contentWindow) {
    f.contentWindow.postMessage(d.msg, ORIGIN);
  }
});
setTimeout(() => { if (!ready) vscode.postMessage({ from: "ui", cmd: "blocked" }); }, ${IFRAME_READY_MS});
</script></body></html>`;
}
