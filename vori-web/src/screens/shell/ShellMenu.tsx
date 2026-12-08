/** The one ⋯ menu, the same on a row and on a pane (design D8). It never
 *  confirms anything itself: End hands back to the surface that was clicked,
 *  which answers in place (InlineEnd). */
import { InlineAlert } from '../../components/InlineAlert';
import { useState } from 'react';
import type { ShellGroup, ShellRow } from 'vori-types';
import { TextField } from '../../components/Field';
import { useWired } from '../../store/wired';
import { MenuItem, PopMenu } from './PopMenu';
import { shellCommand, useShellAction } from './ShellForms';
import { isStopped } from './shellState';

export function ShellMenu({ row, groups, onRename, onEnd, onOpenInPane, className = '' }: {
  row: ShellRow; groups: ShellGroup[];
  /** the surface turns its name into an input */
  onRename: () => void;
  onEnd: () => void;
  /** given only when the shell is off screen and the pane count can grow */
  onOpenInPane?: () => void;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<'root' | 'group' | 'new-group'>('root');
  const [draft, setDraft] = useState('');
  const action = useShellAction();
  const canRename = useWired({ acts: ['shell.rename'] }).wired;
  const canMove = useWired({ acts: ['shell.group'] }).wired;
  const canCreateGroup = useWired({ acts: ['shell.group_create'] }).wired;
  const canRestart = useWired({ acts: ['shell.restart'] }).wired;
  // an older host has only the confirmed close; InlineEnd copes with either
  const endIdle = useWired({ acts: ['shell.close_idle'] }).wired;
  const endHard = useWired({ acts: ['shell.close'] }).wired;
  const canEnd = endIdle || endHard;
  const change = (next: boolean) => {
    setOpen(next);
    if (!next) { setView('root'); setDraft(''); action.setError(''); }
  };
  const choose = (fn: () => void) => () => { change(false); fn(); };
  const move = (group: string) => void action.run(async () => {
    if (group && groups.filter((g) => g.id === group).length !== 1) throw new Error('This group is no longer available. Choose another group.');
    await shellCommand('shell.group', { id: row.id, group });
    change(false);
  });
  const createGroup = () => void action.run(async () => {
    if (!draft.trim()) throw new Error('Give the group a name.');
    const made = await shellCommand('shell.group_create', { name: draft.trim() }) as { id?: string };
    if (!made?.id) throw new Error('The host did not return the new group ID.');
    await shellCommand('shell.group', { id: row.id, group: made.id });
    change(false);
  });
  const restart = () => void action.run(async () => { await shellCommand('shell.restart', { id: row.id }); change(false); });
  const off = action.pending;
  return <PopMenu label={`Actions for ${row.name}`} open={open} onOpenChange={change} focusKey={view} className={className}>
    {view === 'root' && <>
      <MenuItem label="Rename" onClick={choose(onRename)} disabled={!canRename} />
      <MenuItem label="Move to group ▸" onClick={() => setView('group')} disabled={!canMove} />
      {onOpenInPane && <MenuItem label="Open in new pane" onClick={choose(onOpenInPane)} />}
      {isStopped(row) && <MenuItem label="Restart" onClick={restart} disabled={!canRestart || off} />}
      <MenuItem label="End shell" onClick={choose(onEnd)} disabled={!canEnd} danger />
    </>}
    {view === 'group' && <>
      <MenuItem radio label="Ungrouped" checked={!row.group} onClick={() => move('')} disabled={off} />
      {groups.map((g) => <MenuItem key={g.id} radio label={g.name} checked={row.group === g.id} onClick={() => move(g.id)} disabled={off} />)}
      <MenuItem label="New group…" onClick={() => setView('new-group')} disabled={!canCreateGroup || off} />
    </>}
    {view === 'new-group' && <form className="shell-menu-form" aria-label="New group" onSubmit={(e) => { e.preventDefault(); createGroup(); }}
                                   onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); setView('group'); setDraft(''); action.setError(''); } }}>
      <TextField aria-label="Group name" size="touch" value={draft} disabled={off} onChange={(e) => setDraft(e.target.value)} placeholder="Group name" />
    </form>}
    {action.error && <InlineAlert tone="error" bare className="shell-menu-note">{action.error}</InlineAlert>}
  </PopMenu>;
}

/** Rename in place: Enter saves, Esc cancels. The name is the host's until its
 *  ack arrives; a refused rename keeps the draft and says why. */
function InlineName({ current, label, empty, save, onDone }: {
  current: string; label: string; empty: string; save: (name: string) => Promise<unknown>; onDone: () => void;
}) {
  const [name, setName] = useState(current);
  const { pending, error, run } = useShellAction();
  const commit = () => void run(async () => {
    const next = name.trim();
    if (!next) throw new Error(empty);
    if (next !== current) await save(next);
    onDone();
  });
  return <span className="shell-rename">
    <TextField autoFocus aria-label={label} size="compact" value={name} disabled={pending} onChange={(e) => setName(e.target.value)} onFocus={(e) => e.target.select()} onBlur={() => { if (!pending) onDone(); }}
           onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } else if (e.key === 'Escape' && !pending) { e.stopPropagation(); onDone(); } }} />
    {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
  </span>;
}
export function InlineRename({ row, onDone }: { row: ShellRow; onDone: () => void }) {
  return <InlineName current={row.name} label={`Name for ${row.name}`} empty="Give the shell a name." onDone={onDone} save={(name) => shellCommand('shell.rename', { id: row.id, name })} />;
}
export function InlineGroupRename({ group, onDone }: { group: ShellGroup; onDone: () => void }) {
  return <InlineName current={group.name} label={`Name for group ${group.name}`} empty="Give the group a name." onDone={onDone} save={(name) => shellCommand('shell.group_rename', { id: group.id, name })} />;
}
