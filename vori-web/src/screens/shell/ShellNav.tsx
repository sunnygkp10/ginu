/** Durable shell management: one compact row per shell, grouped or by recency.
 *  The phone hides this column and uses the same rows (T2.7). */
import { InlineAlert } from '../../components/InlineAlert';
import { Plus } from 'lucide-react';
import { EmptyLine } from '../../components/EmptyState';
import { useState } from 'react';
import type { ShellGroup, ShellRow } from 'vori-types';
import { markKeyboardNav } from '../../app/sections';
import { Button } from '../../components/Button';
import { NavCollapseButton, useNavSplitFrame } from '../../components/NavSplit';
import { SubNav, SubNavGroup, SubNavHeader, SubNavRow, SubNavSlot } from '../../components/SubNav';
import { IconButton } from '../../components/IconButton';
import { Presence } from '../../components/Presence';
import { StateGlyph } from '../../components/StateGlyph';
import { Tooltip } from '../../components/Tooltip';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useShells } from '../../store/slices';
import { useView } from '../../store/view';
import { useWired } from '../../store/wired';
import { InlineEnd } from './InlineEnd';
import { useCreateShell, useShellLayout } from './layout';
import { GroupMenu, ListMenu, type ShellSort } from './ListMenus';
import { InlineGroupRename, InlineRename, ShellMenu } from './ShellMenu';
import { shellCommand, useShellAction } from './ShellForms';
import { isLost, needsAttention, shellGlyph, shellPath, shellSubtitle } from './shellState';
import { ICON } from '../../components/icons'
import './shell.css';

const bySort = (a: ShellRow, b: ShellRow) => a.sort_key - b.sort_key || a.name.localeCompare(b.name);
const touched = (s: ShellRow) => Math.max(s.activity_at || 0, s.last_input_at || 0);

interface Section { key: string; group?: ShellGroup; rows: ShellRow[] }
/** Ungrouped shells lead with no heading. A shell whose group id no longer
 *  resolves stays visible there rather than vanishing from the list. */
export function sectionsFor(sort: ShellSort, shells: ShellRow[], groups: ShellGroup[]): Section[] {
  if (sort === 'clock') return [{ key: '', rows: [...shells].sort((a, b) => touched(b) - touched(a)) }];
  const known = new Set(groups.map((g) => g.id));
  const loose = shells.filter((s) => !s.group || !known.has(s.group)).sort(bySort);
  return [
    ...(loose.length ? [{ key: '', rows: loose }] : []),
    ...groups.map((g) => ({ key: g.id, group: g, rows: shells.filter((s) => s.group === g.id).sort(bySort) })),
  ];
}

function ShellRowItem({ row, groups, focused, onScreen, blocked, renaming, ending, onRename, onRenamed, onEnd, onEndDone, onEnded, openInNewPane, onOpen }: {
  row: ShellRow; groups: ShellGroup[]; focused: boolean; onScreen: boolean; blocked: boolean; renaming: boolean; ending: boolean;
  onRename: () => void; onRenamed: () => void; onEnd: () => void; onEndDone: () => void; onEnded: () => void; openInNewPane?: () => void; onOpen: () => void;
}) {
  const move = useWired({ acts: ['shell.group'] }).wired;
  if (ending) return <div className={focused ? 'vori-selection' : undefined}><InlineEnd row={row} onDone={onEndDone} onEnded={onEnded} /></div>;
  const subtitle = shellSubtitle(row);
  const glyph = <span className="shell-glyph" aria-hidden><StateGlyph state={shellGlyph(row)} /></span>;
  if (renaming) return <SubNavSlot icon={glyph} selected={focused}><InlineRename row={row} onDone={onRenamed} /></SubNavSlot>;
  return <Tooltip side="right" content={<><span className="block font-mono">{shellPath(row)}</span>{row.cmd && <span className="block text-fg-muted">{row.cmd.replace(/^-/, '')}</span>}</>}>
    <SubNavRow to={`/shell/${row.id}`} data-shell-link aria-label={`Open ${row.name}`} aria-description={subtitle || undefined}
      icon={glyph} label={row.name} description={subtitle || undefined} selected={focused} marked={onScreen && !focused} className="max-md:min-h-11"
      draggable={!blocked && move} onDragStart={(e) => e.dataTransfer.setData('application/x-vori-shell', row.id)}
      onClick={(e) => { if (e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) { e.preventDefault(); onOpen(); } }}
      onDoubleClick={(e) => { if (!blocked) { e.preventDefault(); onRename(); } }}
      actions={!blocked ? <ShellMenu row={row} groups={groups} onRename={onRename} onEnd={onEnd} onOpenInPane={openInNewPane} /> : undefined} />
  </Tooltip>;
}

