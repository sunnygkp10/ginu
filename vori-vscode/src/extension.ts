// The vori extension: glue between VS Code and the vori running on this
// machine.
//
// It finds vori or starts it (launcher.ts), frames the engine's `/ide` route
// in a sidebar webview (html.ts), and answers the page's small fixed message
// set (protocol.ts): open a file at a line, confirm paths, notify, reveal.
// It decides nothing about conversations; the engine does.

import * as vscode from "vscode";
import * as path from "path";
import * as fs from "fs";
import * as crypto from "crypto";
import { execFile, spawn } from "child_process";

import {
  CONNECTED_POLL_MS, DEFAULT_PORT, DOWNLOAD_URL, LAUNCHER_VIEW_ID, REQUIRED_ACT, STOPPED_AFTER_MS, VIEW_ID,
} from "./constants";
import { probeHealth, readHelloActs } from "./probe";
import { readLaunchKey } from "./launchKey";
import { LaunchLock, voriHome } from "./lock";
import { OPEN_LINK, parseAppJson, startVori, type AppJson, type LauncherDeps, type StartedBy } from "./launcher";
import { renderHtml, UI_COMMANDS, type PanelView, type UiCommand } from "./html";
import {
  parsePageMessage, type HostMessage, type PageMessage, type PanelState, type SelectionRef, type ThemeKind,
} from "./protocol";
import { confineFile } from "./confine";
import { supportsSecondarySidebar } from "./layout";
import { detachWindow } from "./detach";
import { parseVoriUri, resolveTab } from "./uri";

const FRONT_TAB_KEY = "vori.frontTab";
const PENDING_TAB_MS = 30_000;

/** Machine-scoped settings, read from user settings only. package.json
 *  already marks them `machine`, so a folder's settings can't set them;
 *  reading only the global value is the second guard, because
 *  `launchCommand` is a command line. */
function userSetting<T>(key: string, fallback: T): T {
  const v = vscode.workspace.getConfiguration("vori").inspect<T>(key)?.globalValue;
  return v === undefined ? fallback : v;
}

function themeKind(k: vscode.ColorThemeKind): ThemeKind {
  switch (k) {
    case vscode.ColorThemeKind.Light: return "light";
    case vscode.ColorThemeKind.HighContrast: return "high-contrast";
    case vscode.ColorThemeKind.HighContrastLight: return "high-contrast-light";
    default: return "dark";
  }
}

function launchAppHeadless(appPath: string): Promise<boolean> {
  return new Promise((resolve) => {
    if (process.platform === "darwin") {
      // `-g` keeps it in the background (design §2.2).
      execFile("open", ["-g", "-a", appPath, "--args", "--headless"], (err) => resolve(!err));
      return;
    }
    try {
      const child = spawn(appPath, ["--headless"], { detached: true, stdio: "ignore", windowsHide: true });
      child.once("error", () => resolve(false));
      child.once("spawn", () => { child.unref(); resolve(true); });
    } catch {
      resolve(false);
    }
  });
}

/** The left activity-bar entry. Where VS Code can place the chat on the right
 *  this is a button that goes there (and goes there by itself when the entry
 *  is opened); on an older VS Code it is the chat. */
class Launcher implements vscode.WebviewViewProvider {
  constructor(private chat: Controller) {}

  resolveWebviewView(view: vscode.WebviewView): void {
    if (!supportsSecondarySidebar(vscode.version)) return this.chat.resolveWebviewView(view);
    view.webview.options = { enableScripts: true, localResourceRoots: [] };
    const nonce = crypto.randomBytes(16).toString("base64");
    view.webview.html = renderHtml({ kind: "launcher" }, nonce, "http://127.0.0.1");
    const open = () => void this.chat.reveal().then(
      // The launcher was only the way here; give the left side back.
      () => vscode.commands.executeCommand("workbench.action.closeSidebar"));
    view.webview.onDidReceiveMessage((m) => { if (m?.from === "ui" && m.cmd === "openChat") open(); });
    view.onDidChangeVisibility(() => { if (view.visible) open(); });
    if (view.visible) open();
  }
}

