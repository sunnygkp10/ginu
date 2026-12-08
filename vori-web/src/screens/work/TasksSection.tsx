import { Presence } from '../../components/Presence';
import { LoadingLine } from '../../components/Loaders';
/** Tasks stay in file order; board bindings use stable line ids. Briefs
 * load on demand. Filters expose waiting work without creating a second
 * board; run retains the existing confirmation and shows server refusals. */

import { ChevronDown, ChevronRight, Play } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { AgentRecord, AgentStatus, WorkProject, WorkTaskRow } from 'vori-types';
import { phaseClass, usePresence } from '../../app/motion';
import { connection } from '../../connection/connection';
import { Button } from '../../components/Button';
import { InlineAlert } from '../../components/InlineAlert';
import { pendingAct } from '../../components/pendingAction';
import { useWired } from '../../store/wired';
import { StatusMark } from '../../components/StatusPill';
import { Segmented } from '../../components/Segmented';
import MarkdownView from '../../scratchpad/MarkdownView';
import { useAgents } from '../../store/slices';
import { Dropdown } from '../../components/Dropdown';
import { SearchField } from '../../components/Field';
import { RunRequestConfirm } from '../tasks/runTask';
import { boardPath, nextRunnable, runNextReason, runnableRecord, taskRecordFor } from './taskBinding';
import type { Undo } from './WorkScreen';
import { ICON } from '../../components/icons'
import './work.css';
import { ROW_RULE } from '../../components/Divider';
import { prefersReducedMotion } from '../../app/reducedMotion';

type Filter = 'all' | 'needs-you' | 'running' | 'open' | 'done';
const FILTERS: Filter[] = ['all', 'needs-you', 'running', 'open', 'done'];
const FILTER_LABEL: Record<Filter, string> = { all: 'All', 'needs-you': 'Needs you', running: 'Running', open: 'Open', done: 'Done' };

function reducedMotion(): boolean {
  return prefersReducedMotion();
}

function matchesFilter(r: WorkTaskRow, filter: Filter, project: string, agents: Record<string, AgentRecord>): boolean {
  if (filter === 'needs-you') return !r.done && (['blocked', 'failed', 'orphaned', 'finished'].includes(r.board)
    || (r.board === 'queued' && taskRecordFor(r, project, agents)?.executor === 'me'));
  if (filter === 'open') return !r.done;
  if (filter === 'done') return r.done;
  if (filter === 'running') return !r.done && (r.board === 'running' || r.board === 'spawned');
  return true;
}

/** the title carries the file's raw markdown — a leading `**` always,
 *  a trailing one only when the bold span closes on the same physical
 *  line (`_task_rows`, vori/work.py) — and, when it starts with a
 *  number, that number is pulled out to render in mono (§6.2: "an
 *  identifier the user says aloud"). */
function splitTitle(title: string): { num: string; rest: string } {
  const clean = title.replace(/^\*\*/, '').replace(/\*\*$/, '').trim();
  const m = clean.match(/^(\d+)\.\s*([\s\S]*)$/);
  return m ? { num: m[1], rest: m[2] } : { num: '', rest: clean };
}

type FileState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'ready'; lines: string[] }
  | { status: 'error'; message: string };


/** What the last Run request came back with. Run hands the task to Ginu; it
 *  never starts one, so the line says "sent", not "started". */
type RunNote = { tone: 'sent' | 'again' | 'refused'; title: string; text: string };

/** Only an unambiguous stable binding offers a run operation. */
function RunButton({ row, projectSlug, agents, onRun }: {
  row: WorkTaskRow; projectSlug: string; agents: Record<string, AgentRecord>; onRun: (row: WorkTaskRow) => Promise<void>;
}) {
  const wired = useWired({ acts: ['task_run_request'] });
  if (!runnableRecord(row, projectSlug, agents)) return null;
  return (
    <Button size="compact" aria-label={`Run ${splitTitle(row.title).rest}`} disabled={!wired.wired} onClick={() => onRun(row)}>
      <span className="flex items-center gap-xs"><Play aria-hidden size={ICON.micro} strokeWidth={1.5} />Run</span>
    </Button>
  );
}

