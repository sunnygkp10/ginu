/**
 * The workflow page's primary action (plan §4.3, D6): **Run**, with the
 * reason it cannot be pressed written as plain text beside it. A workflow
 * with required inputs opens a small dialog first — one field per input,
 * labelled with the input's own `ask` text. The act carries `by: "screen"`.
 *
 * A refusal from the server (a missing input it still wants, a run that
 * would not start) shows in the dialog's footer, or beside the button when
 * there was no dialog, in the server's words.
 */
import { Play } from 'lucide-react';
import { useState } from 'react';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { TextField } from '../../components/Field';
import { ICON } from '../../components/icons';
import { requiredInputs } from './format';
import { runWorkflow } from './workflowVerb';
import type { WorkflowInput } from './graph';

export function RunButton({ slug, name, inputs, blockedReason }: {
  slug: string;
  name: string;
  inputs: WorkflowInput[] | undefined;
  /** from `runBlockReason`; null when the workflow may run */
  blockedReason: string | null;
}) {
  const asks = requiredInputs(inputs);
  const [open, setOpen] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [why, setWhy] = useState('');

  const start = async (given?: Record<string, unknown>) => {
    setWhy('');
    const r = await runWorkflow(slug, given);
    if (!r.ok) { setWhy(r.message); return; }
    setOpen(false);
    setValues({});
  };

  const missing = asks.some((i) => !(values[i.name ?? ''] ?? '').trim());

  return (
    <>
      <span className="flex items-center gap-sm">
        {blockedReason && (
          <span className="text-body text-fg-muted" data-run-blocked>{blockedReason}</span>
        )}
        {!blockedReason && why && !open && (
          <span role="alert" className="text-body" style={{ color: 'var(--error)' }}>{why}</span>
        )}
        <Button
          variant="primary"
          disabled={Boolean(blockedReason)}
          onClick={() => (asks.length > 0 ? (setWhy(''), setOpen(true)) : start())}
        >
          <span className="flex items-center gap-xs"><Play size={ICON.inline} strokeWidth={1.5} /> Run</span>
        </Button>
      </span>

      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        size="sm"
        title={`Run ${name}`}
        footer={(
          <>
            {why ? (
              <span role="alert" className="mr-auto min-w-0 text-body" style={{ color: 'var(--error)' }}>{why}</span>
            ) : <span className="mr-auto" />}
            <Button variant="ghost" size="compact" onClick={() => setOpen(false)}>Cancel</Button>
            <Button
              variant="primary" size="compact" disabled={missing}
              onClick={() => start(Object.fromEntries(asks.map((i) => [i.name, (values[i.name ?? ''] ?? '').trim()])))}
            >
              Run
            </Button>
          </>
        )}
      >
        {asks.map((i) => (
          <TextField
            key={i.name}
            label={i.ask || i.name}
            hint={i.ask && i.name ? i.name : undefined}
            value={values[i.name ?? ''] ?? ''}
            onChange={(e) => setValues((v) => ({ ...v, [i.name ?? '']: e.target.value }))}
          />
        ))}
      </Dialog>
    </>
  );
}