class Controller implements vscode.WebviewViewProvider, vscode.UriHandler {
  private view: PanelView = { kind: "checking" };
  private webview: vscode.WebviewView | null = null;
  private pageReady = false;
  private knownTabs: string[] | null = null;
  private panelState: PanelState = "idle";
  private pendingTab: { tab: string; at: number } | null = null;
  /** When Ask vori about this was pressed before the page was up; honoured
   *  only if the page comes up within PENDING_TAB_MS. */
  private pendingAskAt: number | null = null;
  private starting = false;
  private autoStartTried = false;
  private disposed = false;
  private pollTimer: NodeJS.Timeout | null = null;
  private selTimer: NodeJS.Timeout | null = null;
  private lastHealthyAt = 0;
  private refreshSeq = 0;
  private shownNotices = new Set<string>();
  private readonly status: vscode.StatusBarItem;
  private readonly owner = `${vscode.env.sessionId}:${crypto.randomBytes(4).toString("hex")}`;

  constructor(private ctx: vscode.ExtensionContext, private log: vscode.LogOutputChannel) {
    this.status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
    this.status.command = "vori.openChat";
    this.status.name = "Ginu";
    ctx.subscriptions.push(this.status);
  }

  // -- where vori is ---------------------------------------------------------

  private get port(): number {
    const p = userSetting<number>("port", DEFAULT_PORT);
    return Number.isInteger(p) && p > 0 && p < 65536 ? p : DEFAULT_PORT;
  }
  private get origin(): string { return `http://127.0.0.1:${this.port}`; }

  /** v1 binds the panel to the first workspace folder. */
  private get folder(): string | null {
    const f = vscode.workspace.workspaceFolders?.find((w) => w.uri.scheme === "file");
    return f ? f.uri.fsPath : null;
  }
  private get roots(): string[] {
    return (vscode.workspace.workspaceFolders ?? [])
      .filter((w) => w.uri.scheme === "file").map((w) => w.uri.fsPath);
  }

  private ideUrl(): string {
    const front = this.ctx.workspaceState.get<string>(FRONT_TAB_KEY);
    // `win` is this window's id for the engine's heartbeat: the chats of a
    // folder with no live window are closed there.
    const q = new URLSearchParams({ host: "vscode", scheme: vscode.env.uriScheme, folder: this.folder ?? "",
                                    win: vscode.env.sessionId });
    return `${this.origin}/ide/${encodeURIComponent(front || "new")}?${q.toString()}`;
  }

  private readAppJson(): AppJson | null {
    try { return parseAppJson(fs.readFileSync(path.join(voriHome(), "run", "app.json"), "utf8")); }
    catch { return null; }
  }

  // -- state -----------------------------------------------------------------

  private setView(v: PanelView): void {
    const prev = this.view.kind;
    this.view = v;
    if (v.kind !== "connected") {
      this.pageReady = false;
      this.knownTabs = null;
      this.panelState = "idle";
    }
    if (prev !== v.kind) this.log.info(`panel: ${prev} → ${v.kind}`);
    this.render();
    this.updateStatus();
    this.schedulePoll();
  }

  private render(): void {
    if (!this.webview) return;
    const nonce = crypto.randomBytes(16).toString("base64");
    this.webview.webview.html = renderHtml(this.view, nonce, this.origin);
  }

  private updateStatus(): void {
    const v = this.view.kind;
    let text = "$(circle-outline) Ginu";
    let tip = "Ginu isn't connected";
    if (v === "connected") {
      if (this.panelState === "busy") { text = "$(loading~spin) Ginu"; tip = "Ginu is working"; }
      else if (this.panelState === "needs-you") { text = "$(bell-dot) Ginu"; tip = "Ginu needs you"; }
      else { text = "$(circle-filled) Ginu"; tip = "Ginu is connected"; }
    } else if (v === "starting" || v === "checking") {
      text = "$(loading~spin) Ginu"; tip = "Starting Ginu…";
    }
    this.status.text = text;
    this.status.tooltip = tip;
    this.status.show();
  }