/** Shells the host lost in a restart: one line, never rows (D5). */
function LostLine({ lost }: { lost: ShellRow[] }) {
  const canReopen = useWired({ acts: ['shell.restart'] }).wired;
  const canDismiss = useWired({ acts: ['shell.dismiss_lost'] }).wired;
  const { pending, error, run } = useShellAction();
  if (!lost.length) return null;
  const reopen = () => void run(async () => { for (const s of lost) await shellCommand('shell.restart', { id: s.id }); });
  const dismiss = () => void run(async () => { await shellCommand('shell.dismiss_lost', { ids: lost.map((s) => s.id) }); });
  return <div className="shell-lost" role="status">
    <p className="text-body text-fg-muted">{lost.length} {lost.length === 1 ? 'shell' : 'shells'} ended when the host restarted</p>
    <div className="shell-actions"><Button size="compact" variant="ghost" disabled={pending || !canReopen} onClick={reopen}>Reopen</Button><Button size="compact" variant="ghost" disabled={pending || !canDismiss} onClick={dismiss}>Dismiss</Button></div>
    {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
  </div>;
}

export function ShellNav() {
  const layout = useShellLayout();
  const creating = useCreateShell();
  const { shells: allShells = [], groups = [], tmux } = useShells((s) => s.data);
  // A lost shell keeps its record so it can be reopened, but it is never a row.
  const shells = allShells.filter((s) => !isLost(s));
  const lost = allShells.filter(isLost);
  const available = useWired({ slices: ['shells'] }).wired;
  const move = useWired({ acts: ['shell.group'] }).wired;
  const blocked = !available || !tmux || Boolean(tmux.hint);
  const sortKey = useView((s) => s.shellView); const setView = useView((s) => s.set);
  const [renaming, setRenaming] = useState('');
  const [renamingGroup, setRenamingGroup] = useState('');
  const [ending, setEnding] = useState('');
  const [drop, setDrop] = useState<string | null>(null);
  const action = useShellAction();
  const active = layout.visible;
  const focusedId = layout.focused;
  const dropOnto = (section: Section, id: string) => void action.run(async () => {
    if (shells.filter((s) => s.id === id).length !== 1 || (section.key && groups.filter((g) => g.id === section.key).length !== 1)) throw new Error('This shell or group is no longer available.');
    await shellCommand('shell.group', { id, group: section.key });
  });
  const onKey = (e: React.KeyboardEvent) => {
    if (!(e.target instanceof HTMLAnchorElement) || !e.target.hasAttribute('data-shell-link')) return;
    if (e.key === 'Escape') { e.preventDefault(); document.querySelector<HTMLElement>('[data-rail-item][aria-current="page"]')?.focus(); return; }
    if (e.key === 'Enter') markKeyboardNav();
    const rows = Array.from(e.currentTarget.querySelectorAll<HTMLAnchorElement>('[data-shell-link]'));
    const i = rows.indexOf(e.target);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); rows[Math.max(0, Math.min(rows.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))]?.focus(); }
  };
  const sort: ShellSort = sortKey === 'clock' ? 'clock' : 'groups';
  // a phone shows the list as its landing view and a pane once one is open
  if (!layout.desktop && layout.routeIds.length) return null;
  const frame = useNavSplitFrame();
  const header = <SubNavHeader title="Shells" count={shells.length} info={<InfoIcon surface="shell" />} actions={<>
    <Tooltip content={creating.pending ? 'Opening…' : 'New shell'}>
      <IconButton pending={creating.pending} size="compact" variant="ghost" tooltip={false} className="shell-icon" label={creating.pending ? 'Opening…' : 'New shell'} disabled={blocked || !creating.wired || creating.pending} onClick={() => creating.create()}><Plus size={ICON.control} strokeWidth={1.5} /></IconButton>
    </Tooltip>
    <ListMenu sort={sort} onSort={(next) => setView({ shellView: next })} disabled={blocked} />
    {frame && <NavCollapseButton frame={frame} name="shell" />}
  </>} />;
  return <SubNav label="Shells" header={header} onKeyDown={onKey}>
    <Presence>{blocked && <EmptyLine className="px-lg py-sm [overflow-wrap:anywhere]">{tmux?.hint || 'Shell information is unavailable on this host.'}</EmptyLine>}</Presence>
    <Presence>{(creating.error || action.error) && <InlineAlert tone="error" bare className="px-lg py-sm [overflow-wrap:anywhere]">{creating.error || action.error}</InlineAlert>}</Presence>
    {!blocked && <LostLine lost={lost} />}
    {sectionsFor(sort, shells, groups).map((section) => <SubNavGroup key={section.key || 'loose'} className="shell-drop" data-drop={drop === section.key || undefined}
      label={section.group ? (renamingGroup === section.group.id ? <InlineGroupRename group={section.group} onDone={() => setRenamingGroup('')} /> : section.group.name) : undefined}
      actions={section.group ? <span className="shell-group-tools flex items-center">
        {section.rows.some(needsAttention) && <span role="img" aria-label="A shell here needs attention" className="shell-glyph"><StateGlyph state="blocked" /></span>}
        {!blocked && renamingGroup !== section.group.id && <>
          <IconButton pending={creating.pending} size="compact" variant="ghost" tooltip={false} className="shell-icon" label={`New shell in ${section.group.name}`} disabled={!creating.wired || creating.pending} onClick={() => creating.create(section.key)}><Plus size={ICON.control} strokeWidth={1.5} /></IconButton>
          <GroupMenu group={section.group} onRename={() => setRenamingGroup(section.group!.id)} />
        </>}
      </span> : undefined}
      onDragOver={(e) => { if (!blocked && move && sort === 'groups') { e.preventDefault(); setDrop(section.key); } }} onDragLeave={() => setDrop(null)}
      onDrop={(e) => { e.preventDefault(); setDrop(null); if (blocked || !move || sort !== 'groups') return; dropOnto(section, e.dataTransfer.getData('application/x-vori-shell')); }}>
      {section.rows.map((s) => <ShellRowItem key={s.id} row={s} groups={groups} blocked={blocked} focused={s.id === focusedId} onScreen={active.includes(s.id)}
        renaming={renaming === s.id} onRename={() => setRenaming(s.id)} onRenamed={() => setRenaming('')}
        ending={ending === s.id} onEnd={() => setEnding(s.id)} onEndDone={() => setEnding('')}
        onEnded={() => setEnding('')}
        openInNewPane={layout.canOpenInNewPane(s) ? () => layout.openInNewPane(s.id) : undefined} onOpen={() => layout.open(s.id)} />)}
      <Presence>{section.group && !section.rows.length && <EmptyLine className="px-lg py-sm">No shells in this group</EmptyLine>}</Presence>
    </SubNavGroup>)}
    <Presence>{!shells.length && !blocked && <EmptyLine className="px-lg py-sm">Open your first shell with the + above.</EmptyLine>}</Presence>
  </SubNav>;
}
