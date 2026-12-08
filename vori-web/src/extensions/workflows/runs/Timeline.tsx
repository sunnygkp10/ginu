/**
 * The run timeline (plan §4.2): one row per step attempt, phase headers
 * with their total time, run-level rows (paused, resumed, a note, waiting
 * on you), a failed row's error in full with what the engine did next, and
 * the row in flight with a running timer. A parallel stretch (`fan` row)
 * renders its branches as columns at 1024px and wider and as stacked
 * collapsible groups below that; a branch held by a lock says so, and the
 * join is its own row after the block (plan §4.2, D19).
 */
import { Link } from 'react-router-dom';
import { useEffect, useRef } from 'react';
import type {
  WorkflowFanLane, WorkflowTimelineEvent, WorkflowTimelineFan, WorkflowTimelineRow,
  WorkflowTimelineStep,
} from 'vori-types';
import { Card } from '../../../components/Card';
import { StatusDot } from '../../../components/StatusDot';
import { Tag } from '../../../components/Tag';
import { clockText, durationText } from '../runModel';
import { taskHref } from '../format';
import { Disclosure } from '../Disclosure';
import {
  fanSummary, groupByPhase, kindLine, laneTitle, laneToken, laneWord, nextActionText,
  stepStateWord, stepToken,
} from './timelineModel';
import { useWideColumns } from './useWideColumns';

/** How long a row has run: its recorded duration, or the clock while open. */
function lengthOf(row: { duration_s: number | null; started_at: number | null; state?: string }, now: number): string {
  if (row.state === 'running' && row.started_at) {
    return durationText(Math.max(0, now / 1000 - row.started_at));
  }
  return durationText(row.duration_s);
}

function StepRow({ row, now, compact = false }: { row: WorkflowTimelineStep; now: number; compact?: boolean }) {
  const failed = row.state === 'failed';
  const action = failed ? nextActionText(row.next_action) : '';
  if (compact) return <LaneStep row={row} now={now} action={action} />;
  return (
    <div data-step={row.step} data-attempt={row.attempt} data-state={row.state}
         className="grid scroll-mt-xl grid-cols-[3rem_0.5rem_minmax(0,1fr)_auto_auto] items-baseline gap-x-md gap-y-3xs">
      <span className="font-mono text-body text-fg-faint">{clockText(row.started_at)}</span>
      <span className="inline-flex translate-y-px">
        <StatusDot size="md" color={stepToken(row.state)} label={stepStateWord(row.state)} />
      </span>
      <span className="truncate text-body font-medium text-fg">{row.title || row.step}</span>
      <span className="hidden font-mono text-body text-fg-faint md:inline">{kindLine(row)}</span>
      <span className="col-start-5 font-mono text-body text-fg-muted" data-length>{lengthOf(row, now)}</span>
      <div className="col-span-3 col-start-3 flex flex-col gap-3xs">
        {failed && row.error
          ? <span className="whitespace-pre-wrap break-words text-body" style={{ color: 'var(--error)' }}>{row.error}</span>
          : row.verdict && <span className="break-words text-body text-fg-muted">{row.verdict}</span>}
        {action && <span className="text-body text-fg-faint">{action}</span>}
        {(row.tags.length > 0 || row.task) && (
          <span className="flex flex-wrap items-center gap-xs">
            {row.tags.map((t) => (
              <Tag key={`${t.key}:${t.value}`} verbatim title={`${t.key} ${t.value}`} className="max-w-full">
                <span className="truncate">{t.key} {t.value}</span>
              </Tag>
            ))}
            {row.task && (
              <Link to={taskHref(row.task)} className="text-body text-accent-text hover:underline">open task ↗</Link>
            )}
          </span>
        )}
      </div>
    </div>
  );
}

/** A step inside a branch column: no clock or kind column, the length on the
 *  title line and the verdict, error and tags under it. */
