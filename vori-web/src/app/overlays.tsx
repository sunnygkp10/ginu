/**
 * The task-detail popup and the agent-log popup, mounted once here and
 * painted over whatever page is showing — same family as the attention
 * panel and the toasts (App.tsx). store/overlays.ts holds WHERE they
 * point (a label, a run id); this file is the one place that turns
 * those into the board's own components — screens/tasks's DetailPopup,
 * screens/agents's LogPanel — reused rather than forked, same rule
 * split mode already follows for the conversation component.
 *
 * Nothing here calls `navigate`: opening either popup, or moving from
 * the task detail to its log (DetailPopup's `onOpenLog`), only ever
 * changes which of these two the store points at.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { LoadingLine } from '../components/Loaders';
import type { AgentRecord } from 'vori-types';
import { connection } from '../connection/connection';
import { PendingButton } from '../components/PendingButton';
import { Dialog } from '../components/Dialog';
import { LogProduced, LogText, LogTitle, type ArchivedRecord } from '../screens/agents/AgentsScreen';
import { DetailPopup } from '../screens/tasks/TasksScreen';
import { TaskUndoHost } from '../screens/tasks/taskUndo';
import { useAgents } from '../store/slices';
import { useOverlay } from '../store/overlays';
import { useWired } from '../store/wired';

function LogOverlay({ id, onClose }: { id: string | null; onClose: () => void }) {
  const wired = useWired({ acts: ['archived_get'] });
  const [found, setFound] = useState<ArchivedRecord | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [loading, setLoading] = useState(false);

  // A4: a failed fetch used to leave this on "loading…" forever, and so
  // did a run id the server didn't have — pruned by a cap, or simply
  // wrong. Both need their own state; a fetch that never resolves must
  // not look the same as one that resolved to "not there". One record
  // by id (design §6.3), not the whole archive fetched to search it in.
  const load = useCallback(() => {
    if (!id || !wired.wired) return;
    setLoading(true);
    setNotFound(false);
    connection.act('archived_get', { run_id: id }, (ok, why, data) => {
      setLoading(false);
      if (ok) setError(null);
      if (ok && data) setFound(data as ArchivedRecord);
      else if (why === 'not found') setNotFound(true);
      else setError(why || 'could not load that run');
    });
  }, [id, wired.wired]);

  // a new run id starts from nothing: never the previous run's log under a new title
  useEffect(() => {
    if (id === null) return;   // closing keeps painting the log through its exit
    setFound(null); setError(null); setNotFound(false); lastRun.current = null;
  }, [id]);
  useEffect(load, [load]);

  // held through the close animation the same way DetailPopup holds its
  // own record — the modal keeps painting the log through its exit phase
  const lastRun = useRef<ArchivedRecord | null>(found);
  if (found) lastRun.current = found;
  const run = id ? lastRun.current : null;

  return (
    <Dialog
      open={id !== null}
      onClose={onClose}
      size="lg"
      tall
      ariaLabel={run?.title || run?.label || 'agent log'}
      closeLabel="close the run log"
      header={run ? <div className="flex flex-wrap items-center gap-x-md"><LogTitle run={run} /></div> : undefined}
      title="agent log"
      footer={run ? (
        <div className="flex min-w-0 flex-1 items-center gap-sm font-mono text-body text-fg-faint"><LogProduced run={run} /></div>
      ) : undefined}
    >
      {run ? (
        <div className="min-h-full rounded-sm bg-sunken p-md"><LogText run={run} /></div>
      ) : error ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-xs p-2xl font-mono text-body">
          <span style={{ color: 'var(--error)' }}>{error}</span>
          <PendingButton pending={loading} style={{ color: 'var(--listening)' }} onClick={load}>retry ›</PendingButton>
        </div>
      ) : notFound ? (
        <div className="flex flex-1 items-center justify-center p-2xl font-mono text-body text-fg-faint">
          that run is gone
        </div>
      ) : (
        <div className="flex flex-1 items-center justify-center p-2xl">
          <LoadingLine />
        </div>
      )}
    </Dialog>
  );
}

export function GlobalOverlays() {
  const taskLabel = useOverlay((s) => s.taskLabel);
  const logRunId = useOverlay((s) => s.logRunId);
  const openLog = useOverlay((s) => s.openLog);
  const closeTask = useOverlay((s) => s.closeTask);
  const closeLog = useOverlay((s) => s.closeLog);
  const agents = useAgents((s) => s.data.agents);
  const rec: AgentRecord | null = taskLabel ? agents[taskLabel] ?? null : null;

  return (
    <>
      <DetailPopup r={rec} onClose={closeTask} onOpenLog={openLog} />
      <LogOverlay id={logRunId} onClose={closeLog} />
      <TaskUndoHost />
    </>
  );
}
