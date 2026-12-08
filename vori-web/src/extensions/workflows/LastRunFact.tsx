/**
 * The card row's "last run status and relative time" fact (task 68's own
 * spec). A live run (running/waiting/checkpoint) is read straight off
 * `ext_activity.runs` — no query needed. Otherwise this asks the shared
 * `ext.runs` (task 38/41) for the one most recent run, the same query
 * `RunHistory` uses, just capped at `limit: 1`.
 *
 * `ext.runs`' summary row carries two separate terminal-word fields
 * (`vori/extensions/runs.py`): `outcome`, a trigger fire's five words
 * (`filed|spawned|started|answered|suppressed|error`), and `terminal`, a
 * workflow run's own three (`done|failed|cancelled`,
 * `runs.WORKFLOW_TERMINALS`) — a workflow run never calls `finish_run`, so
 * `outcome` never carries anything for the `kind: 'workflow'` query this
 * component makes. `terminal` is what distinguishes a failed run from a
 * finished one on the card the user actually looks at, so a failed run
 * renders in the same error color the run-detail page already uses for its
 * own failure states.
 *
 * A run finished before this field existed has `finished: true` and no
 * `terminal` — that reads as the old, honest "finished" rather than
 * guessing a word the record doesn't carry.
 */
import { useServerQuery } from '../../connection/query';
import { ago, stampMs } from '../../app/format';
import { runStatusLabel, sideBySide } from './format';
import type { WorkflowRunActivity } from './types';

interface RunSummaryLite {
  started_at?: string | number | null;
  terminal?: string | null;
  finished: boolean;
}

const TERMINAL_COLOR: Record<string, string> = {
  done: 'var(--ok)',
  failed: 'var(--error)',
  cancelled: 'var(--fg-faint)',
};

function agoStamp(at?: string | number | null): string {
  const ms = stampMs(at);
  return ms === null ? '' : ago(ms / 1000);
}

export function LastRunFact({ slug, live }: { slug: string; live?: WorkflowRunActivity }) {
  const q = useServerQuery<{ runs: RunSummaryLite[] }>(
    'ext.runs', { kind: 'workflow', slug, limit: 1 }, { enabled: !live },
  );

  if (live) {
    const t = ago(live.updated_at || live.started_at);
    const side = sideBySide(live);
    return <>{runStatusLabel(live.status)}{side > 1 && ` · ${side} side by side`}{t && ` · ${t}`}</>;
  }
  if (!q.isSuccess) return <>—</>;
  const run = q.data.runs[0];
  // No run on record is a statement, not a date: never a 1970 stamp.
  if (!run) return <>never run</>;
  const t = agoStamp(run.started_at);
  if (!run.terminal) {
    const label = run.finished ? 'finished' : 'running…';
    return <>last run {label}{t && ` · ${t}`}</>;
  }
  return (
    <>
      last run{' '}
      <span style={{ color: TERMINAL_COLOR[run.terminal] ?? 'var(--fg-muted)' }}>
        {runStatusLabel(run.terminal)}
      </span>
      {t && ` · ${t}`}
    </>
  );
}