  /** Re-reads /health on a clock: connected, to notice vori stopping; not
   *  running, to attach the moment vori appears from anywhere else (the app
   *  opened, another window started it). */
  private schedulePoll(): void {
    if (this.pollTimer) { clearTimeout(this.pollTimer); this.pollTimer = null; }
    if (this.disposed || this.starting) return;
    const watch = ["connected", "notRunning", "setup", "stopped", "didntStart", "notInstalled", "blocked"];
    if (!watch.includes(this.view.kind)) return;
    this.pollTimer = setTimeout(() => void this.poll(), CONNECTED_POLL_MS);
  }

  private async poll(): Promise<void> {
    this.pollTimer = null;
    const p = await probeHealth(this.port);
    if (this.disposed || this.starting) return;
    if (this.view.kind === "connected") {
      if (p.kind === "vori") this.lastHealthyAt = Date.now();
      else if (p.kind === "other") return this.setView({ kind: "portBusy", port: this.port });
      else if (Date.now() - this.lastHealthyAt >= STOPPED_AFTER_MS) return this.setView({ kind: "stopped" });
      return this.schedulePoll();
    }
    if (p.kind === "vori" && this.view.kind !== "blocked") return this.refresh();
    this.schedulePoll();
  }

  /** Decide the panel from scratch: where are we, is vori there, can it
   *  serve us. */
  async refresh(): Promise<void> {
    const seq = ++this.refreshSeq;
    if (vscode.env.remoteName) return this.setView({ kind: "remote" });
    if (!this.folder) return this.setView({ kind: "noFolder" });
    if (this.view.kind !== "connected") this.setView({ kind: "checking" });
    const p = await probeHealth(this.port);
    if (seq !== this.refreshSeq || this.disposed) return;
    if (p.kind === "other") return this.setView({ kind: "portBusy", port: this.port });
    if (p.kind === "none") {
      const cmd = userSetting<string>("launchCommand", "");
      if (userSetting<boolean>("autoStart", false) && !this.autoStartTried && this.webview) {
        this.autoStartTried = true;
        return this.start();
      }
      return this.setView(!cmd && !this.readAppJson() ? { kind: "setup" } : { kind: "notRunning" });
    }
    if (this.view.kind === "connected") return; // already showing it
    const acts = await readHelloActs(this.port, undefined, readLaunchKey());
    if (seq !== this.refreshSeq || this.disposed) return;
    if (acts && !acts.includes(REQUIRED_ACT)) {
      return this.setView({ kind: "tooOld", version: p.health.version });
    }
    if (acts === null) this.log.warn("couldn't read hello.acts; trying the page anyway");
    this.lastHealthyAt = Date.now();
    const key = readLaunchKey();
    // In the fragment, which is never sent anywhere; the page takes it out.
    this.setView({ kind: "connected", src: this.ideUrl() + (key ? `#key=${key}` : "") });
  }

  async start(): Promise<void> {
    if (this.starting) return;
    this.starting = true;
    this.schedulePoll();
    const home = voriHome();
    const deps: LauncherDeps = {
      now: () => Date.now(),
      sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
      probe: () => probeHealth(this.port),
      readAppJson: () => this.readAppJson(),
      pathExists: (p) => fs.existsSync(p),
      launchApp: launchAppHeadless,
      openDeepLink: async (u) => {
        try { return await vscode.env.openExternal(vscode.Uri.parse(u)); } catch { return false; }
      },
      runCommand: (cmd) => {
        const t = vscode.window.createTerminal({ name: "Ginu" });
        t.show(true);
        t.sendText(cmd);
      },
      lock: new LaunchLock(home, this.owner, () => Date.now()),
    };
    try {
      const out = await startVori(deps, {
        launchCommand: userSetting<string>("launchCommand", ""),
        onStarting: (by: StartedBy) => this.setView({ kind: "starting", by }),
        cancelled: () => this.disposed,
      });
      this.log.info(`start: ${out.kind}`);
      this.starting = false;
      switch (out.kind) {
        case "ready": return this.refresh();
        case "portBusy": return this.setView({ kind: "portBusy", port: this.port });
        case "notInstalled": return this.setView({ kind: "notInstalled" });
        case "timedOut": return this.setView({ kind: "didntStart", by: out.by });
        case "cancelled": return;
      }
    } finally {
      this.starting = false;
    }
  }

