/**
 * `<scheme>://file/<abs>:<line>` — the URL a desktop editor registers to open
 * a file at a line (VS Code design §6.5, T24). The app and a browser tab render
 * an edit line's `path`/`line` as one of these; the choice of editor is a
 * device preference, and "none" (the default) renders no link at all. The
 * schemes are a fixed list: nothing the engine sends can name another one.
 */

export type EditorChoice = 'none' | 'vscode' | 'insiders' | 'cursor';

export const EDITORS: ReadonlyArray<{ id: EditorChoice; label: string; scheme: string | null }> = [
  { id: 'vscode', label: 'VS Code', scheme: 'vscode' },
  { id: 'insiders', label: 'VS Code Insiders', scheme: 'vscode-insiders' },
  { id: 'cursor', label: 'Cursor', scheme: 'cursor' },
  { id: 'none', label: 'None', scheme: null },
];

/** The link for an absolute path, or null when there is nothing honest to
 *  link: no editor chosen, a relative path (never guessed against a folder),
 *  or no path. A line below 1 is dropped, the file still opens. */
export function editorUri(editor: EditorChoice, path: string | undefined, line?: number): string | null {
  const scheme = EDITORS.find((e) => e.id === editor)?.scheme;
  if (!scheme || !path) return null;
  const slashed = path.replace(/\\/g, '/');
  const abs = /^[A-Za-z]:\//.test(slashed) ? `/${slashed}` : slashed;
  if (!abs.startsWith('/')) return null;
  const encoded = abs.split('/').map((s) => encodeURIComponent(s).replace(/%3A/g, ':')).join('/');
  const at = Number.isInteger(line) && (line as number) >= 1 ? `:${line}` : '';
  return `${scheme}://file${encoded}${at}`;
}
