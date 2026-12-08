import { Page } from '../../components/Page';
import { PendingButton } from '../../components/PendingButton';
import { LoadingLine } from '../../components/Loaders';
import { EmptyLine } from '../../components/EmptyState';
/**
 * Agents (routing brief, block 10i): everything is a REAL
 * route, so back/forward and deep links just work with no custom
 * machinery — agent detail is `/agents/:label`, the tab is
 * `?tab=archive` (a tab filters one collection; a path segment would
 * collide with `:label`), the archive page is `&page=N` and an open run
 * log is `&log=<run-id>`. Live shows ONLY currently-running agents —
 * no historical rows under any condition; history is the archive's job.
 * Cards keep the export grammar: terminals on sunken black, density
 * 1–4, type-to-agent footer; the detail view's side strip lists live
 * agents only.
 */

import { Maximize2, Minimize2 } from 'lucide-react';
import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { Divider, ROW_RULE } from '../../components/Divider';
import { Sheet } from '../../components/Sheet';
import { useAction } from '../../keys/useAction';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import type { AgentRecord } from 'vori-types';
import { Breadcrumb } from '../../app/crumbs';
import { useIsDesktop } from '../../app/useBreakpoint';
import { connection } from '../../connection/connection';
import { CloseButton } from '../../components/CloseButton';
import { PaneHeader } from '../../components/Header';
import { NotWired } from '../../components/NotWired';
import { Segmented } from '../../components/Segmented';
import { SurfaceSkeleton } from '../../components/SurfaceSkeleton';
import { Tooltip } from '../../components/Tooltip';
import { StatusIcon, StatusMark } from '../../components/StatusPill';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { PaneSwipe } from '../../components/PaneSwipe';
import { SplitPanels } from '../../components/SplitPanels';
import { AgentPanel, agentTitle } from './AgentPanel';
import { useReceived } from '../../store/slices';
import { useLiveAgents, useScoped } from '../../store/projections';
import { useAgentRecord } from '../../store/useAgentRecord';
import { Spinner } from '../../components/Loaders';
import { useView } from '../../store/view';
import { useWired } from '../../store/wired';
import { ICON } from '../../components/icons'

/** tasks.LIVE_STATES — unfinished AND expected to have a process, not
 *  tasks.OPEN_STATES (which also counts `queued`, which has neither). */
export const RUNNING = new Set(['spawned', 'running', 'blocked']);

const PAGE_SIZE = 20;

/** Below this a card stops being a terminal you can read and becomes a
 *  coloured sliver. It sets the column ceiling: the control offers one
 *  segment per column that would still be legible, so a laptop tops out at
 *  two or three and a wide monitor reaches six. */
const MIN_CARD_WIDTH = 340;
const MAX_COLS = 6;

/** The width of a real element, watched — not the window's. The attention
 *  panel opening takes a third of the pane away without the window changing
 *  size at all, and the control has to follow that. */
function useMeasuredWidth<T extends HTMLElement>(): [React.RefObject<T>, number] {
  const ref = useRef<T>(null as unknown as T);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(el.clientWidth));
    ro.observe(el);
    setWidth(el.clientWidth);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

function CardHeader({ rec, focused }: { rec: AgentRecord; focused?: boolean }) {
  const navigate = useNavigate();
  return (
    <button
      className="group flex w-full items-center gap-md px-lg py-sm text-left transition hover:bg-hover"
      onClick={() => navigate(focused ? '/agents' : `/agents/${rec.label}`)}
    >
      {/* a phone stacks the label over the task so neither wraps a word per line;
          from md they sit on one line as before */}
      <span className="flex min-w-0 flex-col md:flex-row md:items-center md:gap-md">
        <span className="min-w-0 truncate text-body font-semibold text-fg md:shrink-0">{agentTitle(rec)}</span>
        {agentTitle(rec) !== rec.label && (
          <span className="min-w-0 truncate font-mono text-body text-fg-faint">{rec.label}</span>
        )}
      </span>
      <span className="ml-auto flex shrink-0 items-center gap-md">
        <StatusMark status={rec.status} reason={rec.status === 'blocked' ? rec.question : undefined} />
        <span className="font-mono text-body text-fg-faint">
          {focused ? 'esc returns' : ''}
        </span>
        {/* The whole header has always been the click target, which is fine
            once you know — and invisible until then. The icon is the part
            that SAYS so. Not a nested button (invalid inside one, and it
            would do exactly what the header already does): a cue sitting in
            the target it describes. Its own tooltip (not the whole header's,
            which would shadow StatusMark's tooltip above). */}
        <Tooltip content={focused ? 'collapse — esc also returns' : 'open this agent full size'}>
          <span className="flex h-[26px] w-[26px] items-center justify-center rounded-sm text-fg-faint transition group-hover:bg-hover-soft group-hover:text-fg">
            {focused
              ? <Minimize2 size={ICON.inline} strokeWidth={1.5} />
              : <Maximize2 size={ICON.inline} strokeWidth={1.5} />}
          </span>
        </Tooltip>
      </span>
    </button>
  );
}

