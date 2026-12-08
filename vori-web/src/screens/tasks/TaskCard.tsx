/**
 * The board card (tasks-board design §5.1): `Card` at `size="compact"`, title
 * clean of markdown and up to two lines, then the meta line; the project line
 * and a fourth only when there is something to say (equal heights are given up).
 *
 *   ● Fix relay reconnect                ▶        title, up to two lines
 *   [specialist]  Running · 12m                    executor + the outcome word
 *   Website                                        project (only when there is one)
 *   “Which token should I use?”                    blocked question / checking /
 *                                                  pause reason, clamped to 2
 *
 * The meta line never wraps: executor, outcome word, then at most one extra
 * fact (`3 dirty`, or `↑ high`). Accents keep their meaning — blocked is the
 * 3px accent edge and tint, failed / cancelled / orphaned the 3px error edge,
 * an unseen finish the ok-tinted border and dot. The whole card is one button;
 * ▶ / ☐ show on hover and focus on desktop, always on touch. Edit and delete
 * live in the detail (delete in its ⋯ menu); ▶ only opens the run confirm.
 */

import { CategoryChip } from './category';
import { plainTitle } from './plainTitle';
import { Play } from 'lucide-react';
import type { AgentRecord } from 'vori-types';
import { Card } from '../../components/Card';
import { IconButton } from '../../components/IconButton';
import { ICON } from '../../components/icons';
import { pendingAct } from '../../components/pendingAction';
import { useWired } from '../../store/wired';
import { useCanRun } from './runTask';
import { OutcomeIcon, outcomeNote, outcomeOf } from './outcome';
import {
  ExecutorChip, RunningDot, ago, doneGroup, isPaused, lane, pausedPhrase, unseen,
} from './shared';

/** the one time fact beside the outcome word */
function timeFact(r: AgentRecord): string {
  if (r.status === 'queued') {
    if (r.due) return `due ${r.due}`;
    return r.queued_at ? ago(r.queued_at) : '';
  }
  const l = lane(r);
  if (l === 'blocked') return ago(r.blocked_since || r.updated_at);
  if (l === 'running') return isPaused(r) ? '' : ago(r.spawned_at);
  return ago(r.terminal_at || r.done_at || r.updated_at);
}

export function TaskCard({ r, onOpen, phone, onRun, projectName, draggable, onDragStart, plainExecutor }: {
  r: AgentRecord;
  /** Backlog's loose-task reorder, until its rows replace this card */
  draggable?: boolean;
  onDragStart?: (e: React.DragEvent) => void;
  /** accepted and ignored: edit lives in the detail now */
  onEdit?: () => void;
  onMoveUp?: () => void;
  onMoveDown?: () => void;
  hideSource?: boolean;
  onOpen: () => void;
  phone?: boolean;
  /** ▶ never fires a run itself — it asks the caller to start the run flow */
  onRun: () => void;
  /** closed-work columns are narrow: leave out the chip for the default assistant,
   *  so the outcome word beside it is not cut short. A reminder or another
   *  executor still names itself. */
  plainExecutor?: boolean;
  /** the project's display name; the slug stands in when it is not given */
  projectName?: string;
}) {
  const canRun = useCanRun(r);
  const doneWired = useWired({ acts: ['task_done'] });
  const l = lane(r);
  const me = r.executor === 'me';
  const fresh = unseen(r);
  const title = plainTitle(r.title || r.label);
  const out = outcomeOf(r);
  const note = outcomeNote(r);
  const when = timeFact(r);
  const extra = (r.dirty_files ?? 0) > 0
    ? { text: `${r.dirty_files} dirty`, color: 'var(--speaking)' }
    : r.priority === 'high' && r.status === 'queued'
      ? { text: '↑ high', color: 'var(--fg-muted)' }
      : null;
  const project = projectName || r.project_slug || '';
  const fourth = l === 'blocked' && r.question ? `“${r.question}”`
    : l === 'running' && r.checking ? `Ginu is checking… ${r.checking}`
    : isPaused(r) ? pausedPhrase(r) : '';

  const style: React.CSSProperties = {};
  if (l === 'blocked') {
    // needs-you: the ONLY loud element
    style.borderLeft = '3px solid var(--accent)';
    style.background = 'var(--accent-bg)';
  } else if (l === 'done' && doneGroup(r) === 'failed') {
    // a failure or cancellation stays flagged, never dimmed
    style.borderLeft = '3px solid var(--error)';
  } else if (fresh) {
    style.borderColor = 'color-mix(in srgb, var(--ok) 45%, var(--line))';
  }

  // desktop: the actions wait for hover or focus; touch has no hover
  const reveal = phone ? '' : 'md:opacity-0 md:group-focus-within:opacity-100 md:group-hover:opacity-100';
  const stop = (e: { stopPropagation: () => void }) => e.stopPropagation();

  return (
    <Card
      size="compact"
      role="group"
      aria-label={title}
      draggable={draggable}
      onDragStart={onDragStart}
      onClick={onOpen}
      data-unseen={fresh ? '' : undefined}
      className="group flex cursor-pointer flex-col gap-2xs"
      style={style}
    >
      <div className="flex min-w-0 items-center gap-xs">
        {fresh && (
          <span aria-label="not yet viewed" className="inline-block shrink-0 rounded-pill"
                style={{ width: 6, height: 6, background: 'var(--ok)' }} />
        )}
        {/* the one control that opens the card: a real button, a sibling of the
            run/done action rather than its parent. Its click bubbles to the card. */}
        <button type="button" className="min-w-0 flex-1 cursor-pointer text-left">
          <span className="line-clamp-2 text-subhead text-fg">{title}</span>
        </button>
        <span className={`flex shrink-0 items-center gap-3xs ${reveal}`}>
          {r.status === 'queued' && (me ? (
            <IconButton variant="ghost" size="compact" label={`done: ${title}`} disabled={!doneWired.wired}
                        onClick={(e) => { stop(e); return pendingAct('task_done', { label: r.label }); }}>
              <span aria-hidden>☐</span>
            </IconButton>
          ) : (
            <IconButton variant="ghost" size="compact" label={`run ${title} now`} disabled={!canRun}
                        onClick={(e) => { stop(e); onRun(); }}>
              <Play aria-hidden size={ICON.micro} strokeWidth={1.5} />
            </IconButton>
          ))}
        </span>
      </div>
      <div className="flex min-w-0 items-center gap-sm overflow-hidden text-body text-fg-faint">
        {!(plainExecutor && (r.executor || r.role || 'assistant') === 'assistant') && <ExecutorChip r={r} />}
        <span className="inline-flex min-w-0 items-center gap-2xs" style={{ color: out.color }} title={note}>
          {l === 'running' && !isPaused(r) ? <RunningDot /> : <OutcomeIcon r={r} />}
          <span className="truncate">{out.label}{when ? ` · ${when}` : ''}</span>
        </span>
        {extra && <span className="shrink-0" style={{ color: extra.color }}>{extra.text}</span>}
      </div>
      {/* only when there is something to say: no blank line */}
      {(project || r.category) && (
        <span className="flex min-w-0 items-center gap-xs text-body text-fg-faint">
          {project && <span className="min-w-0 truncate">{project}</span>}
          <CategoryChip r={r} />
        </span>
      )}
      {fourth && (
        <span className="line-clamp-2 text-body text-fg-muted">{fourth}</span>
      )}
    </Card>
  );
}
