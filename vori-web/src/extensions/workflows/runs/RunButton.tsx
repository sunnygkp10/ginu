/**
 * The primary Run button on the run history page. It sends the same
 * `workflow_verb` act the voice door does, with `by: "screen"`. A refusal
 * (switched off, a required input with no value, busy) shows beside the
 * button in the server's words; the full inputs form lives on the
 * workflow page.
 */
import { Play } from 'lucide-react';
import { useState } from 'react';
import { Button } from '../../../components/Button';
import { ICON } from '../../../components/icons';
import { connection } from '../../../connection/connection';

export function runWorkflow(slug: string): Promise<{ ok: boolean; message: string }> {
  return new Promise((resolve) => {
    connection.act('workflow_verb', { action: 'run', slug, by: 'screen' } as never, (ok, why) => {
      resolve({ ok, message: ok ? '' : why });
    });
  });
}

export function RunButton({ slug, enabled }: { slug: string; enabled: boolean }) {
  const [why, setWhy] = useState('');
  const reason = !enabled ? 'Switched off' : why;
  return (
    <span className="flex items-center gap-md">
      {reason && <span className="text-body text-fg-muted" data-run-reason>{reason}</span>}
      <Button
        variant="primary" size="compact" disabled={!enabled}
        onClick={async () => { setWhy(''); const r = await runWorkflow(slug); if (!r.ok) setWhy(r.message); }}
      >
        <span className="flex items-center gap-xs"><Play size={ICON.inline} strokeWidth={1.5} /> Run</span>
      </Button>
    </span>
  );
}
