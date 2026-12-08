// The page ↔ host message set, version 1 (design §7).
//
// The page is vori-web's `/ide/:id` route, framed from the engine. It reaches
// this host only through the webview's outer script, which already dropped
// anything not from the iframe's own origin. This module is the second check:
// a fixed set of shapes, each field typed and bounded. Anything else is
// dropped, never guessed at. The host executes nothing a message names
// beyond these.

export const PROTOCOL_VERSION = 1;

export type TabState = "idle" | "busy" | "needs-you" | "parked" | "error";
export type PanelState = "idle" | "busy" | "needs-you";

export interface TabInfo { id: string; title: string; state: TabState }

/** Page → host. */
export type PageMessage =
  /** The page booted and holds a socket. Cancels the blocked-iframe deadline. */
  | { v: 1; type: "ready"; acts: string[] }
  /** The folder's tabs and which is in front, for the status bar and the
   *  URI handler; `front` is cached so the next window opens on it. */
  | { v: 1; type: "status"; state: PanelState; tabs: TabInfo[]; front: string | null }
  /** Open a file at a line (design §6.5). Confined to workspace folders. */
  | { v: 1; type: "open"; path: string; line: number | null }
  /** Which of these inline-code paths are real files in the workspace. */
  | { v: 1; type: "confirmPaths"; id: number; paths: string[] }
  | { v: 1; type: "reveal" }
  | { v: 1; type: "focusEditor" }
  /** A VS Code notification. `when: "hidden"` only shows while the panel is
   *  not visible (permission asks, design §4.4); lane news is `always`. */
  | { v: 1; type: "notify"; key: string; level: "info" | "warning"; text: string;
      actions: { id: string; label: string }[]; when: "always" | "hidden" }
  /** Open a vori page (the board, a task) in the browser. Same origin only. */
  | { v: 1; type: "openVori"; path: string }
  /** A link in a reply. http, https or mailto only; opened by VS Code. */
  | { v: 1; type: "openExternal"; url: string };

/** Host → page. */
export type HostMessage =
  | { v: 1; type: "hello"; host: "vscode"; scheme: string; folder: string; theme: ThemeKind }
  | { v: 1; type: "selection"; ref: SelectionRef | null; ask: boolean }
  | { v: 1; type: "focus"; focused: boolean; ts: number }
  | { v: 1; type: "theme"; theme: ThemeKind }
  | { v: 1; type: "showTab"; tab: string }
  | { v: 1; type: "confirmed"; id: number; paths: { path: string; abs: string }[] }
  | { v: 1; type: "notifyAction"; key: string; action: string };

export type ThemeKind = "light" | "dark" | "high-contrast" | "high-contrast-light";
export interface SelectionRef { path: string; from: number; to: number }

// Bounds. A page that sends more than this is broken or hostile; either way
// the message goes.
const MAX_STR = 4096;
const MAX_TEXT = 2000;
const MAX_LIST = 200;
const MAX_ACTIONS = 3;
const TAB_STATES: readonly string[] = ["idle", "busy", "needs-you", "parked", "error"];
const PANEL_STATES: readonly string[] = ["idle", "busy", "needs-you"];
/** Tab ids are minted by the engine; a URI or a message naming anything
 *  else is refused before it is compared with anything. */
export const TAB_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;

function isObj(x: unknown): x is Record<string, unknown> {
  return typeof x === "object" && x !== null && !Array.isArray(x);
}
function str(x: unknown, max = MAX_STR): x is string {
  return typeof x === "string" && x.length > 0 && x.length <= max;
}
function strList(x: unknown, max = MAX_LIST): x is string[] {
  return Array.isArray(x) && x.length <= max && x.every((s) => str(s));
}
function lineNo(x: unknown): x is number {
  return Number.isInteger(x) && (x as number) >= 1 && (x as number) <= 10_000_000;
}

/** The message, typed, or null. Never throws. */
export function parsePageMessage(raw: unknown): PageMessage | null {
  if (!isObj(raw) || raw.v !== PROTOCOL_VERSION || typeof raw.type !== "string") return null;
  switch (raw.type) {
    case "ready":
      return strList(raw.acts, 1000) ? { v: 1, type: "ready", acts: raw.acts } : null;
    case "status": {
      if (!str(raw.state) || !PANEL_STATES.includes(raw.state)) return null;
      if (!Array.isArray(raw.tabs) || raw.tabs.length > MAX_LIST) return null;
      const tabs: TabInfo[] = [];
      for (const t of raw.tabs) {
        if (!isObj(t) || !str(t.id) || !TAB_ID_RE.test(t.id)) return null;
        if (typeof t.title !== "string" || t.title.length > 200) return null;
        if (!str(t.state) || !TAB_STATES.includes(t.state)) return null;
        tabs.push({ id: t.id, title: t.title, state: t.state as TabState });
      }
      const front = raw.front === null ? null
        : (str(raw.front) && TAB_ID_RE.test(raw.front) ? raw.front : undefined);
      if (front === undefined) return null;
      return { v: 1, type: "status", state: raw.state as PanelState, tabs, front };
    }
    case "open": {
      if (!str(raw.path)) return null;
      const line = raw.line === undefined || raw.line === null ? null : raw.line;
      if (line !== null && !lineNo(line)) return null;
      return { v: 1, type: "open", path: raw.path, line };
    }
    case "confirmPaths":
      return Number.isInteger(raw.id) && strList(raw.paths, 100)
        ? { v: 1, type: "confirmPaths", id: raw.id as number, paths: raw.paths } : null;
    case "reveal":
      return { v: 1, type: "reveal" };
    case "focusEditor":
      return { v: 1, type: "focusEditor" };
    case "notify": {
      if (!str(raw.key, 200) || !str(raw.text, MAX_TEXT)) return null;
      if (raw.level !== "info" && raw.level !== "warning") return null;
      if (raw.when !== "always" && raw.when !== "hidden") return null;
      const actions = raw.actions === undefined ? [] : raw.actions;
      if (!Array.isArray(actions) || actions.length > MAX_ACTIONS) return null;
      const out: { id: string; label: string }[] = [];
      for (const a of actions) {
        if (!isObj(a) || !str(a.id, 64) || !str(a.label, 64)) return null;
        out.push({ id: a.id, label: a.label });
      }
      return { v: 1, type: "notify", key: raw.key, level: raw.level, text: raw.text,
               actions: out, when: raw.when };
    }
    case "openVori":
      // A path on vori's own origin: one leading slash, never two (`//host`
      // would be a different origin), no scheme, no backslash.
      return str(raw.path, 1000) && /^\/(?![/\\])[^\\\s]*$/.test(raw.path)
        ? { v: 1, type: "openVori", path: raw.path } : null;
    case "openExternal":
      return str(raw.url, 2000) && externalUrl(raw.url) ? { v: 1, type: "openExternal", url: raw.url } : null;
    default:
      return null;
  }
}

/** A link a reply may open: absolute, and one of three schemes. Anything
 *  else (javascript:, file:, vscode:, data:, a relative path) is refused. */
export function externalUrl(url: string): boolean {
  if (/[\u0000-\u001f\s]/.test(url)) return false;
  try {
    const u = new URL(url);
    if (u.protocol === "mailto:") return u.pathname.length > 0;
    return (u.protocol === "http:" || u.protocol === "https:") && u.hostname.length > 0;
  } catch {
    return false;
  }
}
