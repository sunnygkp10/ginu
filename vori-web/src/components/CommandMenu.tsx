/**
 * The `/` menu for the conversation's input row — the browser half of the
 * session command registry (vori/commands.py).
 * Why it exists: session commands were terminal-only, and the user is voice-first
 * with a browser open and rarely a terminal in front of them. So every one of
 * them was unreachable. Discoverability is the feature, not the polish: the
 * menu lists every command with its description the moment `/` is typed, in
 * the order `/help` prints them, because a command the user has to remember the
 * name of is a command they do not have.
 *
 * The list is a server query, never a hardcoded copy — a command registered
 * on the session side appears here without a frontend change, which is the
 * whole point of the registry being one place.
 *
 * Nothing here is gated by tier. The tier gates the ASSISTANT (it decides
 * whether `taskctl command` has to park at the permission gate first); the
 * person at this keyboard is the person the gate protects, so all it does
 * on this surface is mark the heavier commands so `/swap` is not one
 * absent-minded Enter away from looking identical to `/help`.
 */

import { useEffect, useRef } from 'react';
import { EmptyLine } from './EmptyState';
import { connection } from '../connection/connection';
import { useServerQuery } from '../connection/query';
import { InfoIcon } from '../infopanel/InfoIcon';
import { Sheet } from './Sheet';
import { StatusDot } from './StatusDot';
import { ROW_RULE } from './Divider';
import { CloseButton } from './CloseButton';

export interface CommandEntry {
  name: string;
  what: string;
  args: string;
  group: string;
  aliases: string[];
  tier: 'harmless' | 'consequential';
  /** seconds the session says this command may take (older sessions omit it) */
  timeout_s?: number;
}

/** The typed line, split the way the session splits it: name, then
 *  everything after the first space as one unparsed argument string. */
export function parseLine(text: string): { name: string; arg: string; typing: boolean } | null {
  if (!text.startsWith('/')) return null;
  const space = text.indexOf(' ');
  if (space < 0) return { name: text.slice(1).toLowerCase(), arg: '', typing: true };
  return {
    name: text.slice(1, space).toLowerCase(),
    arg: text.slice(space + 1).trim(),
    // past the first space the name is settled — the menu stops filtering
    // and shows only what the user has actually picked
    typing: false,
  };
}

export function useCommands(): CommandEntry[] {
  const q = useServerQuery<{ commands: CommandEntry[] }>('session.commands');
  return q.data?.commands ?? [];
}

/** Name or alias, prefix-matched — the same forgiveness the terminal's
 *  completer has: `/verb` finds `verbose`, `/exi` finds `quit`. */
export function matchCommands(all: CommandEntry[], typed: string): CommandEntry[] {
  if (!typed) return all;
  const t = typed.toLowerCase();
  return all.filter((c) =>
    c.name.startsWith(t) || c.aliases.some((a) => a.startsWith(t)));
}

export function resolveCommand(all: CommandEntry[], typed: string): CommandEntry | undefined {
  const t = typed.toLowerCase();
  return all.find((c) => c.name === t || c.aliases.includes(t));
}

/** What the command printed, or why it didn't run. Held long enough to
 *  read (`RESULT_HOLD_MS`), then cleared by `Draft`; the × closes it sooner,
 *  and a fresh keystroke clears it too. A panel with no way out stuck on
 *  screen after `/remeasure`. */
export const RESULT_HOLD_MS = 15_000;

export interface CommandResult {
  name: string;
  ok: boolean;
  lines: string[];
}

export function runCommand(
  name: string, arg: string, done: (r: CommandResult) => void,
  timeoutS?: number,
): void {
  connection.act('session_command', { name, arg }, (ok, why, data) => {
    const out = (data as { output?: string[] } | undefined)?.output ?? [];
    done({
      name,
      ok,
      // A handler that defers its work (/model restarts at the turn
      // boundary) prints nothing, and that is not a failure — say so
      // plainly rather than leaving a blank box.
      lines: ok ? (out.length ? out : ['(ran — nothing to show)'])
                : [why || 'that command failed'],
    });
    // The client waits longer than the 15 s default only for the commands
    // the session says need it (`/remeasure` rebuilds the audio path).
  }, timeoutS && timeoutS > 15 ? { timeoutMs: (timeoutS + 10) * 1000 } : undefined);
}