  // -- the webview -------------------------------------------------------------

  resolveWebviewView(view: vscode.WebviewView): void {
    this.webview = view;
    view.webview.options = { enableScripts: true, localResourceRoots: [] };
    view.webview.onDidReceiveMessage((m) => void this.onWebviewMessage(m));
    view.onDidDispose(() => {
      if (this.webview === view) { this.webview = null; this.pageReady = false; this.knownTabs = null; }
    });
    this.render();
    if (this.view.kind === "checking" || this.view.kind === "notRunning" || this.view.kind === "setup") {
      void this.refresh();
    }
  }

  private post(msg: HostMessage): void {
    if (!this.webview || !this.pageReady) return;
    void this.webview.webview.postMessage({ to: "page", msg });
  }

  private async onWebviewMessage(m: unknown): Promise<void> {
    if (typeof m !== "object" || m === null) return;
    const o = m as { from?: unknown; cmd?: unknown; msg?: unknown };
    if (o.from === "ui") {
      if (typeof o.cmd === "string" && (UI_COMMANDS as readonly string[]).includes(o.cmd)) {
        return this.onUiCommand(o.cmd as UiCommand);
      }
      return;
    }
    if (o.from !== "page" || this.view.kind !== "connected") return;
    const msg = parsePageMessage(o.msg);
    if (!msg) {
      this.log.warn(`dropped a page message: ${JSON.stringify(o.msg)?.slice(0, 200)}`);
      return;
    }
    return this.onPageMessage(msg);
  }

  private async onUiCommand(cmd: UiCommand): Promise<void> {
    switch (cmd) {
      case "start": return this.start();
      case "retry": return this.refresh();
      case "openChat": return this.reveal();
      case "openVori": {
        const ok = await vscode.env.openExternal(vscode.Uri.parse(OPEN_LINK)).then((x) => x, () => false);
        if (!ok) this.setView({ kind: "notInstalled" });
        return;
      }
      case "download": void vscode.env.openExternal(vscode.Uri.parse(DOWNLOAD_URL)); return;
      case "showLog": return this.showLog();
      case "openInBrowser": void vscode.env.openExternal(vscode.Uri.parse(this.ideUrl())); return;
      case "blocked":
        if (this.view.kind === "connected" && !this.pageReady) this.setView({ kind: "blocked" });
        return;
    }
  }

