/**
 * The task detail (tasks-board design §5.2): ONE component in two shells — the
 * Backlog's right pane, and the dialog every other surface opens (Board,
 * History, Home, the bell). It replaces the old popup body and the edit modal:
 * a queued task's title, description, executor, priority and due are edited
 * in place here.
 *
 * Top to bottom: the status line (a dot and the server's outcome word on the
 * left; Run or Done and a ⋯ menu on the right), the title, the properties
 * (assigned to, priority, due, category, project), the description (the
 * brief, hidden when it only repeats the title), and — once it has run — the
 * run: result, branch and commits, the log, the review, the panel, Resume.
 * Comments are a later section of this same column.
 *
 * The properties read first and edit on request (`InlineField`). Only a
 * queued task's executor, priority and due can be changed (the server's
 * `edit_queued`), so on a running or finished task those rows are plain text
 * with no pencil; the category tag can change in any state. The id is in the
 * ⋯ menu as "Copy ID".
 */

import { CategoryPicker } from './category';
import { InlineField } from '../../components/InlineField';
import { Link, useNavigate } from 'react-router-dom';
import {
  Calendar, CalendarClock, CircleHelp, Clock, Flag, Folder, GitBranch, Inbox, MoreHorizontal, Pause, Play,
  RotateCcw, ShieldCheck, Tag, TriangleAlert, User,
} from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { AgentRecord } from 'vori-types';
import { Dialog } from '../../components/Dialog';
import { Divider } from '../../components/Divider';
import { Button } from '../../components/Button';
import { AnchoredPopover } from '../../components/AnchoredPopover';
import { Dropdown } from '../../components/Dropdown';
import { TextArea, TextField } from '../../components/Field';
import { IconButton } from '../../components/IconButton';
import { LoadingLine } from '../../components/Loaders';
import { ICON } from '../../components/icons';
import { pendingAct } from '../../components/pendingAction';
import { connection } from '../../connection/connection';
import MarkdownView from '../../scratchpad/MarkdownView';
import { normaliseBrief } from './briefText';
import { plainTitle } from './plainTitle';
import { markUserGesture } from '../../scratchpad/occupant';
import { useWired } from '../../store/wired';
import { useWiredStore } from '../../store/wired';
import { usePermissions, useProjects } from '../../store/slices';
import { useLive } from '../../store/live';
import { ginuCount } from '../settings/permissionActivity';
import { AgentHeaderLine } from '../agents/AgentPanel';
import { useCanRun } from './runTask';
import { OutcomeIcon, outcomeNote, outcomeOf } from './outcome';
import {
  ConfirmDeleteTaskModal, RunningDot, ago, isPaused, lane, pausedPhrase,
  resumablePhrase, reviewable, runIdOf, span, useExecutorOptions, whenAt,
} from './shared';

interface Comment { id: string | number; at: number; by: string; text: string }

/** Comments (§5.2, Q3): any state, newest last. Under a queued agent task they
 *  are handed to the agent with the brief when it runs. */
