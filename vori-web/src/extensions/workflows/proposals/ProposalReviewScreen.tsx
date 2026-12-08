/**
 * `/extensions/workflows/proposals/:slug` (workflow redesign plan §4.6, task
 * A2) — the workflow page in a read-only state. The canvas and the outline
 * work; there is no on/off switch and no Run, and a banner where the status
 * strip would be says what this is and offers the only two exits.
 *
 * Accept carries the `hash` this screen read (G10): if the agent replaced the
 * proposal meanwhile the server refuses with "this proposal changed, review
 * it again", the query refetches, and the reviewer reads what is there now
 * before accepting again. Accept lands on the new workflow's page, which is
 * switched off. Reject takes an optional one-line reason that goes back to
 * the task's news.
 */
import { Page } from '../../../components/Page';
import { Workflow as WorkflowIcon } from 'lucide-react';
import { useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Breadcrumb } from '../../../app/crumbs';
import { Button } from '../../../components/Button';
import { Card } from '../../../components/Card';
import { Dialog } from '../../../components/Dialog';
import { EmptyState } from '../../../components/EmptyState';
import { InlineAlert } from '../../../components/InlineAlert';
import { NotWired } from '../../../components/NotWired';
import { Sheet } from '../../../components/Sheet';
import { TextField } from '../../../components/Field';
import { ICON } from '../../../components/icons';
import { InfoIcon } from '../../../infopanel/InfoIcon';
import { useServerQuery } from '../../../connection/query';
import { useWired } from '../../../store/wired';
import { stampMs } from '../../../app/format';
import { callWorkflowVerb } from '../workflowVerb';
import { WorkflowCanvas } from '../WorkflowCanvas';
import { layoutWorkflow } from '../layout';
import type { WorkflowDefinition } from '../graph';
import type { WorkflowProposal } from 'vori-types';
import { ProposalOutline } from './ProposalOutline';
import { checkLine } from './ProposedSection';

const NO_PROBLEMS: ReadonlySet<string> = new Set();

/** "15 Nov 03:10" */
export function proposedOn(seconds: number): string {
  const ms = stampMs(seconds);
  if (ms === null) return '';
  const d = new Date(ms);
  const date = d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
  const time = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false });
  return `${date} ${time}`;
}

/** "agents standard, verify · project attention-panel-…" */
export function usesLine(uses: WorkflowProposal['uses'] | undefined): string {
  const parts = Object.entries(uses ?? {})
    .filter(([, names]) => names && names.length > 0)
    .map(([kind, names]) => `${kind}${(names?.length ?? 0) > 1 ? 's' : ''} ${(names ?? []).join(', ')}`);
  return parts.join(' · ');
}

export function ProposalReviewScreen() {
  const { slug = '' } = useParams();
  const navigate = useNavigate();
  const wired = useWired({ slices: ['extensions'], queries: ['ext.workflow_proposal'] });
  const q = useServerQuery<WorkflowProposal>(
    'ext.workflow_proposal', { slug }, { enabled: wired.wired && Boolean(slug) });
  const p = q.data;
  const def = p?.definition as WorkflowDefinition | undefined;
  const layout = useMemo(() => layoutWorkflow(def), [def]);
  const [selected, setSelected] = useState<string | null>(null);
  const selectedStep = layout.nodes.find((n) => n.id === selected)?.step ?? null;
  const [why, setWhy] = useState('');
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState('');
  const [rejectWhy, setRejectWhy] = useState('');

  if (!wired.wired) return <NotWired what="extensions · workflows · proposals" />;
  if (!p) {
    return (
      <Page natural>
        <Breadcrumb />
        {q.isPending ? (
          <div className="p-lg font-mono text-body text-fg-faint">reading the proposal…</div>
        ) : (
          <EmptyState
            icon={<WorkflowIcon size={ICON.nav} strokeWidth={1.5} />}
            message="this proposal is gone — it was accepted, rejected or withdrawn"
          />
        )}
      </Page>
    );
  }

  const uses = usesLine(p.uses);
  const blocked = (p.problems?.length ?? 0) > 0;

  const accept = async () => {
    setWhy('');
    const r = await callWorkflowVerb('proposal-accept', { slug, hash: p.hash });
    if (r.ok) { navigate(`/extensions/workflows/${slug}`); return; }
    setWhy(r.message);
    void q.refetch();
  };

  const reject = async () => {
    setRejectWhy('');
    const r = await callWorkflowVerb('proposal-reject', { slug, reason: reason.trim() || undefined });
    if (r.ok) { setRejecting(false); navigate('/extensions/workflows'); return; }
    setRejectWhy(r.message);
  };

  return (
    <Page>
      <div className="flex items-center gap-md">
        <Breadcrumb />
        <InfoIcon surface="extensions-workflows" />
      </div>

      <header className="flex flex-col gap-xs">
        <h1 className="text-title font-semibold text-fg">{p.name || p.slug}</h1>
        <span className="font-mono text-body text-fg-faint">
          {p.steps} step{p.steps === 1 ? '' : 's'} · {checkLine(p)}
        </span>
      </header>

      <Card dense data-proposal-banner className="flex flex-col gap-sm">
        <p className="text-body text-fg">
          Proposed by {p.task ? <>the task &ldquo;{p.task}&rdquo;</> : 'an agent'}
          {proposedOn(p.proposed_at) && <> on {proposedOn(p.proposed_at)}</>}. Nothing here can run yet.
          Accepting adds it to your workflows, switched off.
        </p>
        {uses && <p className="font-mono text-body text-fg-muted">Uses: {uses}</p>}
        {(p.problems ?? []).map((m) => <InlineAlert key={m} tone="error" bare>{m}</InlineAlert>)}
        {(p.warnings ?? []).map((m) => <InlineAlert key={m} tone="warning" bare>{m}</InlineAlert>)}
        {why && <InlineAlert tone="error" bare>{why}</InlineAlert>}
        <div className="flex items-center justify-end gap-md">
          <Button variant="danger" size="compact" onClick={() => { setRejectWhy(''); setRejecting(true); }}>
            Reject
          </Button>
          <Button variant="primary" size="compact" onClick={accept} disabled={blocked}>
            Accept
          </Button>
        </div>
      </Card>

      <div className="flex min-h-0 flex-1 flex-col gap-lg lg:flex-row">
        <Sheet level="well" className="min-h-64 flex-1 overflow-auto">
          {layout.nodes.length === 0 ? (
            <EmptyState
              icon={<WorkflowIcon size={ICON.nav} strokeWidth={1.5} />}
              message="this proposal has no steps"
            />
          ) : (
            <WorkflowCanvas
              layout={layout} selected={selected} problemStepIds={NO_PROBLEMS}
              onSelect={(id) => setSelected((was) => (was === id ? null : id))}
            />
          )}
        </Sheet>
        <ProposalOutline def={def ?? {}} step={selectedStep} selected={selected}
                         onSelect={(id) => setSelected((was) => (was === id ? null : id))} />
      </div>

      <Dialog
        open={rejecting} onClose={() => setRejecting(false)} size="sm" title="Reject this proposal?"
        footer={(
          <>
            <Button variant="ghost" onClick={() => setRejecting(false)}>Keep it</Button>
            <Button variant="danger" onClick={reject}>Reject</Button>
          </>
        )}
      >
        <TextField
          label="Reason (optional)" hint={`Sent back to ${p.task ? `the task "${p.task}"` : 'the agent'}.`}
          value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200}
          error={rejectWhy || undefined}
        />
      </Dialog>
    </Page>
  );
}
