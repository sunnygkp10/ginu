/**
 * `/extensions/workflows` (`workflowlist`, task 68) — cards on task 7's
 * shared kit (`ExtensionList`/`ExtensionRow`), replacing task 8's
 * `NotWired` stub the same way Triggers (task 40) and Integrations
 * (task 28) replaced theirs. A card opens the canvas
 * (`/extensions/workflows/:slug`, task 69 `workflowcanvas`), and the run
 * history — `WorkflowRunsScreen`, this task's other page, mounting task
 * 41's shared `RunHistory` rather than a second one — is one click on
 * from there rather than the card's own destination.
 *
 * Definition rows come off `extensions.workflows`; runtime rows — a live
 * run's status, cursor, message — come off the separate, higher-volatility
 * `ext_activity.runs` (design §2.9), joined here by slug via
 * `format.ts`'s `activityBySlug` rather than merged upstream, the same
 * split Triggers' own list draws for its `ext_activity.triggers`.
 */
import { Page } from '../../components/Page';
import { Workflow } from 'lucide-react';
import { useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { NotWired } from '../../components/NotWired';
import { useWired } from '../../store/wired';
import { useExtActivity, useExtensions } from '../../store/slices';
import { ExtensionList } from '../shared/ExtensionList';
import { ExtensionRow } from '../shared/ExtensionRow';
import { EmptyState } from '../../components/EmptyState';
import { INTENT } from '../../screens/extensions/intent';
import { LastRunFact } from './LastRunFact';
import { activityBySlug, liveStripText, sortWorkflows, triggerSummary } from './format';
import type { WorkflowExtensionRow, WorkflowRunActivity } from './types';
import { ICON } from '../../components/icons'
import { ProposedSection } from './proposals/ProposedSection';
import { SayIt } from '../shared/SayIt';

function LiveStrip({ activity }: { activity: WorkflowRunActivity[] }) {
  const text = liveStripText(activity);
  if (!text) return null;
  return (
    <div className="rounded-sm border border-line bg-raised px-lg py-sm font-mono text-body text-fg-muted">
      {text}
    </div>
  );
}

export function WorkflowsList() {
  const wired = useWired({ slices: ['extensions', 'ext_activity'] });
  const rows = useExtensions((s) => s.data.workflows) as WorkflowExtensionRow[];
  const activityRows = useExtActivity((s) => s.data.runs) as unknown as WorkflowRunActivity[];
  const navigate = useNavigate();

  const bySlug = useMemo(() => activityBySlug(activityRows), [activityRows]);
  const sorted = useMemo(() => sortWorkflows(rows, bySlug), [rows, bySlug]);

  return (
    <Page scroll header={{ info: <InfoIcon surface="extensions-workflows" />, description: <SayIt say={INTENT.workflows.say} /> }}>

      {!wired.wired ? (
        <NotWired what="extensions · workflows (vault definitions index)" />
      ) : (
        <>
          <LiveStrip activity={activityRows} />

          <ProposedSection />

          <ExtensionList
            isEmpty={rows.length === 0}
            emptyState={
              <EmptyState
                icon={<Workflow size={ICON.nav} strokeWidth={1.5} />}
                message="no workflows yet — a workflow strings steps into one resumable job"
                sayItHint={INTENT.workflows.say}
              />
            }
          >
            {sorted.map((row) => {
              const live = bySlug.get(row.slug);
              return (
                <ExtensionRow
                  key={row.slug}
                  name={row.name}
                  useWhen={row.use_when}
                  products={row.products}
                  modified={row.modified}
                  updateAvailable={row.update_available}
                  locked={row.system}
                  enabled={row.enabled}
                  onClick={() => navigate(`/extensions/workflows/${row.slug}`)}
                  badges={
                    <span className="flex flex-wrap items-center gap-xs font-mono text-label text-fg-faint">
                      {triggerSummary(row.trigger)}
                      <span aria-hidden>·</span>
                      {row.step_count} step{row.step_count === 1 ? '' : 's'}
                      <span aria-hidden>·</span>
                      <LastRunFact slug={row.slug} live={live} />
                    </span>
                  }
                />
              );
            })}
          </ExtensionList>
        </>
      )}
    </Page>
  );
}