function Comments({ r }: { r: AgentRecord }) {
  const wired = useWired({ acts: ['task_comment'] });
  const served = useWiredStore((s) => s.queries?.has('task.comments') ?? false);
  const [rows, setRows] = useState<Comment[]>([]);
  const [draft, setDraft] = useState('');
  const [why, setWhy] = useState('');
  const [focused, setFocused] = useState(false);
  const count = r.comment_count ?? 0;

  useEffect(() => {
    setRows([]); setDraft(''); setWhy('');
  }, [r.label]);
  // the thread follows the record's own count, so a comment added elsewhere appears
  useEffect(() => {
    if (!served) return;
    let live = true;
    Promise.resolve(connection.query<{ comments?: Comment[] }>('task.comments', { label: r.label }))
      .then((d) => { if (live && Array.isArray(d?.comments)) setRows(d.comments); })
      .catch(() => {});
    return () => { live = false; };
  }, [r.label, count, served]);

  if (!wired.wired) return null;
  const send = () => {
    const text = draft.trim();
    if (!text) return;
    return pendingAct('task_comment', { label: r.label, text }, (ok, whyNot, data) => {
      if (!ok) { setWhy(whyNot || 'Could not add the comment.'); return; }
      setWhy(''); setDraft('');
      const row = (data as { comment?: Comment } | undefined)?.comment;
      if (row) setRows((cur) => (cur.some((c) => c.id === row.id) ? cur : [...cur, row]));
    });
  };
  return (
    <>
      {/* a short, centred rule between the item and its thread, with room on both sides */}
      <Divider placement="rail" className="my-xl" />
    <section aria-label="Comments" className="flex flex-col gap-sm">
      <h3 className="text-label font-medium uppercase text-fg-faint">Comments{rows.length > 0 ? ` (${rows.length})` : ''}</h3>
      {rows.length > 0 && (
        <ul className="flex flex-col gap-sm">
          {rows.map((c) => (
            <li key={c.id} className="flex flex-col gap-3xs">
              <span className="text-body text-fg-faint">{c.by || 'you'} · {whenAt(c.at)}</span>
              <span className="whitespace-pre-wrap text-body text-fg">{c.text}</span>
            </li>
          ))}
        </ul>
      )}
      <TextArea value={draft} rows={focused || draft ? 3 : 1} aria-label="Add a comment" placeholder="Add a comment…"
                onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
                onChange={(e) => setDraft(e.target.value)} className="resize-none"
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void send(); }
                }} />
      {why && <span role="alert" className="text-body" style={{ color: 'var(--error)' }}>{why}</span>}
      {draft.trim() && (
        <div>
          <Button variant="secondary" size="compact" onClick={() => { void send(); }}>Comment</Button>
        </div>
      )}
    </section>
    </>
  );
}

/** the properties list's icons: one small mark per row, all the same size */
const rowIcon = (Icon: typeof User) => <Icon size={ICON.control} strokeWidth={1.5} />;

const cap = (w: string) => w.charAt(0).toUpperCase() + w.slice(1);

const PRIORITIES = [
  { value: 'low', label: 'Low' }, { value: 'normal', label: 'Normal' }, { value: 'high', label: 'High' },
];

/** a small ⋯ menu on the shared popover: Copy ID, Delete, and Cancel while live */
function TaskMenu({ r, onCancel, onDelete, cancelArmed }: {
  r: AgentRecord; onCancel?: () => void; onDelete?: () => void; cancelArmed: boolean;
}) {
  const anchor = useRef<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const toast = useLive((s) => s.toast);
  const copyId = () => {
    setOpen(false);
    Promise.resolve(navigator.clipboard?.writeText(r.label))
      .then(() => toast('Task ID copied.'))
      .catch(() => toast('Could not copy the task ID.', true));
  };
  const item = 'vori-tap-min flex w-full items-center rounded-sm px-sm py-xs text-left text-body transition hover:bg-hover';
  return (
    <>
      <IconButton ref={anchor} variant="ghost" size="compact" label={`more actions for ${r.title || r.label}`}
                  aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <MoreHorizontal aria-hidden size={ICON.control} strokeWidth={1.5} />
      </IconButton>
      <AnchoredPopover anchor={anchor} open={open} minWidth={180}
        onClose={(reason) => { setOpen(false); if (reason === 'escape') anchor.current?.focus(); }}>
        <div role="menu" aria-label="task actions" className="flex flex-col">
          <button role="menuitem" type="button" className={item} onClick={copyId}>Copy ID</button>
          {onCancel && (
            <button role="menuitem" type="button" className={`${item} text-error`}
                    onClick={() => { onCancel(); if (cancelArmed) setOpen(false); }}>
              {cancelArmed ? 'Sure? Cancel task' : 'Cancel task'}
            </button>
          )}
          {onDelete && (
            <button role="menuitem" type="button" className={`${item} text-error`}
                    onClick={() => { setOpen(false); onDelete(); }}>
              Delete
            </button>
          )}
        </div>
      </AnchoredPopover>
    </>
  );
}