  private async onPageMessage(msg: PageMessage): Promise<void> {
    switch (msg.type) {
      case "ready": {
        this.pageReady = true;
        this.post({ v: 1, type: "hello", host: "vscode", scheme: vscode.env.uriScheme,
                    folder: this.folder ?? "", theme: themeKind(vscode.window.activeColorTheme.kind) });
        this.post({ v: 1, type: "focus", focused: vscode.window.state.focused, ts: Date.now() });
        const ask = this.pendingAskAt !== null && Date.now() - this.pendingAskAt <= PENDING_TAB_MS;
        this.pendingAskAt = null;
        await this.sendSelection(ask);
        return;
      }
      case "status": {
        this.knownTabs = msg.tabs.map((t) => t.id);
        this.panelState = msg.state;
        if (msg.front) void this.ctx.workspaceState.update(FRONT_TAB_KEY, msg.front);
        this.updateStatus();
        const pend = this.pendingTab;
        if (pend) {
          this.pendingTab = null;
          if (Date.now() - pend.at <= PENDING_TAB_MS) this.showTab(pend.tab);
        }
        return;
      }
      case "open": {
        const real = await confineFile(msg.path, this.roots);
        if (!real) { this.log.warn(`refused open outside the workspace: ${msg.path}`); return; }
        const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(real));
        const line = Math.min(Math.max((msg.line ?? 1) - 1, 0), Math.max(doc.lineCount - 1, 0));
        const pos = new vscode.Position(line, 0);
        await vscode.window.showTextDocument(doc, { selection: new vscode.Range(pos, pos), preview: false });
        return;
      }
      case "confirmPaths": {
        const paths: { path: string; abs: string }[] = [];
        for (const p of msg.paths) {
          const real = await confineFile(p, this.roots);
          if (real) paths.push({ path: p, abs: real });
        }
        this.post({ v: 1, type: "confirmed", id: msg.id, paths });
        return;
      }
      case "reveal":
        this.webview?.show(true);
        return;
      case "focusEditor":
        void vscode.commands.executeCommand("workbench.action.focusActiveEditorGroup");
        return;
      case "notify":
        return this.notify(msg);
      case "openVori":
        void vscode.env.openExternal(vscode.Uri.parse(this.origin + msg.path));
        return;
      case "openExternal":
        void vscode.env.openExternal(vscode.Uri.parse(msg.url, true));
        return;
    }
  }

  /** A VS Code notification for the page (design §4.4, §6.6). One per key
   *  while it is on screen; a `hidden` one only while the panel isn't. */
  private async notify(msg: Extract<PageMessage, { type: "notify" }>): Promise<void> {
    if (msg.when === "hidden" && this.webview?.visible) return;
    if (this.shownNotices.has(msg.key)) return;
    this.shownNotices.add(msg.key);
    try {
      const labels = msg.actions.map((a) => a.label);
      const show = msg.level === "warning" ? vscode.window.showWarningMessage : vscode.window.showInformationMessage;
      const picked = await show(msg.text, ...labels);
      const action = msg.actions.find((a) => a.label === picked);
      if (action) this.post({ v: 1, type: "notifyAction", key: msg.key, action: action.id });
    } finally {
      this.shownNotices.delete(msg.key);
    }
  }

  // -- the editor --------------------------------------------------------------

  private async currentSelection(): Promise<SelectionRef | null> {
    const ed = vscode.window.activeTextEditor;
    if (!ed || ed.selection.isEmpty || ed.document.uri.scheme !== "file") return null;
    const real = await confineFile(ed.document.uri.fsPath, this.roots);
    if (!real) return null;
    const s = ed.selection;
    // A selection ending at column 0 of a later line doesn't include it.
    const endLine = s.end.character === 0 && s.end.line > s.start.line ? s.end.line - 1 : s.end.line;
    return { path: real, from: s.start.line + 1, to: endLine + 1 };
  }

  private async sendSelection(ask: boolean): Promise<void> {
    if (!this.pageReady) return;
    this.post({ v: 1, type: "selection", ref: await this.currentSelection(), ask });
  }

  onSelectionChanged(): void {
    if (!this.pageReady) return;
    if (this.selTimer) clearTimeout(this.selTimer);
    this.selTimer = setTimeout(() => void this.sendSelection(false), 200);
  }

  onFocusChanged(focused: boolean): void {
    this.post({ v: 1, type: "focus", focused, ts: Date.now() });
  }

  onThemeChanged(k: vscode.ColorThemeKind): void {
    this.post({ v: 1, type: "theme", theme: themeKind(k) });
  }

  async askAboutThis(): Promise<void> {
    if (!(await this.currentSelection())) {
      void vscode.window.showInformationMessage("Select some code in a file of this folder first.");
      return;
    }
    await this.reveal();
    if (this.pageReady) await this.sendSelection(true);
    else this.pendingAskAt = Date.now();
  }

  async reveal(): Promise<void> {
    await vscode.commands.executeCommand(`${VIEW_ID}.focus`);
  }

  // -- vscode://<publisher>.vori/open?tab=<id> ---------------------------------

  async handleUri(uri: vscode.Uri): Promise<void> {
    const intent = parseVoriUri(uri.path, uri.query);
    if (intent.kind === "refuse") {
      void vscode.window.showWarningMessage(`Ginu couldn't open that link (${intent.reason}).`);
      return;
    }
    await this.reveal();
    if (intent.tab) this.showTab(intent.tab, true);
  }

  private showTab(tab: string, allowPending = false): void {
    const r = resolveTab(tab, this.pageReady ? this.knownTabs : null);
    if (r === "show") this.post({ v: 1, type: "showTab", tab });
    else if (r === "pending" && allowPending) this.pendingTab = { tab, at: Date.now() };
    else void vscode.window.showWarningMessage("That Ginu chat isn't open in this folder.");
  }

  async showLog(): Promise<void> {
    const file = path.join(voriHome(), "logs", "session.log");
    if (!fs.existsSync(file)) {
      void vscode.window.showInformationMessage(`Ginu hasn't written a log yet (${file}).`);
      return;
    }
    const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(file));
    const ed = await vscode.window.showTextDocument(doc, { preview: true });
    const end = new vscode.Position(Math.max(doc.lineCount - 1, 0), 0);
    ed.revealRange(new vscode.Range(end, end));
  }

  openInBrowser(): void {
    void vscode.env.openExternal(vscode.Uri.parse(this.ideUrl()));
  }

  /** Deactivate: end this window's lease at once instead of making the
   *  engine wait out the heartbeat. */
  detach(): Promise<boolean> {
    return detachWindow(this.port, vscode.env.sessionId, undefined, readLaunchKey());
  }

  dispose(): void {
    this.disposed = true;
    if (this.pollTimer) clearTimeout(this.pollTimer);
    if (this.selTimer) clearTimeout(this.selTimer);
  }
}