function LaneStep({ row, now, action }: { row: WorkflowTimelineStep; now: number; action: string }) {
  const failed = row.state === 'failed';
  return (
    <div data-step={row.step} data-attempt={row.attempt} data-state={row.state}
         className="flex min-w-0 scroll-mt-xl flex-col gap-3xs">
      <div className="flex items-baseline gap-sm">
        <span className="inline-flex translate-y-px">
          <StatusDot size="md" color={stepToken(row.state)} label={stepStateWord(row.state)} />
        </span>
        <span className="min-w-0 flex-1 truncate text-body font-medium text-fg">{row.title || row.step}</span>
        <span className="shrink-0 font-mono text-body text-fg-muted" data-length>{lengthOf(row, now)}</span>
      </div>
      <div className="flex flex-col gap-3xs pl-lg">
        {failed && row.error
          ? <span className="whitespace-pre-wrap break-words text-body" style={{ color: 'var(--error)' }}>{row.error}</span>
          : row.verdict && <span className="break-words text-body text-fg-muted">{row.verdict}</span>}
        {action && <span className="text-body text-fg-faint">{action}</span>}
        {(row.tags.length > 0 || row.task) && (
          <span className="flex flex-wrap items-center gap-xs">
            {row.tags.map((t) => (
              <Tag key={`${t.key}:${t.value}`} verbatim title={`${t.key} ${t.value}`} className="max-w-full">
                <span className="truncate">{t.key} {t.value}</span>
              </Tag>
            ))}
            {row.task && (
              <Link to={taskHref(row.task)} className="text-body text-accent-text hover:underline">open task ↗</Link>
            )}
          </span>
        )}
      </div>
    </div>
  );
}

function EventRow({ row, compact = false }: { row: WorkflowTimelineEvent; compact?: boolean }) {
  if (compact) {
    if (row.event === 'branch_finished') return null; // the lane header already says it
    const lock = row.event === 'lock_waiting';
    return (
      <div data-event={row.event} className="flex items-baseline gap-sm">
        <span className="inline-flex translate-y-px"><StatusDot size="md" hollow color="fg-faint" /></span>
        <span className={`min-w-0 break-words text-body ${lock ? 'text-fg' : 'text-fg-muted'}`}>{row.text}</span>
      </div>
    );
  }
  if (row.event === 'fan_joined') {
    const bad = (row.failed ?? []).length > 0;
    return (
      <div data-event={row.event} data-join={bad ? 'failed' : 'passed'}
           className="grid grid-cols-[3rem_0.5rem_minmax(0,1fr)] items-baseline gap-x-md">
        <span className="font-mono text-body text-fg-faint">{clockText(row.started_at)}</span>
        <span className="inline-flex translate-y-px">
          <StatusDot size="md" color={bad ? 'error' : 'ok'} label={bad ? 'Failed' : 'Done'} />
        </span>
        <span className="break-words text-body font-medium"
              style={{ color: bad ? 'var(--error)' : undefined }}>{row.text}</span>
      </div>
    );
  }
  return (
    <div data-event={row.event}
         className="grid grid-cols-[3rem_0.5rem_minmax(0,1fr)] items-baseline gap-x-md">
      <span className="font-mono text-body text-fg-faint">{clockText(row.started_at)}</span>
      <span className="inline-flex translate-y-px"><StatusDot size="md" hollow color="fg-faint" /></span>
      <span className="break-words text-body text-fg-muted">{row.text}</span>
    </div>
  );
}

function LaneBody({ lane, now }: { lane: WorkflowFanLane; now: number }) {
  return (
    <div className="flex min-w-0 flex-col gap-md">
      {lane.rows.map((r, i) => <RowView key={i} row={r} now={now} compact />)}
      {lane.state === 'waiting-lock' && !lane.rows.some((r) => r.type === 'event' && r.event === 'lock_waiting') && (
        <span className="text-body text-fg-muted">Waiting for the merge</span>
      )}
      {lane.error && lane.state === 'failed' && !lane.rows.some((r) => r.type === 'step' && r.state === 'failed' && r.error) && (
        <span className="whitespace-pre-wrap break-words text-body" style={{ color: 'var(--error)' }}>{lane.error}</span>
      )}
    </div>
  );
}