export function TaskDetail({ r, onClose, onOpenLog, onRun, dialog, open = true }: {
  r: AgentRecord;
  /** closes the shell the detail sits in; the dialog shell shows a × for it */
  onClose: () => void;
  onOpenLog: (runId: string) => void;
  /** Run, from the status line (the caller owns how a run is started) */
  onRun: (label: string) => void;
  /** the dialog shell: drawn on the app's one `Dialog` — the status line is
   *  its header band, the run's action row its footer band */
  dialog?: boolean;
  /** dialog only: whether the dialog is showing (drives its exit motion) */
  open?: boolean;
}) {
  const navigate = useNavigate();
  const seenWired = useWired({ acts: ['task_seen'] });
  const reviewWired = useWired({ acts: ['review_open'] });
  const editWired = useWired({ acts: ['task_edit'] });
  const canRun = useCanRun(r);
  const executorOptions = useExecutorOptions();
  const recent = usePermissions((s) => s.data.recent);
  const [cancelArm, setCancelArm] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [fullTask, setFullTask] = useState('');
  const [titleDraft, setTitleDraft] = useState<string | null>(null);
  const [descDraft, setDescDraft] = useState<string | null>(null);
  const [why, setWhy] = useState('');
  const [promptReady, setPromptReady] = useState(false);

  const queued = r.status === 'queued';
  const l = lane(r);
  const me = r.executor === 'me';
  const closed = l === 'done';
  const agentRun = closed && r.status !== 'done';
  const out = outcomeOf(r);
  const decided = ginuCount(recent, r.label);
  const project = r.project_slug ?? '';
  const projectName = (useProjects((st) => st.data?.projects) ?? []).find((p) => p.slug === project)?.name || project;
  const categoryWired = useWired({ acts: ['task_category'] });
  // the server edits a queued task's executor, priority and due, and no other's
  const canEdit = queued && editWired.wired;

  // a new task never inherits the previous one's drafts or armed cancel
  useEffect(() => {
    setCancelArm(false); setTitleDraft(null); setDescDraft(null); setWhy(''); setFullTask('');
    setPromptReady(false);
    // the agents slice clips the brief to 400 chars; the description wants all of it
    connection.act('task_prompt', { label: r.label }, (ok, _w, data) => {
      const full = (data as { prompt?: string } | undefined)?.prompt;
      if (ok && typeof full === 'string') setFullTask(full);
      setPromptReady(true);   // an older backend falls back to the clipped text
    });
  }, [r.label]);

  // opening the detail is one of the two user actions that acknowledge a
  // finish — once per label, never for an open task
  const wantSeen = closed && !r.seen_at && seenWired.wired;
  useEffect(() => {
    if (wantSeen) connection.act('task_seen', { label: r.label });
  }, [wantSeen, r.label]);

  const edit = (fields: Record<string, unknown>, done?: () => void) =>
    pendingAct('task_edit', { label: r.label, ...fields }, (ok, whyNot) => {
      if (ok) { setWhy(''); done?.(); } else setWhy(whyNot || 'Could not save.');
    });

  const armedCancel = () => {
    if (!cancelArm) {
      setCancelArm(true);
      setTimeout(() => setCancelArm(false), 3000);
      return;
    }
    return pendingAct('task_cancel', { label: r.label }, (ok) => { if (ok) onClose(); });
  };
  const live = l === 'running' || l === 'blocked';
  const brief = fullTask || r.task;
  const flat = (t: string) => plainTitle(t).replace(/[\s.]+$/, '').toLowerCase();
  const repeatsTitle = !!brief && flat(brief) === flat(r.title || r.label);
  const executorList = executorOptions.some((o) => o.value === (r.executor || r.role))
    ? executorOptions
    : [...executorOptions, { value: r.executor || r.role || 'assistant', label: r.executor || r.role || 'assistant' }];

  const resultText = () => {
    let text = r.summary;
    if (r.status === 'cancelled') text = `cancelled by you at ${whenAt(r.updated_at)}`;
    else if (r.status === 'failed' && !text) text = (r.result || '').slice(-300);
    else if (!text) text = r.result;
    return text || '(no handover recorded)';
  };

  const fact = (k: string, v: ReactNode, Icon?: typeof User) => (
    <>
      <span className="flex min-w-0 items-center gap-sm font-sans text-fg-muted">
        {Icon && <span aria-hidden className="flex shrink-0 text-fg-faint">{rowIcon(Icon)}</span>}
        <span className="min-w-0 truncate">{k}</span>
      </span>
      <span className="min-w-0 break-words">{v}</span>
    </>
  );

  const statusLine = (
    <>
        <span title={outcomeNote(r)} className="inline-flex shrink-0 items-center gap-xs text-body font-medium"
              style={{ color: out.color }}>
          {l === 'running' && !isPaused(r) ? <RunningDot /> : <OutcomeIcon r={r} />}
          {out.label}
        </span>
        <span className="flex-1" />
        {queued && !me && (
          <Button variant="primary" size="compact" disabled={!canRun} onClick={() => onRun(r.label)}>
            <span className="flex items-center gap-xs"><Play aria-hidden size={ICON.micro} strokeWidth={1.5} />Run</span>
          </Button>
        )}
        {queued && me && (
          <Button variant="primary" size="compact"
                  onClick={() => pendingAct('task_done', { label: r.label }, (ok) => { if (ok) onClose(); })}>
            ✓ Done
          </Button>
        )}
        <TaskMenu r={r} cancelArmed={cancelArm}
                  onCancel={live || r.status === 'orphaned' ? armedCancel : undefined}
                  onDelete={queued || closed ? () => setDeleting(true) : undefined} />
    </>
  );

  const hasActions = agentRun || live || r.status === 'orphaned';
  const actions = (
    <div className="flex flex-wrap items-center gap-sm">
                {agentRun && (
                  <Button variant="primary" size="compact" onClick={() => { onClose(); onOpenLog(runIdOf(r)); }}>
                    Open agent log
                  </Button>
                )}
                {agentRun && reviewable(r) && (
                  <Button variant="secondary" size="compact" disabled={!reviewWired.wired}
                          onClick={() => {
                            markUserGesture();
                            return pendingAct('review_open', { agent: r.label }, (ok) => { if (ok) { onClose(); navigate('/'); } });
                          }}>
                    Open review
                  </Button>
                )}
                {live && (
                  <Button variant="primary" size="compact"
                          onClick={() => {
                            markUserGesture();   // a click: the panel enters with motion
                            return pendingAct('task_show', { label: r.label }, (ok) => { if (ok) { onClose(); navigate('/'); } });
                          }}>
                    Open agent panel
                  </Button>
                )}
                {r.status === 'orphaned' && (
                  <Button variant="primary" size="compact"
                          onClick={() => pendingAct('task_resume', { label: r.label }, (ok) => { if (ok) onClose(); })}>
                    Resume from its branch
                  </Button>
                )}
              </div>
  );

  const headerLine = !me && l !== null && l !== 'done' && !queued ? <AgentHeaderLine rec={r} /> : null;

  const bodyBlocks = (
    <>
        {/* the ONE body of a task: details, description, the run, comments. The pane (Backlog)
            and the dialog (History, Board, Home, the bell) both draw exactly this */}
        <div className="flex flex-col gap-lg" data-testid="task-details">
          {/* 2. title */}
          {titleDraft !== null ? (
            <TextField autoFocus value={titleDraft} aria-label="title"
                       onChange={(e) => setTitleDraft(e.target.value)}
                       onBlur={() => setTitleDraft(null)}
                       onKeyDown={(e) => {
                         if (e.key === 'Escape') { e.stopPropagation(); setTitleDraft(null); }
                         if (e.key === 'Enter' && titleDraft.trim()) {
                           e.preventDefault();
                           void edit({ title: titleDraft.trim() }, () => setTitleDraft(null));
                         }
                       }} />
          ) : queued && editWired.wired ? (
            <button type="button" onClick={() => setTitleDraft(r.title || r.label)}
                    aria-label={`edit title: ${r.title || r.label}`}
                    className="rounded-sm text-left text-title font-semibold text-fg hover:bg-hover">
              {plainTitle(r.title || r.label)}
            </button>
          ) : (
            <h2 className="text-title font-semibold text-fg">{plainTitle(r.title || r.label)}</h2>
          )}

          {/* 3. the filing: each control carries its name */}
          <section aria-label="Properties" className="flex flex-col gap-3xs">
            <h3 className="pb-2xs text-label font-medium uppercase text-fg-faint">Details</h3>
            <InlineField label="Assigned to" icon={rowIcon(User)} value={r.executor || r.role || 'assistant'} mono
                         editable={canEdit}
                         editor={({ close }) => (
                           <Dropdown aria-label="executor" mono className="w-40" value={r.executor || r.role || 'assistant'}
                                     options={executorList} onChange={(v) => { void edit({ role: v }); close(); }} />
                         )} />
            <InlineField label="Priority" icon={rowIcon(Flag)} value={cap(r.priority || 'normal')} editable={canEdit}
                         editor={({ close }) => (
                           <Dropdown aria-label="priority" className="w-28" value={r.priority ?? 'normal'} options={PRIORITIES}
                                     onChange={(v) => { void edit({ priority: v }); close(); }} />
                         )} />
            <InlineField label="Due" icon={rowIcon(CalendarClock)} value={r.due || ''} mono editable={canEdit}
                         editor={({ close }) => (
                           <TextField type="date" mono aria-label="due date" defaultValue={r.due || ''}
                                      key={`${r.label}-${r.due}`} className="w-44"
                                      onBlur={(e) => { if (e.target.value !== (r.due || '')) void edit({ due: e.target.value }); }}
                                      onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); close(); } }} />
                         )} />
            <InlineField label="Category" icon={rowIcon(Tag)} value={r.category || ''} editable={categoryWired.wired}
                         editor={({ close }) => <CategoryPicker r={r} onDone={close} />} />
            <InlineField label="Project" icon={rowIcon(Folder)} editable={false} emptyLabel="None"
                         value={project
                           ? <Link to={`/work/projects/${encodeURIComponent(project)}`} className="text-accent underline underline-offset-4">{projectName}</Link>
                           : ''} />
            {queued && !!r.queued_at && (
              <InlineField label="Added" icon={rowIcon(Calendar)} editable={false} value={`${ago(r.queued_at)} ago`} />
            )}
          </section>

          {why && <span role="alert" className="whitespace-pre-line text-body" style={{ color: 'var(--error)' }}>{why}</span>}

          {/* 3. description — the brief; nothing to say when it is only the title again */}
          {repeatsTitle && descDraft === null ? (
            canEdit && (
              <div>
                <Button variant="ghost" size="compact" disabled={!promptReady} onClick={() => setDescDraft(brief)}>
                  {me ? 'Add a note' : 'Add a description'}
                </Button>
              </div>
            )
          ) : (
          <section aria-label={me ? 'Note' : 'Description'} className="flex flex-col gap-xs">
            <div className="flex items-center gap-md">
              <h3 className="text-label font-medium uppercase text-fg-faint">{me ? 'Note' : 'Description'}</h3>
              {queued && editWired.wired && descDraft === null && (
                <Button variant="ghost" size="compact" disabled={!promptReady}
                        onClick={() => setDescDraft(brief)}>Edit</Button>
              )}
            </div>
            {descDraft !== null ? (
              <>
                <TextArea value={descDraft} aria-label={me ? 'note' : 'description'} rows={6} mono
                          onChange={(e) => setDescDraft(e.target.value)} className="resize-none" />
                <div className="flex gap-sm">
                  <Button variant="primary" size="compact" onClick={() => { void edit({ prompt: descDraft.trim() }, () => setDescDraft(null)); }}>Save</Button>
                  <Button variant="ghost" size="compact" onClick={() => setDescDraft(null)}>Cancel</Button>
                </div>
              </>
            ) : !promptReady && !r.task ? (
              <LoadingLine>Loading the brief…</LoadingLine>
            ) : brief ? (
              <MarkdownView text={normaliseBrief(brief)} />
            ) : (
              <span className="text-body text-fg-faint">No description.</span>
            )}
          </section>
          )}

          {/* 4. the run — only once it has run */}
          {!queued && (
            <section aria-label="Run" className="flex flex-col gap-sm">
              <h3 className="text-label font-medium uppercase text-fg-faint">Run</h3>
              {agentRun && <div className="text-body text-fg">{resultText()}</div>}
              <div className="grid grid-cols-[132px_1fr] items-center gap-x-lg gap-y-2xs font-mono text-body text-fg-muted">
                {!me && fact('branch', <>{r.branch || '—'}{(r.commits ?? 0) > 0 ? ` · ${r.commits} ${closed ? `commit${r.commits === 1 ? '' : 's'}` : 'ahead'}` : ''}</>, GitBranch)}
                {!me && (r.dirty_files ?? 0) > 0 && fact('uncommitted', (
                  <span style={{ color: 'var(--speaking)' }}>
                    {r.dirty_files} files{closed ? '' : ' — the harness could not commit these'}
                  </span>), TriangleAlert)}
                {isPaused(r) && fact('paused', pausedPhrase(r).replace(/^paused: /, ''), Pause)}
                {agentRun && fact(r.status, <>{whenAt(r.updated_at)}{span(r.spawned_at, r.updated_at) ? ` · ${span(r.spawned_at, r.updated_at)} total` : ''}</>, Clock)}
                {l === 'blocked' && fact('asked', `${ago(r.blocked_since || r.updated_at)} ago`, CircleHelp)}
                {closed && !!resumablePhrase(r) && fact('reopen', resumablePhrase(r).replace(/^Can be reopened /, ''), RotateCcw)}
                {r.source && fact('from', r.source, Inbox)}
                {decided > 0 && fact('permissions', (
                  <button type="button" className="text-fg underline-offset-2 hover:underline"
                          onClick={() => { onClose(); navigate(`/settings/permissions?label=${encodeURIComponent(r.label)}`); }}>
                    {decided} {decided === 1 ? 'decision' : 'decisions'} by Ginu →
                  </button>), ShieldCheck)}
              </div>
              {!dialog && actions}
            </section>
          )}

          {/* 5. comments — every state */}
          <Comments r={r} />
        </div>
    </>
  );

  return (
    <>
      {dialog ? (
        <Dialog open={open} onClose={onClose} size="lg" ariaLabel={r.title || r.label}
                closeLabel="close task detail"
                header={<div className="flex flex-wrap items-center gap-sm py-sm">{statusLine}</div>}
                footer={hasActions ? actions : undefined}>
          {headerLine}
          {bodyBlocks}
        </Dialog>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col" data-testid="task-detail">
          <div className="flex shrink-0 flex-wrap items-center gap-sm px-lg py-md">
            {statusLine}
          </div>
          <Divider placement="row" />
          {/* room under the last control for the floating voice pill, which
              VoiceBar publishes as --voice-pill-clear while it is on screen */}
          <div className="min-h-0 flex-1 overflow-y-auto" data-testid="task-detail-body"
               style={{ paddingBottom: 'var(--voice-pill-clear, 0px)' }}>
            {headerLine}
            <div className="px-lg py-lg">
              {bodyBlocks}
            </div>
          </div>
        </div>
      )}
      <ConfirmDeleteTaskModal r={deleting ? r : null} onClose={() => setDeleting(false)} onDeleted={onClose} />
    </>
  );
}
