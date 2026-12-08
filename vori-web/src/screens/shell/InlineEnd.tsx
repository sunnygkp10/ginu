/** Ending a shell asks only if something is running, and asks where you
 *  clicked (design D6). Mounted in place of the row or pane that was acted on:
 *  it sends the free `shell.close_idle`, which the host answers from the live
 *  foreground command. Only a `busy` refusal turns into a question; the
 *  confirmed end is the existing consequential `shell.close`. */
import { InlineAlert } from '../../components/InlineAlert';
import { useEffect, useRef, useState } from 'react';
import type { ShellRow } from 'vori-types';
import { Button } from '../../components/Button';
import { useWired } from '../../store/wired';
import { shellCommand, useShellAction } from './ShellForms';

/** the host refuses with `busy: <cmd>`; anything else is a real failure */
const busyCommand = (cause: unknown) => (cause instanceof Error ? /busy: ?(.*)$/.exec(cause.message)?.[1] : undefined);

export function InlineEnd({ row, onDone, onEnded }: {
  row: ShellRow;
  /** Keep running, or a dismissed error: the surface goes back to normal */
  onDone: () => void;
  /** the shell is gone — drop it from the route */
  onEnded: () => void;
}) {
  const idle = useWired({ acts: ['shell.close_idle'] }).wired;
  const hardClose = useWired({ acts: ['shell.close'] }).wired;
  // the cmd to name: the host's answer, never the browser's older copy
  const [busy, setBusy] = useState<string | null>(null);
  // an older host has no close_idle, so it cannot say whether anything runs — ask
  const [asking, setAsking] = useState(!idle);
  const { pending, error, run } = useShellAction();
  const started = useRef(false);
  const end = () => run(async () => {
    try { await shellCommand('shell.close_idle', { id: row.id }); onEnded(); }
    catch (cause) { const cmd = busyCommand(cause); if (cmd === undefined) throw cause; setBusy(cmd); setAsking(true); }
  });
  useEffect(() => { if (idle && !started.current) { started.current = true; void end(); } }, []);
  const confirm = () => run(async () => { await shellCommand('shell.close', { id: row.id, confirm: true }); onEnded(); });
  if (!asking) {
    return <div className="shell-end" role="group" aria-label={`Ending ${row.name}`} aria-busy={pending}>
      {error ? <>
        <InlineAlert tone="error" bare>{error}</InlineAlert>
        <div className="shell-actions"><Button disabled={pending} onClick={() => void end()}>Retry</Button><Button autoFocus variant="ghost" onClick={onDone}>Cancel</Button></div>
      </> : <p className="text-body text-fg-muted">Ending {row.name}…</p>}
    </div>;
  }
  return <div className="shell-end" role="group" aria-label={`End ${row.name}?`} onKeyDown={(e) => { if (e.key === 'Escape' && !pending) { e.stopPropagation(); onDone(); } }}>
    <p className="text-body">{busy ? `${busy} is still running. End it?` : `End ${row.name}?`}</p>
    {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
    <div className="shell-actions">
      <Button pending={pending} variant="danger" disabled={pending || !hardClose} onClick={() => void confirm()}>{pending ? 'Ending…' : 'End shell'}</Button>
      <Button autoFocus variant="ghost" disabled={pending} onClick={onDone}>Keep running</Button>
    </div>
  </div>;
}
