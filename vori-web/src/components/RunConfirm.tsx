import { InlineAlert } from './InlineAlert';
import { useRef, useState } from 'react';
import { ConfirmDialog } from './ConfirmDialog';
import { connection } from '../connection/connection';
import { useWired } from '../store/wired';

/** the confirm step a billable spawn needs, never a bare click — task-board
 *  T4.3, whose done-condition is "no single-click run path remains anywhere
 *  in the app". It lived in three places at once (TasksSection, BacklogScreen
 *  and, unconfirmed, DetailPopup's Run now); one copy here is what makes that
 *  sentence checkable rather than a thing each surface decides for itself. */
export function RunConfirm({ open, onClose, title, label, onRan }: {
  open: boolean; onClose: () => void; title: string; label: string;
  /** called only after the act comes back ok — lets a detail view close
   *  itself behind the modal instead of racing it */
  onRan?: () => void;
}) {
  const runWired = useWired({ acts: ['task_run'] });
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const inFlight = useRef(false);
  return (
    <ConfirmDialog open={open} onClose={onClose} ariaLabel={`run ${title} now`}
                   title={<>Run “{title}” now?</>}
                   confirmLabel={pending ? 'Starting…' : 'Run now'}
                   pending={pending} confirmDisabled={!runWired.wired}
                   onConfirm={() => {
                     if (inFlight.current) return;
                     inFlight.current = true;
                     setPending(true); setError('');
                     connection.act('task_run', { label }, (ok, why) => {
                       inFlight.current = false; setPending(false);
                       if (ok) { onClose(); onRan?.(); } else setError(why || 'Could not start the task.');
                     });
                   }}>
      <p className="text-body text-fg-muted">This spawns a real agent — it costs money and starts right away.</p>
      {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
    </ConfirmDialog>
  );
}
