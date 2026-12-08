/** Pane identity stays the shell ID. One 28px header line (design §3) and a
 *  footer only when the shell stopped; nothing covers terminal output. */
import { InlineAlert } from '../../components/InlineAlert';
import { ChevronDown, Maximize2, Minimize2, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import type { ShellGroup, ShellRow } from 'vori-types';
import { Button } from '../../components/Button';
import { IconButton } from '../../components/IconButton';
import { StateGlyph } from '../../components/StateGlyph';
import { Tooltip } from '../../components/Tooltip';
import { useAction } from '../../keys/useAction';
import { useActionLabel } from '../../keys/useActionLabel';
import { useServerQuery } from '../../connection/query';
import { LiveTerm } from '../../terminal/LiveTerm';
import { useWired } from '../../store/wired';
import { InlineEnd } from './InlineEnd';
import { MenuItem, PopMenu } from './PopMenu';
import { shellCommand, useShellAction } from './ShellForms';
import { InlineRename, ShellMenu } from './ShellMenu';
import { isRunning, isStopped, shellGlyph, shellPath } from './shellState';
import { ICON } from '../../components/icons'

/** the running shells that are not on screen, then New shell here */
function PaneSwitcher({ row, shells, onScreen, onPick, onNewShell }: {
  row: ShellRow; shells: ShellRow[]; onScreen: string[]; onPick: (id: string) => void; onNewShell: () => void;
}) {
  const [open, setOpen] = useState(false);
  const others = shells.filter((s) => isRunning(s) && !onScreen.includes(s.id));
  const canCreate = useWired({ acts: ['shell.create'] }).wired;
  const choose = (fn: () => void) => () => { setOpen(false); fn(); };
  return <PopMenu label={`Switch shell in ${row.name}`} open={open} onOpenChange={setOpen} className="shell-pane-switch text-body"
                  trigger={<><span className="shell-pane-name">{row.name}</span><ChevronDown size={ICON.inline} aria-hidden /></>}>
    {others.map((s) => <MenuItem key={s.id} label={s.name} onClick={choose(() => { if (shells.filter((x) => x.id === s.id).length === 1) onPick(s.id); })} />)}
    {others.length > 0 && <hr className="shell-menu-rule" />}
    <MenuItem label="New shell here" onClick={choose(onNewShell)} disabled={!canCreate} />
  </PopMenu>;
}

export function ShellPane({ id, row, shells, groups = [], onScreen = [], onReassign, onNewShell, onClose, maximised, onToggleMaximise, focus, onFocus }: {
  id: string; row: ShellRow | undefined; shells: ShellRow[]; groups?: ShellGroup[];
  /** the shells every pane shows, for the switcher */
  onScreen?: string[];
  onReassign: (id: string) => void;
  onNewShell?: () => void;
  /** Close pane; absent when there is only one pane */
  onClose?: () => void;
  /** Full-screen toggle; absent when there is nothing to maximise against (one pane, or a phone) */
  maximised?: boolean; onToggleMaximise?: () => void;
  /** with more than one pane: this pane has the keyboard, or another does */
  focus?: 'focused' | 'other'; onFocus?: () => void;
}) {
  const attach = useWired({ acts: ['shell.attach', 'shell.detach', 'shell.resize'] }).wired;
  const canRestart = useWired({ acts: ['shell.restart'] }).wired;
  const [sawRunning, setSawRunning] = useState(false);
  useEffect(() => { if (row && isRunning(row)) setSawRunning(true); }, [row]);
  const [renaming, setRenaming] = useState(false);
  const [ending, setEnding] = useState(false);
  const [attachError, setAttachError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const restart = useShellAction();
  const box = useRef<HTMLElement>(null);
  const maximiseKey = useActionLabel('terminal.maximise');
  useAction('terminal.maximise', () => { onToggleMaximise?.(); }, { enabled: Boolean(onToggleMaximise), within: () => box.current });
  const stopped = row ? isStopped(row) : false;
  // a shell that stopped before this pane opened has no live terminal to keep:
  // the host's capture is its last output
  const capture = useServerQuery<{ text: string }>('shell.capture', { id }, { enabled: stopped && !sawRunning });
  const showTerminal = Boolean(row && attach && (!stopped || sawRunning));
  const doRestart = () => void restart.run(async () => { await shellCommand('shell.restart', { id }); });
  const message = !row ? 'This shell is no longer available.'
    : !attach ? 'This host does not support live terminals.'
    : stopped && !sawRunning ? (capture.data?.text ?? 'Stopped. Its output could not be loaded.') : '';
  return <section ref={box} className="shell-pane" aria-label={`Terminal ${row?.name ?? id}`} data-shell-pane={id} data-focus={focus} onFocusCapture={onFocus} onPointerDownCapture={onFocus}
                  onKeyDown={(e) => { if (stopped && e.key === 'Enter' && canRestart && !restart.pending && !(e.target instanceof HTMLButtonElement || e.target instanceof HTMLInputElement)) { e.preventDefault(); doRestart(); } }}>
    <header className="shell-pane-header">
      {row && ending ? <InlineEnd row={row} onDone={() => setEnding(false)} onEnded={() => setEnding(false)} /> : <>
        {row && <span className="shell-glyph" aria-hidden><StateGlyph state={shellGlyph(row)} /></span>}
        {row && renaming ? <InlineRename row={row} onDone={() => setRenaming(false)} />
          : row && <PaneSwitcher row={row} shells={shells} onScreen={onScreen} onPick={onReassign} onNewShell={onNewShell ?? (() => {})} />}
        <p className="shell-cwd text-body font-mono text-fg-faint">{row ? shellPath(row) : `No shell matches ${id}.`}</p>
        {row && <ShellMenu row={row} groups={groups} onRename={() => setRenaming(true)} onEnd={() => setEnding(true)} className="shell-pane-menu" />}
        {onToggleMaximise && <Tooltip content={`${maximised ? 'Restore panes' : 'Full screen'}${maximiseKey ? ` (${maximiseKey})` : ''}`}><IconButton size="compact" variant="ghost" tooltip={false} className="shell-icon" label={maximised ? 'Restore panes' : 'Full screen'} aria-pressed={maximised} onClick={onToggleMaximise}>{maximised ? <Minimize2 size={ICON.control} /> : <Maximize2 size={ICON.control} />}</IconButton></Tooltip>}
        {onClose && <Tooltip content="Close pane — the shell keeps running"><IconButton size="compact" variant="ghost" tooltip={false} className="shell-icon" label="Close pane" onClick={onClose}><X size={ICON.control} /></IconButton></Tooltip>}
      </>}
    </header>
    <div className="shell-terminal-slot">
      {showTerminal && !attachError ? <LiveTerm key={attempt} id={id} readOnly={stopped} onAttachError={setAttachError} />
        : attachError ? <div className="shell-pane-message text-body"><InlineAlert tone="error" bare>{attachError}</InlineAlert><Button onClick={() => { setAttachError(''); setAttempt((n) => n + 1); }}>Retry</Button></div>
        : <pre className="shell-pane-message shell-capture text-body font-mono text-fg-muted">{message}</pre>}
    </div>
    {row && stopped && !ending && <footer className="shell-pane-status">
      <p className="text-body text-fg-muted">{row.exit_code == null ? 'Stopped' : `Stopped · exit ${row.exit_code}`}</p>
      {restart.error && <InlineAlert tone="error" bare>{restart.error}</InlineAlert>}
      <Button pending={restart.pending} disabled={!canRestart || restart.pending} onClick={doRestart}>Restart</Button>
      <Button variant="ghost" onClick={() => setEnding(true)}>End</Button>
    </footer>}
  </section>;
}
