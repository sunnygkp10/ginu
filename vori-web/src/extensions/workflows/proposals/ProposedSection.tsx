/**
 * "Proposed by agents" (workflow redesign plan §4.6, task A1): the section
 * above the workflows list. One card per proposal an agent has put forward,
 * each with a Review button that opens the read-only page. Nothing in it can
 * run — a proposal lives outside the workflow store until the user accepts.
 *
 * Renders nothing at all when there is nothing to review, and nothing on a
 * backend that does not serve `ext.workflow_proposals` yet (`useServerQuery`
 * stays disabled then), so the list underneath is never held up by it.
 */
import { useNavigate } from 'react-router-dom';
import { SectionHeader } from '../../../components/Header';
import { Button } from '../../../components/Button';
import { Card } from '../../../components/Card';
import { ago } from '../../../app/format';
import { useServerQuery } from '../../../connection/query';
import type { WorkflowProposalSummary } from 'vori-types';

export const PROPOSAL_PATH = '/extensions/workflows/proposals';

/** "proposed by task "dswf" · 2h ago" — a proposer that is not a task is
 *  named as it came, an unknown one as "an agent". */
export function proposedBy(p: Pick<WorkflowProposalSummary, 'task' | 'by' | 'proposed_at'>): string {
  const who = p.task ? `task "${p.task}"` : p.by ? p.by.replace(/^lane:/, 'task ') : 'an agent';
  const when = ago(p.proposed_at);
  return `proposed by ${who}${when ? ` · ${when}` : ''}`;
}

/** "passes every check" only when both lists are empty, as of this read */
export function checkLine(p: Pick<WorkflowProposalSummary, 'problems' | 'warnings'>): string {
  const problems = p.problems?.length ?? 0;
  const warnings = p.warnings?.length ?? 0;
  if (problems) return `${problems} problem${problems === 1 ? '' : 's'} to fix before it can be accepted`;
  if (warnings) return `${warnings} warning${warnings === 1 ? '' : 's'}`;
  return 'passes every check';
}

export function ProposedSection() {
  const navigate = useNavigate();
  const q = useServerQuery<{ proposals: WorkflowProposalSummary[] }>('ext.workflow_proposals');
  const proposals = q.data?.proposals ?? [];
  if (proposals.length === 0) return null;

  return (
    <section className="flex flex-col gap-md" aria-label="Proposed by agents">
      <SectionHeader>Proposed by agents</SectionHeader>
      <div className="flex flex-col gap-sm">
        {proposals.map((p) => (
          <Card key={p.slug} size="compact" data-proposal={p.slug}
                className="flex items-center gap-md">
            <div className="flex min-w-0 flex-1 flex-col gap-3xs">
              <span className="truncate text-body font-semibold text-fg">{p.name || p.slug}</span>
              <span className="font-mono text-body text-fg-faint">{proposedBy(p)}</span>
              <span className="font-mono text-body text-fg-muted">
                {p.steps} step{p.steps === 1 ? '' : 's'} · {checkLine(p)}
              </span>
            </div>
            <Button variant="secondary" size="compact"
                    onClick={() => navigate(`${PROPOSAL_PATH}/${encodeURIComponent(p.slug)}`)}>
              Review
            </Button>
          </Card>
        ))}
      </div>
    </section>
  );
}
