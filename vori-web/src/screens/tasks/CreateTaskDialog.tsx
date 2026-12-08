/**
 * The one create form — title, who does it, brief, project, priority, due — in
 * a dialog, every field labelled, opened by the page header's **New task** on
 * every tab (tasks-board design §4.2,
 * Q9: it replaces the board's inline quick-add card). Always `task_queue`,
 * never `task_run`; the backend's own rule is unchanged (D6): a `high`-priority
 * agent task still spawns the moment it is created, so the button says so.
 *
 * Project is optional. Left empty it is a loose task; chosen (or carried in from
 * a project's Backlog folder) it is one of that project's open `tasks.md` lines
 * (the creation door, task-core §A), so the form asks which line the card is
 * for, and refuses to pretend when every line already has one.
 */

import { useState } from 'react';
import type { WorkProject, WorkTaskRow } from 'vori-types';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Dropdown } from '../../components/Dropdown';
import { TextArea, TextField } from '../../components/Field';
import { Segmented } from '../../components/Segmented';
import { pendingAct } from '../../components/pendingAction';
import { useProjects } from '../../store/slices';
import { useWired } from '../../store/wired';
import { useExecutorOptions } from './shared';

export interface CreateProject {
  slug: string;
  name: string;
  /** the project's open lines that have no card yet */
  lines: WorkTaskRow[];
}

/** the lines of a project a new card can still be for: open, with no card, and bound by id */
const freeLines = (p: WorkProject): WorkTaskRow[] =>
  (p.tasks.rows ?? []).filter((r) => !r.done && !r.board && r.task_line_id);

export function CreateTaskDialog({ open, onClose, project }: {
  open: boolean; onClose: () => void;
  /** the project to start on — a Backlog project folder passes its own; the form lets it be changed */
  project?: CreateProject;
}) {
  const queueWired = useWired({ acts: ['task_queue'] });
  const executorOptions = useExecutorOptions();
  const projects = (useProjects((s) => s.data?.projects) ?? []).filter((p) => p.status === 'active');
  const [title, setTitle] = useState('');
  const [executor, setExecutor] = useState('assistant');
  const [prompt, setPrompt] = useState('');
  const [priority, setPriority] = useState<'low' | 'normal' | 'high'>('normal');
  const [due, setDue] = useState('');
  // optional: empty is a loose task, anything else is one of that project's lines
  const [picked, setPicked] = useState<string | null>(null);
  const [lineId, setLineId] = useState('');
  const [error, setError] = useState('');
  const me = executor === 'me';
  const slug = picked ?? project?.slug ?? '';
  const chosen = projects.find((p) => p.slug === slug);
  const target: CreateProject | undefined = slug === project?.slug && project
    ? project
    : chosen ? { slug: chosen.slug, name: chosen.name || chosen.slug, lines: freeLines(chosen) } : undefined;
  const lines = target?.lines ?? [];
  const needsLine = !!target;
  const valid = title.trim().length > 0 && (me || prompt.trim().length > 0)
    && (!needsLine || lineId !== '');
  const highRuns = priority === 'high' && !me;

  const create = () => pendingAct('task_queue', {
    title: title.trim(), prompt: prompt.trim(), executor, priority, due: due.trim(),
    ...(target ? { project: target.slug, task_line_id: lineId } : {}),
  }, (ok, why) => {
    if (!ok) { setError(why || 'Could not queue the task.'); return; }
    setTitle(''); setExecutor('assistant'); setPrompt(''); setPriority('normal');
    setDue(''); setLineId(''); setPicked(null); setError('');
    onClose();
  });

  return (
    <Dialog open={open} onClose={onClose} size="md"
            ariaLabel={target ? `new task in ${target.name}` : 'new task'}
            title={target ? `New task in ${target.name}` : 'New task'}
            footer={<>
              <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
              <Button variant="primary" size="compact" disabled={!valid || !queueWired.wired} onClick={create}>
                {highRuns ? 'Queue · runs now' : 'Queue'}
              </Button>
            </>}>
      <TextField
        autoFocus
        label="Title"
        hint="How you'd say it out loud"
        value={title}
        onChange={(e) => setTitle(e.target.value)}
      />
      <Dropdown label="Who does it" value={executor} onChange={setExecutor}
                options={executorOptions} mono />
      <TextArea
        label={me ? 'Note (optional)' : 'Brief'}
        hint={me ? undefined : 'The full instructions the agent starts from'}
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        rows={3}
        className="resize-none" mono
      />
      <Dropdown label="Project (optional)" value={slug}
                onChange={(v) => { setPicked(v); setLineId(''); }}
                options={[{ value: '', label: 'No project' },
                  ...projects.map((p) => ({ value: p.slug, label: p.name || p.slug })),
                  // a folder's own project stays offered even if the slice has not caught up
                  ...(project && !projects.some((p) => p.slug === project.slug) ? [{ value: project.slug, label: project.name }] : [])]} />
      {target && (lines.length === 0 ? (
        <p className="text-body text-fg-muted">
          Every line of {target.name} already has a task. Add a line to its task list in Work first.
        </p>
      ) : (
        <Dropdown label="Line of its task list" value={lineId} mono
                  onChange={(v) => {
                    setLineId(v);
                    const row = lines.find((l) => l.task_line_id === v);
                    if (row && !title.trim()) setTitle(row.title.replace(/^T?\d+[.)]\s*/, ''));
                  }}
                  options={[{ value: '', label: 'Which line?' },
                    ...lines.map((l) => ({ value: l.task_line_id ?? '', label: l.title }))]} />
      ))}
      <div className="flex flex-wrap items-end gap-lg">
        <div role="group" aria-labelledby="new-task-priority" className="flex flex-col gap-3xs">
          <span id="new-task-priority" className="font-mono text-label uppercase text-fg-faint">Priority</span>
          <Segmented options={['low', 'normal', 'high'] as const} value={priority} onChange={setPriority} />
        </div>
        <TextField label="Due" type="date" value={due} onChange={(e) => setDue(e.target.value)} mono />
      </div>
      {error && <span role="alert" className="whitespace-pre-line text-body" style={{ color: 'var(--error)' }}>{error}</span>}
    </Dialog>
  );
}
