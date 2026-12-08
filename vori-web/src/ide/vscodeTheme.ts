/**
 * The chat page wears VS Code's theme. The extension's webview holds the
 * `--vscode-*` variables; this page is another origin, so the host sends the
 * values (`vars`, PROTOCOL.md) and they are set on the root here. The tokens
 * themselves map onto them in `themes/vscode.css`.
 */

const NAME = /^--vscode-[A-Za-z0-9-]{1,80}$/;
/** A value is a colour, a font list or a shadow: never a block, a url or a
 *  comment. Anything else is dropped rather than repaired. */
const SAFE_VALUE = /^[^;{}<>\\]{1,300}$/;
const BANNED_VALUE = /url\(|expression\(|@import|\/\*/i;
const MAX_VARS = 100;

export type VscodeKind = 'light' | 'dark' | 'high-contrast' | 'high-contrast-light';
const KINDS: readonly string[] = ['light', 'dark', 'high-contrast', 'high-contrast-light'];

export function parseKind(x: unknown): VscodeKind {
  return typeof x === 'string' && KINDS.includes(x) ? (x as VscodeKind) : 'dark';
}

/** The variables worth setting, from whatever the host sent. */
export function sanitizeVars(raw: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
  for (const [k, v] of Object.entries(raw as Record<string, unknown>).slice(0, MAX_VARS)) {
    if (!NAME.test(k) || typeof v !== 'string') continue;
    const value = v.trim();
    if (SAFE_VALUE.test(value) && !BANNED_VALUE.test(value)) out[k] = value;
  }
  return out;
}

/** Wear the host's theme: set its variables and switch the token mapping on. */
export function applyVscodeTheme(root: HTMLElement, vars: Record<string, string>, kind: VscodeKind): void {
  for (const [k, v] of Object.entries(vars)) root.style.setProperty(k, v);
  root.dataset.theme = 'vscode';
  root.dataset.vscodeKind = kind;
}