export function CommandMenu({ entries, selected, onPick, onHover, result, hint, running, onClose }: {
  entries: CommandEntry[];
  selected: number;
  onPick: (c: CommandEntry) => void;
  onHover: (i: number) => void;
  /** the last run's output, shown in place of the list */
  result: CommandResult | null;
  /** the resolved command once the name is settled and the user's on the argument */
  hint: CommandEntry | null;
  /** the name of a command that has been sent and not yet answered */
  running?: string | null;
  /** closes the output panel; shown whenever there is output or a run */
  onClose?: () => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);

  // keep the keyboard selection in view without moving the page
  useEffect(() => {
    const el = listRef.current?.querySelector<HTMLElement>('[data-selected="true"]');
    el?.scrollIntoView({ block: 'nearest' });
  }, [selected]);

  return (
    <Sheet level="overlay" className="vori-cmdmenu mb-sm overflow-hidden" role="listbox">
      <div className={`flex items-center gap-sm px-md py-xs ${ROW_RULE.below}`}>
        <span className="font-mono text-label font-semibold uppercase text-fg-faint" style={{ letterSpacing: '0.5px' }}>
          {result ? `/${result.name}` : running ? `/${running}` : 'commands'}
        </span>
        <span className="ml-auto flex items-center gap-sm">
          {!result && (
            <span className="font-mono text-body text-fg-faint">↑↓ · tab · enter</span>
          )}
          <InfoIcon surface="commands" />
          {(result || running) && onClose && (
            <CloseButton onClose={onClose} ariaLabel="close command output" />
          )}
        </span>
      </div>

      {running && !result ? (
        <div className="px-md py-sm font-mono text-body text-fg-muted" role="status">running…</div>
      ) : result ? (
        <pre
          className="max-h-52 overflow-auto whitespace-pre-wrap break-words px-md py-sm font-mono text-body"
          style={{ color: result.ok ? 'var(--fg-muted)' : 'var(--error, var(--fg))' }}
        >{result.lines.join('\n')}</pre>
      ) : hint ? (
        // Past the first space the user has already chosen; this is the argument
        // shape, not a choice, so it is not a click target — clicking it
        // would only wipe the argument the user is halfway through typing.
        <div className="py-xs">
          <Row entry={hint} selected={false} bare />
        </div>
      ) : entries.length === 0 ? (
        <EmptyLine className="px-md py-sm">No command by that name</EmptyLine>
      ) : (
        <div ref={listRef} className="max-h-52 overflow-auto py-2xs">
          {entries.map((c, i) => (
            <Row
              key={c.name}
              entry={c}
              selected={i === selected}
              onPick={() => onPick(c)}
              onHover={() => onHover(i)}
            />
          ))}
        </div>
      )}
    </Sheet>
  );
}

function Row({ entry, selected, onPick, onHover, bare }: {
  entry: CommandEntry;
  selected: boolean;
  onPick?: () => void;
  onHover?: () => void;
  /** the settled-name hint: shown, not offered */
  bare?: boolean;
}) {
  return (
    <div
      role={bare ? undefined : 'option'}
      aria-selected={bare ? undefined : selected}
      data-selected={selected}
      onMouseEnter={onHover}
      // mousedown, not click, and prevented: the input must not lose focus
      // between picking a row and landing on its argument
      onMouseDown={bare ? undefined : (e) => { e.preventDefault(); onPick?.(); }}
      className={`flex items-baseline gap-md px-md py-2xs ${
        bare ? '' : `cursor-pointer ${selected ? 'vori-selection' : ''}`}`}
    >
      <span className="shrink-0 font-mono text-body text-fg">
        /{entry.name}
        {entry.args && <span className="text-fg-faint"> {entry.args}</span>}
      </span>
      {entry.tier === 'consequential' && (
        <StatusDot
          title="Ginu has to ask you before running this one for you"
          color="fg-faint"
          className="mt-[1px]"
        />
      )}
      <span className="min-w-0 flex-1 truncate text-body text-fg-muted">{entry.what}</span>
    </div>
  );
}