export function AgentCard({ rec, focused, termPrio = 'focus' }: {
  rec: AgentRecord; focused: boolean;
  /** see AgentPanel; a swipe deck sets it per pane */
  termPrio?: 'focus' | 'prefetch' | null;
}) {
  return (
    <Sheet level="raised" className="vori-content-enter flex h-full min-h-0 min-w-0 flex-col overflow-hidden">
      <CardHeader rec={rec} focused={focused} />
      <Divider placement="row" />
      {/* Every card takes the height its grid cell gives it — no fixed strip
          any more, so the wall always fills the pane. xterm's fit addon
          sizes to the box, which makes `rows` only the pre-fit guess. The
          body is AgentPanel, the same renderer the scratchpad uses. */}
      <AgentPanel rec={rec} rows={focused ? 30 : 9} termPrio={termPrio} />
    </Sheet>
  );
}

/**
 * The live grid fills the pane. Density picks the COLUMN count; the rows are
 * whatever is left over — ceil(agents / columns) — each an equal share of the
 * height. Two agents at density 1 is two half-height rows, four at density 2
 * is a two-by-two. The old grid packed fixed 190px strips to the top and left
 * the rest of the pane empty, which is the one thing a wall of terminals
 * should never do.
 *
 * The row floor is what keeps it honest: past a certain count equal shares
 * would be too short to read, so rows stop shrinking and the grid scrolls
 * instead. Filling the space is the goal, not fitting at any cost.
 *
 * Each row is its own `SplitPanels` instance so the boundary between two
 * panels in the same row can be dragged (grow one to focus on it, its
 * neighbour shrinks) without touching any other row. A short last row keeps
 * an inert filler slot per missing column so its real cards stay the same
 * width they'd have gotten from a full row — the old grid left that space
 * empty rather than stretching the lone card into it, and this keeps that.
 */
const ROW_FLOOR = 220;

function LiveGrid({ running, cols }: {
  running: AgentRecord[];
  /** already resolved against the pane width and the agent count */
  cols: number;
}) {
  const rowRecords: AgentRecord[][] = [];
  for (let i = 0; i < running.length; i += cols) rowRecords.push(running.slice(i, i + cols));

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-lg overflow-y-auto">
      {rowRecords.map((row, idx) => (
        <div key={idx} className="flex" style={{ minHeight: ROW_FLOOR, flex: '1 1 0%' }}>
          <SplitPanels
            className="flex-1"
            minWidth={MIN_CARD_WIDTH}
            panes={[
              ...row.map((rec) => ({ key: rec.label, content: <AgentCard rec={rec} focused={false} /> })),
              ...Array.from({ length: cols - row.length }, (_, i) => ({ key: `__filler-${i}`, content: null })),
            ]}
          />
        </div>
      ))}
    </div>
  );
}

export interface ArchivedRecord {
  label: string;
  title?: string;
  role?: string;
  status?: string;
  result?: string;
  summary?: string;
  tail?: string[];
  spawned_at?: number;
  updated_at?: number;
  /** stamped at spawn (tasks board part 4); older records derive it */
  run_id?: string;
  [k: string]: unknown;
}

export function runId(r: ArchivedRecord): string {
  return r.run_id || `${r.label}@${Math.floor(r.spawned_at ?? 0)}`;
}

