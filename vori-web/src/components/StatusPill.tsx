/** Status mark (export card header): icon + word in the state colour,
 *  11px mono, medium — no border, no pill. The colours are block 10k's
 *  three families for six states: queued and cancelled dim (--fg-muted,
 *  the icon tells them apart), running is --thinking (working, not
 *  idle), needs-you is the only loud one (--accent), finished moves to
 *  --ok because it carries the merge action, failed is --error.
 * `StatusIcon` is the one icon vocabulary: the agents card
 * header and the focus view's side strip both draw off it now, so they
 * can't drift into showing different glyphs for the same status again.
 * Running/spawned draw the tasks board's own pulsing dot (index.css
 * .vori-task-pulse, reused rather than reinvented) instead of a spinner
 * icon that never actually spins. `StatusMark` carries its own tooltip —
 * the status word plus, when given one, the reason (a blocked card's
 * question). */

import { Ban, Check, CircleDashed, CirclePause, GitMerge, Loader, X } from 'lucide-react';
import type { AgentStatus } from 'vori-types';
import { Tooltip } from './Tooltip';
import { Tag } from './Tag';

export function statusColor(status: AgentStatus): string {
  switch (status) {
    case 'running':
    case 'spawned':
      return 'var(--thinking)';
    case 'blocked':
      return 'var(--accent-text)';
    case 'finished':
      return 'var(--ok)';
    case 'failed':
      return 'var(--error)';
    default:
      return 'var(--fg-muted)';
  }
}

const STATUS_DEFAULT_LABEL: Record<string, string> = {
  queued: 'queued — waiting its turn',
  spawned: 'starting up',
  running: 'running',
  blocked: 'blocked — waiting on you',
  finished: 'finished — ready to merge',
  failed: 'failed',
  cancelled: 'cancelled',
  done: 'done',
};

/** 6px pulsing dot — the tasks board's running motion (index.css
 *  vori-task-pulse), reused so there is one "this is moving" cue. */
function RunningMark({ color }: { color: string }) {
  return (
    <span
      aria-hidden
      className="vori-task-pulse inline-block shrink-0 rounded-pill"
      style={{ width: 6, height: 6, background: color }}
    />
  );
}

export function StatusIcon({ status, size = 11 }: { status: AgentStatus; size?: number }) {
  const color = statusColor(status);
  if (status === 'running' || status === 'spawned') {
    return <RunningMark color={color} />;
  }
  const Icon =
    status === 'blocked' ? CirclePause
    : status === 'finished' ? GitMerge
    : status === 'failed' ? X
    : status === 'cancelled' ? Ban
    : status === 'queued' ? CircleDashed
    : status === 'done' ? Check
    : Loader;
  return <Icon size={size} strokeWidth={1.5} style={{ color }} />;
}

export function StatusMark({ status, reason }: { status: AgentStatus; reason?: string }) {
  const content = reason ? `${status} — ${reason}` : (STATUS_DEFAULT_LABEL[status] ?? status);
  return (
    <Tooltip content={content}>
      <span
        className="inline-flex items-center gap-2xs font-mono text-label font-medium uppercase"
        style={{ color: statusColor(status) }}
      >
        <StatusIcon status={status} />
        {status}
      </span>
    </Tooltip>
  );
}

/** Role pill: tinted border in the thinking colour (export: on-call,
 *  analyst, review all draw the same way). */
export function RolePill({ role }: { role: string }) {
  if (!role) return null;
  return (
    <Tag tone="status" color="thinking">{role}</Tag>
  );
}