function TaskRow({ row, open, muted, onToggle, file, projectSlug, agents, canRun, onRun }: {
  row: WorkTaskRow; open: boolean; muted: boolean; onToggle: () => void;
  file: FileState; projectSlug: string; agents: Record<string, AgentRecord>; canRun: boolean;
  onRun: (row: WorkTaskRow) => Promise<void>;
}) {
  const presence = usePresence(open, !reducedMotion());
  const { num, rest } = splitTitle(row.title);
  const bodyId = `task-brief-${projectSlug}-${row.n}`;
  const rec = taskRecordFor(row, projectSlug, agents);
  const titleColor = muted ? 'var(--fg-muted)' : 'var(--fg)';
  return (
    <div className={`group flex items-start gap-md py-sm last:after:hidden ${ROW_RULE.below}`}>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex w-full min-w-0 flex-wrap items-start gap-md">
          <Button variant="ghost" size="compact" onClick={onToggle} aria-expanded={open} aria-controls={bodyId} className="flex min-w-0 basis-48 grow items-start gap-md rounded-sm text-left transition hover:bg-hover-soft">
            {open ? <ChevronDown aria-hidden size={ICON.inline} className="mt-2xs shrink-0 text-fg-muted" /> : <ChevronRight aria-hidden size={ICON.inline} className="mt-2xs shrink-0 text-fg-muted" />}
            <span aria-hidden className="w-4 shrink-0 text-center text-body"
                  style={{ color: row.done ? 'var(--ok)' : 'var(--control-edge)' }}>
              {row.done ? '✓' : '○'}
            </span>
            <span className="min-w-0 flex-1 text-body" style={{ color: titleColor, overflowWrap: 'anywhere' }}>
              {num && <span className="font-mono" style={{ color: 'var(--fg-muted)' }}>{num}. </span>}
              {rest}
            </span>
          </Button>
          {row.board && <StatusMark status={row.board as AgentStatus} reason={rec?.question} />}
          {canRun && <RunButton row={row} projectSlug={projectSlug} agents={agents} onRun={onRun} />}
          {row.board && <Link aria-label={`Open ${rest} on the board`} to={boardPath(projectSlug, rec?.status, rec?.label)} className="py-2xs text-body text-fg-muted underline underline-offset-4">Board</Link>}
        </div>
        {presence.mounted && (
          <div id={bodyId} ref={presence.ref} className={`${phaseClass('fade', presence.phase, presence.instant)} ml-2xl mt-sm ${ROW_RULE.start} pl-md`}>
            {file.status === 'loading' && <LoadingLine>Loading brief…</LoadingLine>}
            {file.status === 'error' && <span role="alert" className="text-body" style={{ color: 'var(--error)' }}>{file.message}</span>}
            {file.status === 'ready' && (
              <>
                <MarkdownView text={file.lines.slice(row.line_from - 1, row.line_to).join('\n')} />
                {row.board && (
                  <Link to={boardPath(projectSlug, rec?.status)}
                        className="mt-sm inline-block text-body" style={{ color: 'var(--listening)' }}>
                    on the board ›
                  </Link>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

/** the file's own order, always — a done row is marked in place (checked,
 *  muted) and never relocated, so the list reads as the real shape of the
 *  work at a glance instead of reshuffling under the reader. */
function Group({ heading, rows, filter, query, projectSlug, openRows, toggleRow, file, agents, canRun, onRun }: {
  heading: string; rows: WorkTaskRow[]; filter: Filter; query: string; projectSlug: string;
  openRows: Set<number>; toggleRow: (n: number) => void; file: FileState; agents: Record<string, AgentRecord>; canRun: boolean;
  onRun: (row: WorkTaskRow) => Promise<void>;
}) {
  const [collapsed, setCollapsed] = useState(false);

  const q = query.trim().toLowerCase();
  const visible = rows.filter((r) => matchesFilter(r, filter, projectSlug, agents) && (!q || r.title.toLowerCase().includes(q)));
  if (visible.length === 0) return null;

  return (
    <div className="flex flex-col">
      {heading && (
        <Button variant="ghost" size="compact" aria-expanded={!collapsed} onClick={() => setCollapsed((c) => !c)}
                className={`flex items-center gap-sm py-sm text-left ${ROW_RULE.below}`}>
          {collapsed ? <ChevronRight size={ICON.inline} strokeWidth={1.5} className="text-fg-faint" />
                     : <ChevronDown size={ICON.inline} strokeWidth={1.5} className="text-fg-faint" />}
          <span className="text-subhead text-fg" style={{ fontWeight: 500 }}>{heading}</span>
          <span className="text-body text-fg-muted">{rows.filter((r) => r.done).length} of {rows.length}</span>
        </Button>
      )}
      <Presence>{!collapsed && (
        <div className="flex flex-col">
          {visible.map((r) => (
            <TaskRow key={r.n} row={r} open={openRows.has(r.n)} muted={r.done}
                     onToggle={() => toggleRow(r.n)} file={file} projectSlug={projectSlug} agents={agents} canRun={canRun}
                     onRun={onRun} />
          ))}
        </div>
      )}</Presence>
    </div>
  );
}

/** `onUndo` is still accepted (the project page passes it) but a row no longer deletes: delete lives in the task detail's menu */
export function TasksSection({ project }: { project: WorkProject; onUndo?: (u: Undo) => void }) {
  // an older backend served before Task 2 added `rows` won't carry it —
  // never dereference a state field unguarded.
  const rows = project.tasks.rows ?? [];
  const agents = useAgents((s) => s.data.agents);
  const [filter, setFilter] = useState<Filter>('all');
  const [query, setQuery] = useState('');
  const [openRows, setOpenRows] = useState<Set<number>>(new Set());
  const [file, setFile] = useState<FileState>({ status: 'idle' });
  const [runNote, setRunNote] = useState<RunNote | null>(null);
  /** every Run, per row or Run next, stops here first */
  const [confirming, setConfirming] = useState<WorkTaskRow | null>(null);
  const next = nextRunnable(rows, project.slug, agents);
  const nextReason = runNextReason(rows, project.status, next);
  const runWired = useWired({ acts: ['task_run_request'] });

  /** Run and Run next: ask Ginu. The reply is a hand-off, not a start. */
  const run = (r: WorkTaskRow) => pendingAct('task_run_request', { project: project.slug, task_line_id: r.task_line_id ?? '' }, (ok, why, data) => {
    const title = splitTitle(r.title).rest;
    if (!ok) { setRunNote({ tone: 'refused', title, text: why || 'Ginu could not be asked.' }); return; }
    const d = data as { status?: string; dependencies?: string[] | string } | undefined;
    const deps = Array.isArray(d?.dependencies) ? d.dependencies.join('; ') : d?.dependencies;
    setRunNote({
      tone: d?.status === 'already_sent' ? 'again' : 'sent', title,
      text: `${d?.status === 'already_sent' ? 'Already sent to Ginu a moment ago' : 'Sent to Ginu — it will check the order'}. Dependencies: ${deps || 'none stated'}.`,
    });
  });
  const toggleRow = (n: number) => {
    setOpenRows((prev) => {
      const next = new Set(prev);
      if (next.has(n)) next.delete(n); else next.add(n);
      return next;
    });
    if (file.status === 'idle' || file.status === 'error') {
      setFile({ status: 'loading' });
      connection.query<{ content: string; updated_at: number }>(
        'work.read', { scope: `projects/${project.slug}`, file: 'tasks.md' },
      ).then((r) => setFile({ status: 'ready', lines: r.content.split('\n') }))
       .catch((e: Error) => setFile({ status: 'error', message: e.message }));
    }
  };

  const total = rows.length;
  const done = rows.filter((r) => r.done).length;
  const running = rows.filter((r) => !r.done && (r.board === 'running' || r.board === 'spawned')).length;
  const queued = rows.filter((r) => !r.done && r.board === 'queued').length;
  // "recently-finished" is exactly `finished`: a finished record flips to
  // `done` the moment it's acknowledged (AgentRecord.seen_at), so a row
  // still reading `finished` is by definition not yet looked at.
  const boardWork = running > 0 || rows.some((r) => !r.done && (r.board === 'blocked' || r.board === 'finished'));
  const visibleCount = rows.filter((r) => matchesFilter(r, filter, project.slug, agents) && r.title.toLowerCase().includes(query.trim().toLowerCase())).length;

  // group by heading, in the order each heading first appears
  const byHeading = new Map<string, WorkTaskRow[]>();
  const order: string[] = [];
  for (const r of rows) {
    if (!byHeading.has(r.heading)) { byHeading.set(r.heading, []); order.push(r.heading); }
    byHeading.get(r.heading)!.push(r);
  }
  const mergedGroups = order.map((heading) => ({ heading, rows: byHeading.get(heading)! }));

  return (
    <section aria-label="Project tasks" className="flex flex-col gap-0" style={{ containerType: 'inline-size' }}>
      {/* the header stays while the task list scrolls under it: the sheet's own fill so it covers what passes beneath, and no rule of its own */}
      <div className="sticky top-0 z-10 flex flex-col gap-md bg-sheet py-md">
        <div className="work-section-title flex flex-wrap items-center gap-md">
          <h2>Tasks</h2>
          <span className="text-body text-fg-muted">{done} of {total} checked{running > 0 ? ` · ${running} running` : ''}</span>
          <span className="ml-auto flex items-center gap-md">
            {total > 0 && <Button variant="primary" size="compact" disabled={Boolean(nextReason) || !runWired.wired}
                                  onClick={() => next && setConfirming(next)}>
              <span className="flex items-center gap-xs"><Play aria-hidden size={ICON.micro} strokeWidth={1.5} />{next ? `Run next: ${splitTitle(next.title).rest}` : 'Run next'}</span>
            </Button>}
            {boardWork && <Link to={`/tasks?project=${encodeURIComponent(project.slug)}`} className="text-body text-fg underline underline-offset-4">Open board →</Link>}
            {queued > 0 && <Link to={`/tasks?tab=backlog&project=${encodeURIComponent(project.slug)}`} className="text-body text-fg underline underline-offset-4">Open backlog →</Link>}
          </span>
        </div>
        {total > 0 && nextReason && <p className="text-body text-fg-muted">{nextReason}</p>}
        {runNote && <InlineAlert tone={runNote.tone === 'refused' ? 'error' : 'info'} bare role={runNote.tone === 'refused' ? 'alert' : 'status'}>
          <span><strong className="font-semibold">{runNote.title}.</strong> {runNote.text}</span>
        </InlineAlert>}
        <Presence>{total > 0 && <div className="flex flex-wrap items-center gap-sm">
          <div role="group" aria-label="Filter tasks" className="work-task-segments">
            <Segmented options={FILTERS} value={filter} onChange={setFilter} format={(f) => FILTER_LABEL[f]} />
          </div>
          <label className="work-task-select items-center gap-sm text-body text-fg-muted">
            Show
            <Dropdown aria-label="Filter tasks" value={filter} onChange={(next) => setFilter(next as Filter)}
              options={FILTERS.map((f) => ({ value: f, label: FILTER_LABEL[f] }))} />
          </label>
          {total > 20 && <SearchField aria-label="Search tasks" value={query} onChange={(e) => setQuery(e.target.value)}
              placeholder="Search tasks…" className="min-w-0 max-w-full" />}
        </div>}</Presence>
      </div>

      {total === 0 ? (
        <p className="pt-md text-body text-fg-muted">The task file has no checkboxes yet. Review the breakdown with Ginu before putting work on the board.</p>
      ) : visibleCount === 0 ? (
        <div className="flex flex-wrap items-center gap-md py-lg">
          <p role="status" className="text-body text-fg-muted">{query ? 'No tasks match this search.' : `No tasks match “${FILTER_LABEL[filter]}”.`}</p>
          <Button size="compact" onClick={() => { setFilter('all'); setQuery(''); }}>Show all tasks</Button>
        </div>
      ) : (
        <div className="flex flex-col">
          {mergedGroups.map((g) => (
            <Group key={g.heading || '__none'} heading={g.heading} rows={g.rows} filter={filter} query={query}
                   projectSlug={project.slug} openRows={openRows} toggleRow={toggleRow} file={file} agents={agents} canRun={project.status === 'active'}
                   onRun={async (r) => setConfirming(r)} />
          ))}
        </div>
      )}
      <RunRequestConfirm open={confirming !== null} onClose={() => setConfirming(null)}
                         title={confirming ? splitTitle(confirming.title).rest : ''}
                         onConfirm={() => confirming && run(confirming)} />
    </section>
  );
}
