/**
 * The task detail dialog — the board's, Home's, and the attention bell's
 * (app/overlays.tsx): a node on the living mark, a card in the bell's panel,
 * or a row on the board all open the SAME dialog in place, never a page
 * change. A shell around `TaskDetail`, which draws itself on the app's one
 * `Dialog` (the phone's full-screen sheet with drag-to-close comes with it),
 * and the run flow every Run button shares.
 *
 * `r` goes null the instant the caller closes it, but the dialog needs to keep
 * showing the record through its exit animation (A7) — so this holds the last
 * non-null one itself, the same trick the scratchpad's `lastOccupant` uses,
 * rather than asking every call site to do it.
 */

import { useRef } from 'react';
import type { AgentRecord } from 'vori-types';
import { TaskDetail } from './TaskDetail';
import { useRunTask } from './runTask';

export function DetailPopup({ r, onClose, onOpenLog }: {
  r: AgentRecord | null;
  onClose: () => void;
  /** "Open agent log" hands the run id to the caller, so the log opens as
   *  another in-place popup (app/overlays.tsx) rather than a page change */
  onOpenLog: (runId: string) => void;
}) {
  const lastR = useRef<AgentRecord | null>(r);
  if (r) lastR.current = r;
  const rec = lastR.current;
  const { run, confirm } = useRunTask(rec ? { [rec.label]: rec } : {});
  if (!rec) return null;
  return (
    <>
      <TaskDetail r={rec} open={r !== null} onClose={onClose} onOpenLog={onOpenLog} onRun={run} dialog />
      {confirm}
    </>
  );
}
