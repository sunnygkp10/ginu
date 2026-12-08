/**
 * Pause ▾ / Resume (plan §4.3, D8, D9), beside Run while a run is live.
 *
 * The menu has three items. **Pause after this step** (first, the safe
 * default) sends at once: the run finishes the step in flight, then holds.
 * **Pause now** and **Stop the run** each open a small confirmation that
 * says what happens to the work in flight, and send nothing until
 * confirmed. A paused (or pausing) run shows **Resume** in its place, and
 * Stop stays available beside it.
 */
import { ChevronDown, Pause, Play, Square } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { AnchoredPopover } from '../../components/AnchoredPopover';
import { Button } from '../../components/Button';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { ICON } from '../../components/icons';
import { pauseRun, resumeRun, stopRun, type WorkflowVerbResult } from './workflowVerb';

type Confirming = 'now' | 'stop' | null;

function Item({ label, hint, onClick, danger }: {
  label: string; hint?: string; onClick: () => void; danger?: boolean;
}) {
  return (
    <button
      type="button" role="menuitem" onClick={onClick}
      className="flex w-full flex-col items-start gap-3xs rounded-sm px-md py-xs text-left transition-colors duration-micro hover:bg-hover focus-visible:bg-hover"
    >
      <span className="text-body" style={{ color: danger ? 'var(--error)' : 'var(--fg)' }}>{label}</span>
      {hint && <span className="text-body text-fg-faint">{hint}</span>}
    </button>
  );
}

export function PauseMenu({ runId, state }: {
  runId: string;
  /** `running`, `waiting`, `queued`, `pausing`, `paused`, `checkpoint` … */
  state: string;
}) {
  const anchor = useRef<HTMLSpanElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [confirming, setConfirming] = useState<Confirming>(null);
  const [why, setWhy] = useState('');

  useEffect(() => { if (open) menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus(); }, [open]);

  const settle = (r: WorkflowVerbResult) => { if (!r.ok) setWhy(r.message); return r; };
  const send = (go: () => Promise<WorkflowVerbResult>) => { setWhy(''); return go().then(settle); };

  const held = state === 'paused' || state === 'pausing';
  const needsYou = state === 'checkpoint';

  const stopButton = (
    <Button variant="ghost" onClick={() => setConfirming('stop')}>
      <span className="flex items-center gap-xs"><Square size={ICON.inline} strokeWidth={1.5} /> Stop the run</span>
    </Button>
  );

  let control: ReactNode;
  if (held) {
    control = (
      <>
        <Button onClick={() => send(() => resumeRun(runId))}>
          <span className="flex items-center gap-xs"><Play size={ICON.inline} strokeWidth={1.5} /> Resume</span>
        </Button>
        {stopButton}
      </>
    );
  } else if (needsYou) {
    control = stopButton;
  } else {
    control = (
      <span ref={anchor} className="inline-flex">
        <Button aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          <span className="flex items-center gap-xs">
            <Pause size={ICON.inline} strokeWidth={1.5} /> Pause <ChevronDown size={ICON.micro} strokeWidth={1.5} />
          </span>
        </Button>
      </span>
    );
  }

  const choose = (fn: () => void) => () => { setOpen(false); fn(); };

  return (
    <>
      <span className="flex items-center gap-sm">
        {why && <span role="alert" className="text-body" style={{ color: 'var(--error)' }}>{why}</span>}
        {control}
      </span>

      <AnchoredPopover anchor={anchor} open={open} minWidth={240}
        onClose={(reason) => { setOpen(false); if (reason === 'escape') anchor.current?.querySelector('button')?.focus(); }}>
        <div ref={menu} role="menu" aria-label="pause" className="flex flex-col p-xs">
          <Item label="Pause after this step" hint="Finishes the step in flight, then holds."
                onClick={choose(() => { void send(() => pauseRun(runId)); })} />
          <Item label="Pause now" hint="Stops the step in flight; it runs again on resume."
                onClick={choose(() => setConfirming('now'))} />
          <Item label="Stop the run" danger hint="Ends the run for good."
                onClick={choose(() => setConfirming('stop'))} />
        </div>
      </AnchoredPopover>

      <ConfirmDialog
        open={confirming === 'now'}
        onClose={() => setConfirming(null)}
        title="Pause now?"
        confirmLabel="Pause now"
        onConfirm={() => send(() => pauseRun(runId, true)).then((r) => { if (r.ok) setConfirming(null); })}
      >
        <p className="text-body text-fg">
          The step in flight is stopped part-way. Its branch and worktree are kept, and the step
          runs again from the start when you resume, with a note naming the kept branch.
        </p>
      </ConfirmDialog>

      <ConfirmDialog
        open={confirming === 'stop'}
        onClose={() => setConfirming(null)}
        title="Stop the run?"
        confirmLabel="Stop the run"
        variant="danger"
        onConfirm={() => send(() => stopRun(runId)).then((r) => { if (r.ok) setConfirming(null); })}
      >
        <p className="text-body text-fg">
          The step in flight is cancelled and nothing after it runs. Work already merged stays;
          unmerged work stays on its branch.
        </p>
      </ConfirmDialog>
    </>
  );
}
