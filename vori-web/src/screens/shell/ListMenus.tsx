/** The ⋯ menus of the list: the header's (New group, Sort) and a group's
 *  (Rename group, Remove group). Removing a group ungroups its shells and
 *  never ends one, so nothing here asks. */
import { InlineAlert } from '../../components/InlineAlert';
import { useState } from 'react';
import type { ShellGroup } from 'vori-types';
import { TextField } from '../../components/Field';
import { useWired } from '../../store/wired';
import { MenuItem, PopMenu } from './PopMenu';
import { shellCommand, useShellAction } from './ShellForms';

export type ShellSort = 'groups' | 'clock';
export const SORTS: { key: ShellSort; label: string }[] = [{ key: 'groups', label: 'Groups' }, { key: 'clock', label: 'Recent' }];

export function ListMenu({ sort, onSort, disabled }: { sort: ShellSort; onSort: (sort: ShellSort) => void; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const [naming, setNaming] = useState(false);
  const [draft, setDraft] = useState('');
  const canCreate = useWired({ acts: ['shell.group_create'] }).wired;
  const { pending, error, setError, run } = useShellAction();
  const change = (next: boolean) => { setOpen(next); if (!next) { setNaming(false); setDraft(''); setError(''); } };
  const create = () => void run(async () => {
    if (!draft.trim()) throw new Error('Give the group a name.');
    await shellCommand('shell.group_create', { name: draft.trim() });
    change(false);
  });
  return <PopMenu label="Shell list options" open={open} onOpenChange={change} focusKey={String(naming)}>
    {naming ? <form className="shell-menu-form" aria-label="New group" onSubmit={(e) => { e.preventDefault(); create(); }}
                    onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); setNaming(false); setDraft(''); setError(''); } }}>
      <TextField aria-label="Group name" size="touch" value={draft} disabled={pending} onChange={(e) => setDraft(e.target.value)} placeholder="Group name" />
    </form> : <>
      <MenuItem label="New group…" onClick={() => setNaming(true)} disabled={disabled || !canCreate} />
      <p className="shell-menu-heading text-label uppercase font-mono text-fg-faint">Sort</p>
      {SORTS.map((s) => <MenuItem key={s.key} radio label={s.label} checked={sort === s.key} onClick={() => { onSort(s.key); change(false); }} />)}
    </>}
    {error && <InlineAlert tone="error" bare className="shell-menu-note">{error}</InlineAlert>}
  </PopMenu>;
}

export function GroupMenu({ group, onRename }: { group: ShellGroup; onRename: () => void }) {
  const [open, setOpen] = useState(false);
  const canRename = useWired({ acts: ['shell.group_rename'] }).wired;
  const canRemove = useWired({ acts: ['shell.group_remove'] }).wired;
  const { pending, error, setError, run } = useShellAction();
  const change = (next: boolean) => { setOpen(next); if (!next) setError(''); };
  return <PopMenu label={`Actions for group ${group.name}`} open={open} onOpenChange={change}>
    <MenuItem label="Rename group" disabled={!canRename} onClick={() => { change(false); onRename(); }} />
    <MenuItem label="Remove group" danger disabled={!canRemove || pending} onClick={() => void run(async () => { await shellCommand('shell.group_remove', { id: group.id }); change(false); })} />
    {error && <InlineAlert tone="error" bare className="shell-menu-note">{error}</InlineAlert>}
  </PopMenu>;
}
