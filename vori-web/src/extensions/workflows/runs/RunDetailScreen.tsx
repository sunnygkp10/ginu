/**
 * `/extensions/workflows/:slug/runs/:runId` — one run (plan §4.2). The
 * header says what happened in a line; the body is the step timeline.
 * Everything comes from `ext.workflow_run`; a live run refetches when the
 * `ext_activity` slice moves (the same invalidation every `ext.` query
 * rides), and its open row carries a running timer.
 */
import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import type { WorkflowRunDetail } from 'vori-types';
import { Breadcrumb } from '../../../app/crumbs';
import { InfoIcon } from '../../../infopanel/InfoIcon';
import { PageHeader } from '../../../components/Header';
import { NotWired } from '../../../components/NotWired';
import { Page } from '../../../components/Page';
import { Segmented } from '../../../components/Segmented';
import { useServerQuery } from '../../../connection/query';
import { useExtensions } from '../../../store/slices';
import { useWired } from '../../../store/wired';
import {
  absoluteText, durationText, isLive, shownState,
} from '../runModel';
import { StateMark } from './StateMark';
import { RunGraph } from './RunGraph';
import { Timeline } from './Timeline';
import { useNow } from './useNow';

export function runSubline(run: WorkflowRunDetail): string {
  const parts = [`${run.steps_done} of ${run.steps_total} steps`];
  if ((run.reopened ?? 0) > 0) parts.push(`resumed ×${run.reopened}`);
  parts.push(run.older_version ? 'Ran an older version' : 'ran the current version');
  return parts.join(' · ');
}

export function RunHeadline({ run, now }: { run: WorkflowRunDetail; now: number }) {
  const live = isLive(run.status);
  const took = live && run.started_at
    ? durationText(Math.max(0, now / 1000 - run.started_at))
    : durationText(run.duration_s);
  const parts = [`started ${absoluteText(run.started_at, now)}`];
  if (run.by) parts[0] += ` by ${run.by}`;
  if (took) parts.push(live ? `${took} so far` : `took ${took}`);
  return (
    <span className="flex flex-wrap items-center gap-x-md gap-y-3xs">
      <StateMark status={shownState(run)} />
      <span className="text-body text-fg-muted">{parts.join(' · ')}</span>
    </span>
  );
}

export function RunDetailScreen() {
  const { slug = '', runId: raw = '' } = useParams();
  const runId = decodeURIComponent(raw);
  const wired = useWired({ slices: ['extensions'], queries: ['ext.workflow_run'] });
  const row = useExtensions((s) => s.data.workflows?.find((r) => r.slug === slug));
  const q = useServerQuery<WorkflowRunDetail>(
    'ext.workflow_run', { slug, run_id: runId }, { enabled: wired.wired && Boolean(slug && runId) });
  const run = q.data;
  const live = Boolean(run && isLive(run.status));
  const now = useNow(live);
  const [view, setView] = useState<'Timeline' | 'Graph'>('Timeline');
  const [selected, setSelected] = useState<string | null>(null);

  if (!wired.wired) return <NotWired what="extensions · workflows · run" />;

  return (
    <Page>
      <div className="flex items-center gap-md"><Breadcrumb /><InfoIcon surface="extensions-workflow-runs" /></div>
      <PageHeader
        actions={run ? <Segmented options={['Timeline', 'Graph'] as const} value={view} onChange={setView} /> : undefined}
        description={run ? (
          <span className="flex flex-wrap items-center gap-x-md gap-y-3xs">
            <span className="text-body text-fg-muted">{runSubline(run)}</span>
            {live && (
              <Link to={`/extensions/workflows/${slug}`} className="text-body text-accent-text hover:underline">
                Open workflow
              </Link>
            )}
          </span>
        ) : undefined}
      >
        {row?.name || slug}
      </PageHeader>
      {q.isPending ? (
        <div className="font-mono text-body text-fg-faint">reading the run…</div>
      ) : q.isError || !run ? (
        <div className="font-mono text-body text-fg-faint">could not read this run</div>
      ) : (
        <>
          <RunHeadline run={run} now={now} />
          {view === 'Graph'
            ? <RunGraph definition={run.definition ?? {}} rows={run.timeline ?? []} now={now}
                        selected={selected} onSelect={(id) => setSelected((was) => (was === id ? null : id))} />
            : <Timeline rows={run.timeline ?? []} now={now} focusStep={selected} />}
        </>
      )}
    </Page>
  );
}
