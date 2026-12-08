import { inDesktopShell } from './desktop';
import { parseKind, sanitizeVars, type VscodeKind } from '../ide/vscodeTheme';

/**
 * Which window is this page in, and what can that window do with a file.
 *
 * Three hosts: a plain browser tab, the Tauri shell, and the VS Code
 * extension's webview iframe. The page never asks "am I in VS Code" and
 * then reaches for `postMessage` itself — it asks the host, and the host
 * either can open a path at a line or says it cannot. A control only a host
 * can honour is absent where it can't, never dead.
 *
 * The VS Code contract (message names, fields, who validates what) is
 * `vori-vscode/PROTOCOL.md`; this file is the page side of it. Every message
 * carries `v: 1`. Host messages are accepted only from `window.parent`.
 */

export type HostKind = 'browser' | 'tauri' | 'vscode';

export type ConfirmedPath = { path: string; abs: string };

/** A selection the editor reports: a real path inside the workspace, 1-based
 *  inclusive lines. `ask` means "Ask vori about this" — focus the composer. */
export interface SelectionRef { path: string; from: number; to: number }
export interface SelectionMsg { ref: SelectionRef | null; ask: boolean }

export type TabState = 'idle' | 'busy' | 'needs-you' | 'parked' | 'error';
export interface StatusTab { id: string; title: string; state: TabState }
export interface StatusMsg {
  state: 'idle' | 'busy' | 'needs-you';
  tabs: StatusTab[];
  front: string | null;
}

export interface NotifyMsg {
  key: string;
  level: 'info' | 'warning';
  text: string;
  actions: Array<{ id: string; label: string }>;
  when: 'always' | 'hidden';
}

export interface HostHello { host: 'vscode'; scheme: string; folder: string; theme: string }

type HostEvent =
  | { type: 'hello'; hello: HostHello }
  | { type: 'selection'; selection: SelectionMsg }
  | { type: 'focus'; focused: boolean; ts: number }
  | { type: 'theme'; theme: string }
  | { type: 'vars'; kind: VscodeKind; vars: Record<string, string> }
  | { type: 'showTab'; tab: string }
  | { type: 'notifyAction'; key: string; action: string };

export interface Host {
  kind: HostKind;
  /** Can this host open `path` in an editor at all? False in a browser tab
   *  and the shell until the app-side links land (design T24). */
  canOpen: boolean;
  /** Open an absolute-or-workspace path at a 1-based line (null: no line). */
  openPath(path: string, line: number | null): void;
  /** Which of these are real files the host can open? Resolves to the
   *  confirmed subset, with the absolute path to open. Never guesses: a host
   *  that cannot confirm answers empty. */
  confirmPaths(paths: string[]): Promise<ConfirmedPath[]>;
  /** Page → host, fire and forget. A no-op where there is no host. */
  ready(acts: string[]): void;
  status(msg: StatusMsg): void;
  reveal(): void;
  focusEditor(): void;
  notify(msg: NotifyMsg): void;
  openVori(path: string): void;
  /** Open a link from a reply (http, https, mailto). In VS Code that is the
   *  host's own `openExternal`; the frame never navigates to it. */
  openExternal(url: string): void;
  /** Subscribe to host messages; returns the unsubscribe. */
  subscribe(cb: (e: HostEvent) => void): () => void;
}

export type { HostEvent };

const NOOP = (): void => {};

const browserLike = (kind: 'browser' | 'tauri'): Host => ({
  kind,
  canOpen: false,
  openPath: NOOP,
  confirmPaths: async () => [],
  ready: NOOP, status: NOOP, reveal: NOOP, focusEditor: NOOP, notify: NOOP,
  openVori: (path) => {
    // The same origin, only: a path that starts with one `/`.
    if (/^\/(?!\/)/.test(path)) window.open(path, '_blank', 'noopener');
  },
  openExternal: (url) => {
    if (/^(?:https?:\/\/|mailto:)/i.test(url)) window.open(url, '_blank', 'noopener,noreferrer');
  },
  subscribe: () => NOOP,
});

const CONFIRM_MAX = 100;
const CONFIRM_TIMEOUT_MS = 5_000;

/** The VS Code host over `window.parent`. `parent` is injectable so a test
 *  can stand in for the webview without a real frame. */
