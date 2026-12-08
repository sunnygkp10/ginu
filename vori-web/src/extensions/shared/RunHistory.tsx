import { Presence } from '../../components/Presence';
/**
 * The shared run-history page (extshell brief; implementation task 41
 * `runhistory`). A genuinely shared component: Triggers mounts it at
 * `/extensions/triggers/:slug/runs` (task 40's detail modal links here —
 * "four fields and a status don't earn a page", a run log does); task 68
 * mounts the SAME component under Workflows at its own route rather than
 * building a second run-history screen. Nothing here reads `kind` as
 * `=== 'trigger'` anywhere — it only ever names the pair `ext.runs`/
 * `ext.run` (task 38) key on.
 *
 * A trigger's fire is the shared run-record format's degenerate one-step
 * shape: `run_started` → exactly one `step_ok`/`step_error` (the
 * condition) → `run_finished`. `EventLine` renders every event kind
 * generically, so a workflow's many-step run (task 65) needs no change
 * here — only more `step_*` events between the same two bookends.
 *
 * A hook's fire (task 42) is that same shape with three more fields on the
 * terminal event: `verdict`, `waited_ms`, and — for the `change` verdict —
 * the before/after diff of what it rewrote (task 44). That diff is the
 * third of the four gates that make rewriting a tool call acceptable at
 * all, so it is rendered here rather than left in the log: said aloud once
 * when it happens, readable here afterwards. All three are optional; an
 * older backend sends none of them and the run still renders.
 */
import { History } from 'lucide-react';
import { useState } from 'react';
import { useServerQuery } from '../../connection/query';
import { NotWired } from '../../components/NotWired';
import { useWired } from '../../store/wired';
import { EmptyState } from '../../components/EmptyState';
import { Card } from '../../components/Card';
import { stampMs } from '../../app/format';
import { ROW_RULE } from '../../components/Divider';

/** One field a hook's `change` verdict rewrote, already rendered and
 *  capped by the backend (`vori/hooks.py`) — never raw values, and never
 *  long enough to need its own scroll. */
interface ChangeRow {
  field: string;
  before: string;
  after: string;
}

interface RunSummary {
  run_id: string;
  started_at?: string | number | null;
  by?: string | null;
  condition_ok: boolean | null;
  outcome?: string | null;
  /** A workflow run's end state (done/failed/cancelled/needs-human); unset
   *  for triggers and hooks, whose field is `outcome`. */
  terminal?: string | null;
  ref?: string | null;
  backoff_s?: number | null;
  finished: boolean;
  // Hook runs only (task 42, task 44). Optional on purpose: an older
  // backend does not send them and the row must render without.
  verdict?: string | null;
  waited_ms?: number | null;
  change?: ChangeRow[] | null;
}

interface RunEvent {
  /** Triggers/hooks name the event `event`; the workflow runner's log
   *  names the same value `ev`. */
  event?: string;
  ev?: string;
  step?: string;
  error?: string;
  terminal?: string;
  message?: string;
  ts: string | number;
  by?: string;
  condition_detail?: string;
  condition_ms?: number;
  stdout_head?: string;
  outcome?: string;
  ref?: string;
  backoff_s?: number;
  truncated?: boolean;
  verdict?: string;
  waited_ms?: number;
  change?: ChangeRow[];
  [k: string]: unknown;
}

interface RunDetail {
  kind: string;
  slug: string;
  run_id: string;
  events: RunEvent[];
}

const OUTCOME_COLOR: Record<string, string> = {
  filed: 'var(--ok)',
  spawned: 'var(--ok)',
  started: 'var(--ok)',
  suppressed: 'var(--fg-faint)',
  error: 'var(--error)',
};

