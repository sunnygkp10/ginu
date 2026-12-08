/**
 * Run, for every Tasks surface: card ▶, detail Run, Backlog Run and Run next.
 *
 * A task bound to a project's `tasks.md` line is run by asking Ginu
 * (`task_run_request`, Work's own act): Ginu checks the order and either
 * schedules it or says what it is waiting on. Nothing here starts a bound task
 * itself. A loose task has no list to check an order against and goes through
 * `task_run`. Both paths stop at a confirm first — one click never spends
 * money or starts an agent.
 */

import { useState, type ReactNode } from 'react';
import type { AgentRecord } from 'vori-types';
import { pendingAct } from '../../components/pendingAction';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { RunConfirm } from '../../components/RunConfirm';
import { useLive } from '../../store/live';
import { useWired } from '../../store/wired';
import { plainTitle } from './plainTitle';

/** the project and line a record is bound to, or null for a loose task */
export function lineBinding(r: AgentRecord): { project: string; task_line_id: string } | null {
  return r.project_slug && r.task_line_id ? { project: r.project_slug, task_line_id: r.task_line_id } : null;
}

/** whether Run can be offered for this task: the act its path needs is served */
export function useCanRun(r: AgentRecord): boolean {
  const request = useWired({ acts: ['task_run_request'] });
  const direct = useWired({ acts: ['task_run'] });
  return lineBinding(r) ? request.wired : direct.wired;
}

/** the confirm in front of a bound task's run: what will happen, in words */
export function RunRequestConfirm({ open, onClose, title, onConfirm }: {
  open: boolean; onClose: () => void; title: string; onConfirm: () => unknown;
}) {
  const wired = useWired({ acts: ['task_run_request'] });
  return (
    <ConfirmDialog open={open} onClose={onClose} ariaLabel={`run ${title}`}
                   title={<>Run “{title}”?</>} confirmLabel="Run"
                   confirmDisabled={!wired.wired}
                   onConfirm={() => { onConfirm(); onClose(); }}>
      <p className="text-body text-fg-muted">Ginu will check the order and start it. An agent that runs costs money.</p>
    </ConfirmDialog>
  );
}

export function useRunTask(agents: Record<string, AgentRecord>): {
  run: (label: string) => void;
  confirm: ReactNode;
} {
  const toast = useLive((s) => s.toast);
  const [confirmLabel, setConfirmLabel] = useState<string | null>(null);

  /** every run starts here: it only opens the confirm */
  const run = (label: string) => setConfirmLabel(label);

  const request = (label: string) => {
    const r = agents[label];
    const bound = r ? lineBinding(r) : null;
    if (!r || !bound) return;
    const title = r.title || r.label;
    void pendingAct('task_run_request', bound, (ok, why, data) => {
      if (!ok) { toast(why || `Ginu could not be asked about “${title}”.`, true); return; }
      const d = data as { status?: string; dependencies?: string[] | string } | undefined;
      const deps = Array.isArray(d?.dependencies) ? d.dependencies.join('; ') : d?.dependencies;
      toast(d?.status === 'already_sent'
        ? `“${title}” was already sent to Ginu a moment ago.`
        : `Sent to Ginu — it will check the order for “${title}”.${deps ? ` Depends on: ${deps}.` : ''}`);
    });
  };

  const shown = confirmLabel ? agents[confirmLabel] : undefined;
  const bound = shown ? lineBinding(shown) : null;
  const title = plainTitle((shown?.title) || confirmLabel || '');
  const confirm = (
    <>
      <RunRequestConfirm open={confirmLabel !== null && !!bound} onClose={() => setConfirmLabel(null)}
                         title={title} onConfirm={() => confirmLabel && request(confirmLabel)} />
      <RunConfirm
        open={confirmLabel !== null && !bound}
        onClose={() => setConfirmLabel(null)}
        title={title}
        label={confirmLabel ?? ''}
      />
    </>
  );
  return { run, confirm };
}
