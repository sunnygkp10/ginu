/**
 * The one status word for a task (tasks-board design §5.3). The server decides
 * it (`tasks.outcome`, carried as `AgentRecord.outcome`); the browser shows it
 * and never re-derives it from status + delivery. Cards, rows, the detail and
 * History all read it from here, so one task reads the same everywhere.
 *
 * A record from a server that predates `outcome` falls back to the plain status
 * word — never a guess about the merge, which is the whole reason the server
 * owns it.
 */

import { Ban, Check, CircleAlert, CircleDashed, CirclePause, GitMerge, GitPullRequest, Loader, X } from 'lucide-react';
import type { AgentRecord } from 'vori-types';
import { ICON } from '../../components/icons';

export interface OutcomeSpec { label: string; color: string }

const OUTCOME: Record<string, OutcomeSpec> = {
  queued: { label: 'Queued', color: 'var(--fg-muted)' },
  running: { label: 'Running', color: 'var(--thinking)' },
  /** a finished lane a follow-up reopened (lane reuse) */
  resumed: { label: 'Resumed', color: 'var(--thinking)' },
  paused: { label: 'Paused', color: 'var(--accent-text)' },
  blocked: { label: 'Blocked', color: 'var(--accent-text)' },
  awaiting_review: { label: 'Awaiting review', color: 'var(--speaking)' },
  merged_release: { label: 'Merged to release', color: 'var(--ok)' },
  merged_main: { label: 'Merged to main', color: 'var(--ok)' },
  no_changes: { label: 'No changes', color: 'var(--fg-muted)' },
  finished: { label: 'Finished', color: 'var(--fg-muted)' },
  failed: { label: 'Failed', color: 'var(--error)' },
  cancelled: { label: 'Cancelled', color: 'var(--error)' },
  orphaned: { label: 'Orphaned', color: 'var(--error)' },
  done: { label: 'Done', color: 'var(--fg-muted)' },
};

/** the key to read when the record has no `outcome` (an older server) */
function fallbackKey(r: AgentRecord): string {
  if (r.status === 'parked' && r.paused_reason) return 'paused';
  if (r.status === 'spawned') return 'running';
  return r.status;
}

export function outcomeKey(r: AgentRecord): string {
  return r.outcome || fallbackKey(r);
}

export function outcomeOf(r: AgentRecord): OutcomeSpec {
  const key = outcomeKey(r);
  return OUTCOME[key] ?? { label: key ? key.charAt(0).toUpperCase() + key.slice(1) : 'Unknown', color: 'var(--fg-muted)' };
}

/** the sentence behind a merge word: where the proof came from, or the branch
 *  it landed in — the tooltip, so the word is never a bare claim */
export function outcomeNote(r: AgentRecord): string | undefined {
  const key = outcomeKey(r);
  if (key === 'merged_release' || key === 'merged_main') {
    const branch = r.delivery_branch ? `in ${r.delivery_branch}` : '';
    return [branch, r.delivery_note].filter(Boolean).join(' — ') || undefined;
  }
  return r.delivery_note || undefined;
}

/** the second cue per state — colour is never alone */
export function OutcomeIcon({ r }: { r: AgentRecord }) {
  const key = outcomeKey(r);
  const style = { color: outcomeOf(r).color };
  const p = { size: ICON.micro, strokeWidth: 1.5, style, 'aria-hidden': true } as const;
  switch (key) {
    case 'queued': return <CircleDashed {...p} />;
    case 'running':
    case 'resumed': return <Loader {...p} />;
    case 'paused':
    case 'blocked': return <CirclePause {...p} />;
    case 'awaiting_review': return <GitPullRequest {...p} />;
    case 'merged_release':
    case 'merged_main': return <GitMerge {...p} />;
    case 'failed': return <X {...p} />;
    case 'cancelled': return <Ban {...p} />;
    case 'orphaned': return <CircleAlert {...p} />;
    case 'no_changes':
    case 'finished':
    case 'done': return <Check {...p} />;
    default: return <CircleDashed {...p} />;
  }
}