function relTime(at?: string | number | null): string {
  const t = stampMs(at);
  if (t === null) return '';
  const s = Math.max(0, Math.floor((Date.now() - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/** A workflow's `terminal` in the words the user sees. */
const TERMINAL_WORD: Record<string, string> = {
  done: 'done',
  failed: 'failed',
  cancelled: 'stopped',
  'needs-human': 'needs you',
};
const TERMINAL_COLOR: Record<string, string> = {
  done: 'var(--ok)',
  failed: 'var(--error)',
  'needs-human': 'var(--speaking)',
};

function OutcomeBadge({ outcome, terminal, finished }: {
  outcome?: string | null; terminal?: string | null; finished?: boolean;
}) {
  // A workflow ends with `terminal`, a trigger or hook with `outcome`.
  // With neither, only an unfinished run is "running"; a finished one with
  // no end record says so rather than claim it is still going.
  const word = outcome ?? (terminal ? (TERMINAL_WORD[terminal] ?? terminal)
    : finished === false || finished === undefined ? 'running…' : 'ended');
  const color = outcome ? (OUTCOME_COLOR[outcome] ?? 'var(--fg-muted)')
    : terminal ? (TERMINAL_COLOR[terminal] ?? 'var(--fg-muted)') : 'var(--fg-faint)';
  return (
    <span className="font-mono text-label" style={{ color }}>
      {word}
    </span>
  );
}

function RunRow({ run, kind, selected, onSelect }: {
  run: RunSummary; kind: string; selected: boolean; onSelect: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-current={selected}
      className={`flex w-full flex-col gap-2xs ${ROW_RULE.below} px-md py-sm text-left transition last:after:hidden ${selected ? 'vori-selection' : 'hover:bg-hover-soft'}`}
    >
      <div className="flex items-center gap-sm">
        <OutcomeBadge outcome={run.outcome} terminal={run.terminal} finished={run.finished} />
        <span className="ml-auto font-mono text-label text-fg-faint">{relTime(run.started_at)}</span>
      </div>
      <div className="flex flex-wrap items-center gap-sm text-body">
        {kind !== 'workflow' && run.condition_ok === false && <span style={{ color: 'var(--error)' }}>condition failed</span>}
        {kind !== 'workflow' && run.condition_ok === true && <span className="text-fg-muted">condition passed</span>}
        {run.by && <span className="font-mono text-label text-fg-faint">by {run.by}</span>}
      </div>
      {typeof run.backoff_s === 'number' && run.backoff_s > 0 && (
        <span className="font-mono text-label" style={{ color: 'var(--accent-text)' }}>
          backing off {Math.round(run.backoff_s)}s
        </span>
      )}
      {(run.change?.length ?? 0) > 0 && (
        // Findable from the list, not only after you open the right run —
        // "did anything rewrite one of my commands this week?" should be
        // answerable by scrolling.
        <span className="font-mono text-label" style={{ color: 'var(--accent-text)' }}>
          rewrote {run.change?.map((c) => c.field).join(', ')}
        </span>
      )}
    </button>
  );
}

/** One event, rendered sensibly for its own kind — the trigger-fire
 *  degenerate shape (condition result, outcome, back-off if any) plus the
 *  generic fallback a future step kind falls back to unstyled rather than
 *  vanishing. */
function EventLine({ ev: raw }: { ev: RunEvent }) {
  const ev = { ...raw, event: raw.event ?? raw.ev };
  const time = relTime(ev.ts);
  if (ev.event === 'run_started') {
    return (
      <div className="flex flex-col gap-3xs border-l-2 border-line pl-md">
        <span className="text-body text-fg">started{ev.by ? ` — by ${ev.by}` : ''}</span>
        <span className="font-mono text-label text-fg-faint">{time}</span>
      </div>
    );
  }
  if (ev.step && (ev.event === 'step_ok' || ev.event === 'step_error')) {
    // A workflow step (the runner's log carries the step id): name it and,
    // on failure, say why — not the trigger's "condition" wording.
    const ok = ev.event === 'step_ok';
    return (
      <div className="flex flex-col gap-2xs border-l-2 pl-md"
           style={{ borderColor: ok ? 'var(--line)' : 'var(--error)' }}>
        <span className="text-body" style={{ color: ok ? 'var(--fg)' : 'var(--error)' }}>
          step {ev.step} {ok ? 'done' : 'failed'}{time ? ` · ${time}` : ''}
        </span>
        {!ok && ev.error && (
          <span className="whitespace-pre-wrap break-words text-body text-fg-faint">{ev.error}</span>
        )}
      </div>
    );
  }
  if (ev.event === 'step_ok' || ev.event === 'step_error') {
    const ok = ev.event === 'step_ok';
    return (
      <div className="flex flex-col gap-2xs border-l-2 pl-md"
           style={{ borderColor: ok ? 'var(--line)' : 'var(--error)' }}>
        <span className="text-body" style={{ color: ok ? 'var(--fg)' : 'var(--error)' }}>
          condition {ok ? 'passed' : 'failed'}
          {typeof ev.condition_ms === 'number' ? ` — ${Math.round(ev.condition_ms)}ms` : ''}
        </span>
        {ev.condition_detail && (
          <span className="whitespace-pre-wrap break-words font-mono text-label text-fg-faint">
            {ev.condition_detail}
          </span>
        )}
        <Presence>{ev.stdout_head && (
          <pre className="whitespace-pre-wrap break-words rounded-sm border border-edge bg-sunken p-sm font-mono text-label text-fg-muted">
            {ev.stdout_head}{ev.truncated ? '…' : ''}
          </pre>
        )}</Presence>
        <span className="font-mono text-label text-fg-faint">{time}</span>
      </div>
    );
  }
  if (ev.event === 'run_finished') {
    const changes = ev.change ?? [];
    return (
      <div className="flex flex-col gap-2xs border-l-2 border-line pl-md">
        <div className="flex items-center gap-sm">
          <span className="text-body text-fg">finished —</span>
          <OutcomeBadge outcome={ev.outcome} terminal={ev.terminal} finished />
          {ev.verdict && (
            <span className="font-mono text-label"
                  style={{ color: ev.verdict === 'block' ? 'var(--error)' : 'var(--fg-muted)' }}>
              {ev.verdict}
              {typeof ev.waited_ms === 'number' ? ` · held ${Math.round(ev.waited_ms)}ms` : ''}
            </span>
          )}
        </div>
        <Presence>{changes.length > 0 && (
          // A hook rewrote the call. Saying it out loud when it happened is
          // the gate that matters; this is the copy you can come back to,
          // and it is why the diff is stored at all.
          <div className={`flex flex-col gap-2xs pl-sm ${ROW_RULE.start}`}>
            <span className="text-label text-fg-muted">rewrote before it ran</span>
            {changes.map((c) => (
              <div key={c.field} className="flex flex-col gap-3xs">
                <span className="font-mono text-label text-fg-faint">{c.field}</span>
                <span className="whitespace-pre-wrap break-words font-mono text-label"
                      style={{ color: 'var(--fg-muted)' }}>{c.before}</span>
                <span className="whitespace-pre-wrap break-words font-mono text-label text-fg">
                  {c.after}
                </span>
              </div>
            ))}
          </div>
        )}</Presence>
        {ev.message && <span className="whitespace-pre-wrap break-words text-body text-fg-muted">{ev.message}</span>}
        {ev.ref && <span className="font-mono text-label text-fg-faint">{ev.ref}</span>}
        {typeof ev.backoff_s === 'number' && ev.backoff_s > 0 && (
          <span className="font-mono text-label" style={{ color: 'var(--accent-text)' }}>
            backing off {Math.round(ev.backoff_s)}s before the next try
          </span>
        )}
        <span className="font-mono text-label text-fg-faint">{time}</span>
      </div>
    );
  }
  // a future step kind (a workflow's `agent`/`skill`/`checkpoint`, …):
  // rendered plainly rather than dropped, so an unstyled event is still
  // legible instead of silently missing
  return (
    <div className="flex flex-col gap-3xs border-l-2 border-line pl-md">
      <span className="text-body text-fg-muted">{ev.event}{ev.step ? ` — ${ev.step}` : ''}</span>
      <span className="font-mono text-label text-fg-faint">{time}</span>
    </div>
  );
}

export function RunHistory({ kind, slug }: { kind: string; slug: string }) {
  const wired = useWired({ queries: ['ext.runs', 'ext.run'] });
  const [selected, setSelected] = useState<string | null>(null);

  const runsQ = useServerQuery<{ runs: RunSummary[] }>(
    'ext.runs', { kind, slug, limit: 50 }, { enabled: wired.wired && Boolean(slug) });
  const runs = runsQ.data?.runs ?? [];
  const activeId = selected ?? runs[0]?.run_id ?? null;

  const runQ = useServerQuery<RunDetail>(
    'ext.run', { kind, slug, run_id: activeId ?? '' },
    { enabled: wired.wired && Boolean(activeId) });

  if (!wired.wired) return <NotWired what={`extensions · ${kind} · run history`} />;

  if (runsQ.isSuccess && runs.length === 0) {
    return (
      <EmptyState
        icon={<History size={28} strokeWidth={1.5} />}
        message="nothing has run yet — its next fire will show up here"
        sayItHint="run it now"
      />
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-lg md:flex-row">
      <div className="vori-list-enter flex w-full flex-col overflow-y-auto rounded-md border border-edge md:w-72 md:shrink-0">
        {runs.map((r) => (
          <RunRow key={r.run_id} run={r} kind={kind} selected={r.run_id === activeId}
                  onSelect={() => setSelected(r.run_id)} />
        ))}
      </div>
      <Card className="flex min-w-0 flex-1 flex-col gap-md overflow-y-auto">
        {runQ.data ? (
          runQ.data.events.map((ev, i) => <EventLine key={`${ev.event ?? ev.ev}-${ev.ts}-${i}`} ev={ev} />)
        ) : (
          <span className="text-body text-fg-faint">select a run</span>
        )}
      </Card>
    </div>
  );
}