let controller: Controller | null = null;

export function activate(ctx: vscode.ExtensionContext): void {
  const log = vscode.window.createOutputChannel("Ginu", { log: true });
  const c = new Controller(ctx, log);
  controller = c;
  ctx.subscriptions.push(
    log,
    { dispose: () => c.dispose() },
    vscode.window.registerWebviewViewProvider(VIEW_ID, c, {
      // The page keeps its socket while the panel is hidden, so a permission
      // ask can still reach a notification (design §4.4).
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.window.registerWebviewViewProvider(LAUNCHER_VIEW_ID, new Launcher(c), {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.window.registerUriHandler(c),
    vscode.commands.registerCommand("vori.start", () => c.start()),
    vscode.commands.registerCommand("vori.focus", () => c.reveal()),
    vscode.commands.registerCommand("vori.openChat", () => c.reveal()),
    vscode.commands.registerCommand("vori.askAboutThis", () => c.askAboutThis()),
    vscode.commands.registerCommand("vori.openInBrowser", () => c.openInBrowser()),
    vscode.commands.registerCommand("vori.showLog", () => c.showLog()),
    vscode.window.onDidChangeTextEditorSelection(() => c.onSelectionChanged()),
    vscode.window.onDidChangeActiveTextEditor(() => c.onSelectionChanged()),
    vscode.window.onDidChangeWindowState((s) => c.onFocusChanged(s.focused)),
    vscode.window.onDidChangeActiveColorTheme((t) => c.onThemeChanged(t.kind)),
    vscode.workspace.onDidChangeWorkspaceFolders(() => void c.refresh()),
    vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration("vori")) void c.refresh(); }),
  );
  void c.refresh();
}

/** The window is closing: tell the engine so its chats leave every list now.
 *  If this never runs (a killed editor) the engine's heartbeat timeout does it. */
export async function deactivate(): Promise<void> {
  const c = controller;
  controller = null;
  if (c) await c.detach();
}