function triggeredAt(r: ArchivedRecord): string {
  if (!r.spawned_at) return '·';
  const d = new Date(r.spawned_at * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** The run log itself: ArchiveView docks it beside the table (`border-l`,
 *  the split's own seam); a caller with no table beside it — the
 *  attention bell's overlay (app/overlays.tsx) — passes `bordered={false}`
 *  so it isn't left with a seam to nothing. Exported for that reuse. */
export function LogPanel({ run, onClose, bordered = true }: {
  run: ArchivedRecord;
  onClose: () => void;
  bordered?: boolean;
}) {
  return (
    <div className={`flex min-h-0 min-w-0 flex-1 flex-col${bordered ? ` ${ROW_RULE.start}` : ''}`}>
      <PaneHeader actions={<CloseButton onClose={onClose} ariaLabel="close the run log" />}>
        <LogTitle run={run} />
      </PaneHeader>
      <div className="min-h-0 flex-1 overflow-y-auto bg-sunken px-lg py-md">
        <LogText run={run} />
      </div>
      <Divider placement="row" />
      <div className="flex shrink-0 items-center gap-sm px-lg py-sm font-mono text-body text-fg-faint">
        <LogProduced run={run} />
      </div>
    </div>
  );
}

/** the three pieces of a run log, shared by the docked `LogPanel` and the
 *  attention bell's dialog (app/overlays.tsx), which seats them in a Dialog's
 *  header band, body and footer band */
export function LogTitle({ run }: { run: ArchivedRecord }) {
  return (
    <>
      <span className="truncate font-mono text-body font-semibold text-fg">
        {run.title || run.label}
      </span>
      <span className="font-mono text-body text-fg-faint">
        {run.role ?? '·'} · {triggeredAt(run)}
      </span>
    </>
  );
}

export function LogText({ run }: { run: ArchivedRecord }) {
  const tail = run.tail ?? [];
  return (
    <>
      {tail.length ? (
        <pre className="whitespace-pre-wrap break-words font-mono text-body text-fg-muted">{tail.join('\n')}</pre>
      ) : (
        <div className="font-mono text-body text-fg-faint">
          this server keeps only the run's summary — the full transcript
          is not served yet
        </div>
      )}
      {run.result ? (
        <pre className={`mt-md whitespace-pre-wrap break-words pt-md font-mono text-body text-fg-muted ${ROW_RULE.above}`}>{String(run.result)}</pre>
      ) : null}
    </>
  );
}

export function LogProduced({ run }: { run: ArchivedRecord }) {
  const navigate = useNavigate();
  return (
    <>
      produced:
      {run.summary ? (
        <button className="truncate" style={{ color: 'var(--listening)' }}
                onClick={() => navigate('/tasks')}>
          {String(run.summary)}
        </button>
      ) : ' nothing recorded'}
    </>
  );
}

interface ArchivePage {
  rows: ArchivedRecord[];
  total: number;
}

/** exported for its own pagination test (remote-state-transport design
 *  §6.3/§12 L2) — otherwise only ever reached through `AgentsScreen`'s
 *  own `tab=archive`. */
export function ArchiveView() {
  const wired = useWired({ acts: ['archived_list'] });
  const [loaded, setLoaded] = useState<ArchivePage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [searchParams, setSearchParams] = useSearchParams();
  const page = Math.max(1, parseInt(searchParams.get('page') ?? '1', 10) || 1);
  const logId = searchParams.get('log') ?? '';

  // One page at a time (remote-state-transport design §6.3): the archive
  // used to come back as one `ack` of every closed run — 1.88 MB and
  // growing, wide enough to wall the phone's whole data channel behind
  // it (§1.3b of that note). `page` here is already 1-based UI paging;
  // the wire's own `page` is 0-based, so it is `page - 1`.
  //
  // A4: an ack with ok:false must reach a visible, retryable state — the
  // handler consuming the ack is what stops connection.ts's own failure
  // toast from firing, so this is the only place the failure can surface.
  const load = useCallback(() => {
    if (!wired.wired) return;
    setRetrying(true);
    connection.act('archived_list', { page: page - 1, size: PAGE_SIZE }, (ok, why, data) => {
      setRetrying(false);
      const d = data as { rows?: ArchivedRecord[]; total?: number } | undefined;
      if (ok && d && Array.isArray(d.rows)) {
        setError(null);
        setLoaded({ rows: d.rows, total: d.total ?? d.rows.length });
      } else {
        setError(why || 'could not load the archive');
      }
    });
  }, [wired.wired, page]);

  useEffect(load, [load]);

  // A URL page beyond what the server actually has (a stale link, or the
  // last run on a page just aged out from under it) is corrected to the
  // real last page — the old client-side slice used to clamp this
  // silently; the server can only say how many there are after a page
  // has come back, so the correction is a step behind here instead.
  const pages = loaded ? Math.max(1, Math.ceil(loaded.total / PAGE_SIZE)) : 1;
  useEffect(() => {
    if (loaded && page > pages) {
      const next = new URLSearchParams(searchParams);
      if (pages === 1) next.delete('page'); else next.set('page', String(pages));
      setSearchParams(next);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, page, pages]);

  if (!wired.wired) return <NotWired what="agent archive" />;
  if (error) {
    return (
      <div className="flex flex-col items-start gap-xs font-mono text-body">
        <span style={{ color: 'var(--error)' }}>{error}</span>
        <PendingButton pending={retrying} style={{ color: 'var(--listening)' }} onClick={load}>retry ›</PendingButton>
      </div>
    );
  }
  if (loaded === null) return <LoadingLine>Loading the archive…</LoadingLine>;
  if (loaded.total === 0) return <EmptyLine>Nothing archived yet</EmptyLine>;

  // already the requested page, server-sorted newest first — nothing left
  // to slice client-side.
  const visible = loaded.rows;
  const clamped = Math.min(page, pages);
  const openRun = logId ? visible.find((r) => runId(r) === logId) ?? null : null;

  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(searchParams);
    if (value === null) next.delete(key);
    else next.set(key, value);
    setSearchParams(next);
  };

  const grid = { display: 'grid', gridTemplateColumns: 'minmax(160px,2fr) 110px minmax(90px,1fr) 150px 60px', gap: '0 12px' };

  const table = (
    <div className="flex min-h-0 min-w-0 flex-col">
      <div className="pb-sm font-mono text-label font-semibold uppercase text-fg-faint" style={grid}>
        <span>title</span><span>template</span><span>outcome</span><span>triggered</span><span>log</span>
      </div>
      <Divider placement="row" />
      <div className="min-h-0 flex-1 overflow-y-auto">
        {visible.map((r, i) => {
          const id = runId(r);
          const open = id === logId;
          return (
            <Fragment key={id}>
            {i > 0 && <Divider placement="row" />}
            <div
              className="items-center py-sm font-mono text-body text-fg-muted"
              style={{ ...grid, background: open ? 'var(--bg-raised)' : undefined }}
            >
              <span className="truncate text-fg">{r.title || r.label}</span>
              <span>{r.role ?? '·'}</span>
              <span style={{ color: r.status === 'finished' ? 'var(--ok)' : r.status === 'failed' ? 'var(--error)' : 'var(--fg-muted)' }}>
                {r.status === 'finished' ? 'ok' : r.status ?? '·'}
              </span>
              <span className="text-fg-faint">{triggeredAt(r)}</span>
              <button
                className="text-left"
                style={{ color: 'var(--listening)' }}
                onClick={() => setParam('log', open ? null : id)}
              >
                log
              </button>
            </div>
            </Fragment>
          );
        })}
      </div>
      <Divider placement="row" />
      <div className="flex shrink-0 items-center gap-md pt-sm font-mono text-body text-fg-faint">
        <span>{loaded.total} runs · {PAGE_SIZE} per page</span>
        <span className="ml-auto flex items-center gap-xs">
          <button disabled={clamped <= 1} className="px-xs disabled:opacity-50"
                  onClick={() => setParam('page', String(clamped - 1))}>prev</button>
          {Array.from({ length: pages }, (_, i) => i + 1).map((n) => (
            <button key={n} onClick={() => setParam('page', n === 1 ? null : String(n))}
                    className="rounded-sm px-xs py-3xs"
                    style={{
                      color: n === clamped ? 'var(--fg)' : 'var(--fg-faint)',
                      background: n === clamped ? 'var(--bg-raised)' : 'transparent',
                    }}>
              {n}
            </button>
          ))}
          <button disabled={clamped >= pages} className="px-xs disabled:opacity-50"
                  onClick={() => setParam('page', String(clamped + 1))}>next</button>
        </span>
      </div>
      <div className="pt-sm font-mono text-body text-fg-faint">
        archived 72h after a run finishes. kept: 20 runs per label, 100 per
        agent, 500 overall — oldest dropped first.
      </div>
    </div>
  );

  if (!openRun) return table;
  // the run log takes the panel geometry: list keeps 40%, log 60% —
  // linkable (&log=), browser back closes, Esc/× too, never a navigation
  return (
    <div className="flex min-h-0 flex-1 gap-0">
      <div className="min-w-0" style={{ width: '40%' }}>{table}</div>
      <LogPanel run={openRun} onClose={() => setParam('log', null)} />
    </div>
  );
}

/** `/agents/:label` — the focused view. The side strip lists LIVE agents
 *  only, never archived ones. */
function AgentDetail({ label }: { label: string }) {
  const { agents } = useLiveAgents();
  const navigate = useNavigate();
  const scoped = useScoped();
  // A scoped phone holds only the live records. A label that is not among
  // them (a finished run) is one `agent.record`, not the whole registry.
  const fetched = useAgentRecord(label, scoped && !agents[label]);
  const rec = agents[label] ?? (scoped ? fetched.rec ?? undefined : undefined);
  const live = Object.values(agents).filter((r) => RUNNING.has(r.status));

  if (!rec && scoped && (fetched.loading || fetched.error)) {
    return fetched.loading ? <Spinner label="Loading agent" /> : (
      <div className="flex flex-col items-start gap-sm font-mono text-body text-fg-faint">
        <span>couldn’t load “{label}”</span>
        <button style={{ color: 'var(--listening)' }} onClick={fetched.refresh}>retry</button>
      </div>
    );
  }
  if (!rec) {
    return (
      <div className="flex flex-col items-start gap-sm font-mono text-body text-fg-faint">
        <span>no agent named “{label}” right now</span>
        <button style={{ color: 'var(--listening)' }} onClick={() => navigate('/agents')}>
          back to agents
        </button>
      </div>
    );
  }
  return (
    <div className="flex min-h-0 flex-1 gap-md">
      {/* Unlike the live grid and PaneSwipe's list, a focused agent has no
          swipe wrapper to reserve the docked pill's room (mobile-view
          finding: /agents/:label's AgentInput sat directly under the
          island on a phone, unreachable). Same variable, same convention
          — 0px wherever there is no pill, i.e. desktop. */}
      <div className="flex min-h-0 min-w-0 flex-1" style={{ paddingBottom: 'var(--phone-voicebar-clearance, 0px)' }}>
        <AgentCard rec={rec} focused />
      </div>
      <div className="hidden w-[150px] shrink-0 flex-col gap-xs md:flex">
        {live.filter((r) => r.label !== label).map((r) => (
          <button
            key={r.label}
            onClick={() => navigate(`/agents/${r.label}`)}
            className="flex items-center gap-xs truncate rounded-sm border border-edge bg-raised px-sm py-sm text-left font-mono text-body text-fg-muted transition hover:bg-hover-raised"
          >
            {r.label}
            <span className="ml-auto">
              <StatusIcon status={r.status} size={12} />
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}

export function AgentsScreen() {
  // `agents_live` on a scoped phone, the full `agents` slice for everyone
  // else — a scoped client is not sent the registry this screen never needs
  const { agents, slice } = useLiveAgents();
  const wired = useWired({ slices: [slice] });
  // Wired but not received (§8.3) is a real state — a reconnect resets
  // versions to -1 while the fresh hello is still in flight — and reads
  // apart from "no running agents right now": that empty-state copy is
  // only ever true once the slice has actually arrived saying so.
  const received = useReceived(slice);
  const density = useView((s) => s.density);
  const setView = useView((s) => s.set);
  const isDesktop = useIsDesktop();
  const navigate = useNavigate();
  const { label } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const tab: 'Live' | 'Archive' =
    searchParams.get('tab') === 'archive' ? 'Archive' : 'Live';

  // real navigation means real back behaviour; Esc mirrors it
  useAction('overlay.close', () => {
    if (label) navigate('/agents');
    else {
      const next = new URLSearchParams(searchParams);
      next.delete('log');
      setSearchParams(next);
    }
  }, { enabled: !!label || !!searchParams.get('log') });

  const running = Object.values(agents).filter((r) => RUNNING.has(r.status));

  // The pane on screen, which a swipe changes. Its terminal is fed at
  // `focus`, the panes either side at `prefetch` (so a swipe lands on lines
  // that are already there), and the rest not at all (design §2.4).
  const [focus, setFocus] = useState(0);
  const focusAt = Math.min(focus, Math.max(0, running.length - 1));

  // How many columns this pane can actually carry, and therefore how many
  // segments the control should offer. Never fewer than one, never more than
  // there are agents to put in them — four columns for three agents is a
  // choice that does nothing, so it is not offered.
  const [paneRef, paneWidth] = useMeasuredWidth<HTMLDivElement>();
  const fits = Math.max(1, Math.min(MAX_COLS, Math.floor(paneWidth / MIN_CARD_WIDTH) || 1));
  const maxCols = isDesktop ? Math.min(fits, Math.max(1, running.length)) : 1;
  const options = Array.from({ length: maxCols }, (_, i) => i + 1);
  // clamped for USE, never written back: the user keeps their choice for the day the
  // window is wide again, or the attention panel closes
  const cols = Math.min(density, maxCols);

  if (label) {
    return (
      <Page>
        <div className="flex items-center gap-md empty:hidden">
          <Breadcrumb />
          <InfoIcon surface="agents" />
        </div>
        {!wired.wired ? <NotWired what="agents" />
          : !received ? <SurfaceSkeleton label="agents" />
          : <AgentDetail label={label} />}
      </Page>
    );
  }

  return (
    <Page ref={paneRef}>
      <div className="flex items-center gap-md empty:hidden">
        <Breadcrumb />
        <InfoIcon surface="agents" />
      </div>
      <div className="flex flex-wrap items-center gap-md">
        <Segmented
          variant="underline"
          options={['Live', 'Archive'] as const}
          value={tab}
          format={(t) => (t === 'Live' ? `Live · ${running.length}` : t)}
          onChange={(t) => {
            const next = new URLSearchParams(searchParams);
            if (t === 'Archive') next.set('tab', 'archive');
            else { next.delete('tab'); next.delete('page'); next.delete('log'); }
            setSearchParams(next);
          }}
        />
        <span className="flex-1" />
        {tab === 'Live' && options.length > 1 && (
          <Segmented options={options} value={cols} onChange={(d) => setView({ density: d })} />
        )}
      </div>

      {!wired.wired ? (
        <NotWired what="agents" />
      ) : tab === 'Archive' ? (
        <ArchiveView />
      ) : !received ? (
        <SurfaceSkeleton label="agents" />
      ) : running.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-xs">
          <span className="text-body text-fg-muted">No running agents right now.</span>
          <span className="font-mono text-body text-fg-faint">
            ask Ginu to spawn one — finished runs live in the archive
          </span>
        </div>
      ) : isDesktop ? (
        <LiveGrid running={running} cols={cols} />
      ) : (
        // mobile-view task 13: one running agent per pane, stepped through
        // by swipe or the dots, instead of a scrolling stack of cards.
        // Each card still fills its box and scrolls its own terminal; only
        // the outer arrangement changes. Agents finish and vanish while
        // this is mounted — PaneSwipe revalidates its index on that.
        <PaneSwipe
          className="min-h-0 flex-1"
          panes={running.map((rec, i) => ({
            key: rec.label,
            label: rec.title || rec.label,
            content: <AgentCard rec={rec} focused={false}
              termPrio={i === focusAt ? 'focus' : Math.abs(i - focusAt) === 1 ? 'prefetch' : null} />,
          }))}
          onActiveChange={setFocus}
        />
      )}
    </Page>
  );
}