function LaneHead({ lane }: { lane: WorkflowFanLane }) {
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-xs gap-y-3xs">
      <StatusDot size="md" color={laneToken(lane.state)} hollow={lane.state === 'waiting-lock'} />
      <span className="min-w-0 break-words text-body font-semibold text-fg">{laneTitle(lane)}</span>
      <span className="shrink-0 text-body text-fg-muted">{laneWord(lane.state)}</span>
    </span>
  );
}

function FanBlock({ row, now }: { row: WorkflowTimelineFan; now: number }) {
  const wide = useWideColumns();
  return (
    <div data-fan={row.step} data-fan-layout={wide ? 'columns' : 'stacked'} className="flex flex-col gap-md">
      <div className="grid grid-cols-[3rem_0.5rem_minmax(0,1fr)_auto] items-baseline gap-x-md">
        <span className="font-mono text-body text-fg-faint">{clockText(row.started_at)}</span>
        <span className="inline-flex translate-y-px"><StatusDot size="md" hollow color="accent" /></span>
        <span className="min-w-0 text-body font-medium text-fg">
          Side by side: {row.lanes.length} branches
          <span className="text-fg-faint"> · {fanSummary(row).split(' · ').slice(1).join(' · ')}</span>
        </span>
        <span className="font-mono text-body text-fg-muted">{lengthOf({ ...row, state: row.state === 'running' ? 'running' : '' }, now)}</span>
      </div>
      {wide ? (
        <div className="grid gap-md" style={{ gridTemplateColumns: `repeat(${Math.max(row.lanes.length, 1)}, minmax(0, 1fr))` }}>
          {row.lanes.map((l) => (
            <Card key={l.branch} size="compact" data-lane={l.branch} data-lane-state={l.state} className="flex flex-col gap-md">
              <LaneHead lane={l} />
              <LaneBody lane={l} now={now} />
            </Card>
          ))}
        </div>
      ) : (
        <div className="flex flex-col gap-md">
          {row.lanes.map((l) => (
            <Card key={l.branch} size="compact" data-lane={l.branch} data-lane-state={l.state}>
              <Disclosure title={<LaneHead lane={l} />} defaultOpen={l.state !== 'done'}>
                <LaneBody lane={l} now={now} />
              </Disclosure>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}

function RowView({ row, now, compact = false }: { row: WorkflowTimelineRow; now: number; compact?: boolean }) {
  if (row.type === 'step') return <StepRow row={row} now={now} compact={compact} />;
  if (row.type === 'fan') return <FanBlock row={row} now={now} />;
  return <EventRow row={row} compact={compact} />;
}

export function Timeline({ rows, now, focusStep }: {
  rows: WorkflowTimelineRow[]; now: number;
  /** a step to scroll to once drawn (the graph's node click) */
  focusStep?: string | null;
}) {
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!focusStep || !root.current) return;
    const hits = root.current.querySelectorAll<HTMLElement>(`[data-step="${CSS.escape(focusStep)}"]`);
    hits[hits.length - 1]?.scrollIntoView?.({ block: 'center' });
  }, [focusStep]);
  const items = groupByPhase(rows);
  return (
    <div ref={root} className="flex flex-col gap-lg" data-timeline>
      {items.map((it) => it.kind === 'phase' ? (
        <div key={`phase:${it.phase}:${it.total_s}`} data-phase={it.phase}
             className="mt-md flex items-baseline justify-between gap-md">
          <span className="text-body font-semibold text-fg">{it.phase}</span>
          <span className="font-mono text-body text-fg-muted">{durationText(it.total_s)}</span>
        </div>
      ) : <RowView key={it.key} row={it.row} now={now} />)}
    </div>
  );
}