export function vscodeHost(parent: Pick<Window, 'postMessage'> = window.parent): Host {
  const post = (msg: Record<string, unknown>) => parent.postMessage({ v: 1, ...msg }, '*');
  const listeners = new Set<(e: HostEvent) => void>();
  const waiting = new Map<number, (p: ConfirmedPath[]) => void>();
  let nextId = 1;
  let listening = false;

  const onMessage = (ev: MessageEvent) => {
    // Only the frame's parent, only v:1, nothing coerced.
    if (ev.source !== window.parent && ev.source !== parent) return;
    const m = ev.data as Record<string, unknown> | null;
    if (!m || typeof m !== 'object' || m.v !== 1 || typeof m.type !== 'string') return;
    switch (m.type) {
      case 'hello':
        if (typeof m.scheme === 'string' && typeof m.folder === 'string') {
          emit({ type: 'hello', hello: {
            host: 'vscode', scheme: m.scheme, folder: m.folder,
            theme: typeof m.theme === 'string' ? m.theme : 'dark' } });
        }
        break;
      case 'selection': {
        const r = m.ref as SelectionRef | null;
        const ok = r === null || (!!r && typeof r.path === 'string'
          && Number.isInteger(r.from) && Number.isInteger(r.to));
        if (ok && typeof m.ask === 'boolean') {
          emit({ type: 'selection', selection: { ref: r, ask: m.ask } });
        }
        break;
      }
      case 'focus':
        if (typeof m.focused === 'boolean' && typeof m.ts === 'number' && Number.isFinite(m.ts)) {
          emit({ type: 'focus', focused: m.focused, ts: m.ts });
        }
        break;
      case 'theme':
        if (typeof m.theme === 'string') emit({ type: 'theme', theme: m.theme });
        break;
      case 'vars': {
        const vars = sanitizeVars(m.vars);
        if (Object.keys(vars).length > 0) emit({ type: 'vars', kind: parseKind(m.kind), vars });
        break;
      }
      case 'showTab':
        if (typeof m.tab === 'string') emit({ type: 'showTab', tab: m.tab });
        break;
      case 'notifyAction':
        if (typeof m.key === 'string' && typeof m.action === 'string') {
          emit({ type: 'notifyAction', key: m.key, action: m.action });
        }
        break;
      case 'confirmed': {
        const done = typeof m.id === 'number' ? waiting.get(m.id) : undefined;
        if (!done || !Array.isArray(m.paths)) break;
        waiting.delete(m.id as number);
        done((m.paths as ConfirmedPath[]).filter(
          (p) => p && typeof p.path === 'string' && typeof p.abs === 'string'));
        break;
      }
      default: // an unknown type is dropped, as the host drops ours
    }
  };
  const emit = (e: HostEvent) => { for (const cb of [...listeners]) cb(e); };
  const listen = () => {
    if (listening) return;
    listening = true;
    window.addEventListener('message', onMessage);
  };

  return {
    kind: 'vscode',
    canOpen: true,
    openPath: (path, line) => post({ type: 'open', path, line }),
    confirmPaths: (paths) => {
      const list = [...new Set(paths)].slice(0, CONFIRM_MAX);
      if (list.length === 0) return Promise.resolve([]);
      listen();
      const id = nextId++;
      return new Promise<ConfirmedPath[]>((resolve) => {
        // A host that never answers leaves the code plain, not pending.
        const t = setTimeout(() => { waiting.delete(id); resolve([]); }, CONFIRM_TIMEOUT_MS);
        waiting.set(id, (p) => { clearTimeout(t); resolve(p); });
        post({ type: 'confirmPaths', id, paths: list });
      });
    },
    ready: (acts) => post({ type: 'ready', acts }),
    status: (msg) => post({ type: 'status', ...msg }),
    reveal: () => post({ type: 'reveal' }),
    focusEditor: () => post({ type: 'focusEditor' }),
    notify: (msg) => post({ type: 'notify', ...msg }),
    openVori: (path) => { if (/^\/(?!\/)/.test(path)) post({ type: 'openVori', path }); },
    openExternal: (url) => { if (/^(?:https?:\/\/|mailto:)/i.test(url)) post({ type: 'openExternal', url }); },
    subscribe: (cb) => {
      listen();
      listeners.add(cb);
      return () => { listeners.delete(cb); };
    },
  };
}

/** The frame URL asks for the VS Code host with `?host=vscode`; being framed
 *  is the other half, so a pasted URL in a plain tab stays a browser. */
export function detectHostKind(): HostKind {
  if (typeof window === 'undefined') return 'browser';
  const asked = new URLSearchParams(window.location.search).get('host') === 'vscode';
  if (asked && window.parent !== window) return 'vscode';
  return inDesktopShell() ? 'tauri' : 'browser';
}

let current: Host | null = null;
let kind: HostKind | null = null;

/** Fixed for the life of the page: the frame URL does not change under it,
 *  and an in-app navigation drops the query. */
export function hostKind(): HostKind {
  return (kind ??= detectHostKind());
}

export function getHost(): Host {
  if (!current) {
    const k = hostKind();
    current = k === 'vscode' ? vscodeHost() : browserLike(k);
  }
  return current;
}

/** Test seam: install a host (or reset with null). */
export function setHostForTest(host: Host | null, k?: HostKind): void {
  current = host;
  kind = host ? (k ?? host.kind) : null;
}
