/**
 * The run history list (plan §4.1): one raised card on the page sheet, a
 * row per run, newest first, a live run pinned first with an accent edge,
 * starts that never got going folded into one quiet line. Clicking a row
 * opens the run on its own route; there is no second pane.
 */
import { ChevronRight, History } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Divider } from '../../../components/Divider';
import { EmptyState } from '../../../components/EmptyState';
import { Sheet } from '../../../components/Sheet';
import { ICON } from '../../../components/icons';
import { useServerQuery } from '../../../connection/query';
import { useWired } from '../../../store/wired';
import { NotWired } from '../../../components/NotWired';
import {
  foldRuns, foldedLabel, isLive, runHeadline, runHref, startedText, shownState,
  type RunEntryFolded, type WorkflowRunRow,
} from '../runModel';
import { StateMark } from './StateMark';
import { runDetailLine } from './runsText';

export function useWorkflowRuns(slug: string) {
  const wired = useWired({ queries: ['ext.workflow_runs'] });
  const q = useServerQuery<{ runs: WorkflowRunRow[] }>(
    'ext.workflow_runs', { slug, limit: 100 }, { enabled: wired.wired && Boolean(slug) });
  return { wired: wired.wired, ...q };
}

function RunRow({ slug, run, now }: { slug: string; run: WorkflowRunRow; now: number }) {
  const live = isLive(run.status);
  const line = runDetailLine(run);
  return (
    <Link
      to={runHref(slug, run.run_id)}
      data-run={run.run_id}
      data-live={live || undefined}
      className="flex flex-col gap-3xs px-lg py-md hover:bg-hover"
      style={live ? { boxShadow: 'inset 2px 0 var(--accent)' } : undefined}
    >
      <span className="flex flex-wrap items-center gap-x-md gap-y-3xs">
        <StateMark status={shownState(run)} />
        <span className="font-mono text-body text-fg-muted">{runHeadline(run, now)}</span>
      </span>
      {line && <span className="text-body text-fg-muted">{line}</span>}
    </Link>
  );
}

function FoldedRow({ slug, entry, now }: { slug: string; entry: RunEntryFolded; now: number }) {
  const [open, setOpen] = useState(false);
  return (
    <div data-folded>
      <button
        type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className="flex w-full items-start gap-sm px-lg py-md text-left hover:bg-hover"
      >
        <ChevronRight size={ICON.inline} strokeWidth={1.5}
                      className={`mt-3xs shrink-0 text-fg-faint transition-transform duration-micro ${open ? 'rotate-90' : ''}`} />
        <span className="flex min-w-0 flex-col gap-3xs">
          <span className="text-body text-fg-muted">
            {foldedLabel(entry)}
            <span className="font-mono text-body text-fg-faint"> · {startedText(entry.started_at, now)}</span>
          </span>
          {entry.reason && <span className="truncate text-body text-fg-faint">{entry.reason}</span>}
        </span>
      </button>
      {open && (
        <div className="flex flex-col pl-lg">
          {entry.runs.map((r) => <RunRow key={r.run_id} slug={slug} run={r} now={now} />)}
        </div>
      )}
    </div>
  );
}

export function RunsList({ slug }: { slug: string }) {
  const { wired, data, isPending, isError } = useWorkflowRuns(slug);
  const now = Date.now();
  if (!wired) return <NotWired what="extensions · workflows · run history" />;
  if (isPending) return <div className="font-mono text-body text-fg-faint">reading the runs…</div>;
  if (isError || !data) return <div className="font-mono text-body text-fg-faint">could not read the runs</div>;
  const entries = foldRuns(data.runs ?? []);
  if (entries.length === 0) {
    return (
      <EmptyState icon={<History size={ICON.nav} strokeWidth={1.5} />}
                  heading="Nothing has run yet" message="Press Run above to start the first one." />
    );
  }
  return (
    <Sheet level="raised" className="flex min-w-0 flex-col overflow-hidden py-2xs" data-runs-list>
      {entries.map((e, i) => (
        <div key={e.kind === 'run' ? e.run.run_id : `fold:${e.runs[0].run_id}`}>
          {i > 0 && <Divider placement="row" />}
          {e.kind === 'run'
            ? <RunRow slug={slug} run={e.run} now={now} />
            : <FoldedRow slug={slug} entry={e} now={now} />}
        </div>
      ))}
    </Sheet>
  );
}
