/** What a shell row means, in one place. An older backend sends no `state`,
 *  `busy`, `exit_code` or `attention`; everything here falls back to `status`
 *  and `cmd` so the surface keeps working against it. */
import type { ShellRow, ShellState } from 'vori-types';
import type { GlyphState } from '../../components/StateGlyph';

const LOGIN_SHELLS = new Set(['zsh', 'bash', 'fish', 'sh', 'dash', 'ksh', 'tcsh', 'csh', 'nu', 'login', '']);
/** the foreground command, or '' when only the login shell is there */
export function runningIn(row: ShellRow): string {
  const cmd = (row.cmd || '').replace(/^-/, '');
  return LOGIN_SHELLS.has(cmd) ? '' : cmd;
}
export function shellState(row: ShellRow): ShellState {
  return row.state ?? (row.status === 'dead' ? 'stopped' : 'running');
}
export const isRunning = (row: ShellRow) => shellState(row) === 'running';
export const isStopped = (row: ShellRow) => shellState(row) === 'stopped';
export const isLost = (row: ShellRow) => shellState(row) === 'lost';
export const isBusy = (row: ShellRow) => isRunning(row) && (row.busy ?? runningIn(row) !== '');
export const needsAttention = (row: ShellRow) => isRunning(row) && row.attention === true;
/** the live folder when the host sends it, else the recorded one */
export const shellPath = (row: ShellRow) => row.path || row.cwd;

/** D10: shape first. Attention overrides busy and idle; a stopped shell is a
 *  cross when it exited non-zero, otherwise a muted square. */
export function shellGlyph(row: ShellRow): GlyphState {
  if (!isRunning(row)) return row.exit_code ? 'failed' : 'stopped';
  if (needsAttention(row)) return 'blocked';
  return isBusy(row) ? 'running' : 'idle';
}

/** the last segment of a folder, `~` kept as is */
export function folderName(path: string): string {
  const trimmed = path.replace(/\/+$/, '');
  return trimmed.slice(trimmed.lastIndexOf('/') + 1) || trimmed || '/';
}
/** The row's second line, in order of preference: a stopped shell's exit, the
 *  command that is running, the folder. Empty when it would repeat the name. */
export function shellSubtitle(row: ShellRow): string {
  let line: string;
  if (isStopped(row)) line = row.exit_code == null ? 'stopped' : `stopped · exit ${row.exit_code}`;
  else if (isBusy(row)) line = (row.cmd || '').replace(/^-/, '');
  else line = folderName(shellPath(row));
  return line.toLowerCase() === row.name.trim().toLowerCase() ? '' : line;
}
