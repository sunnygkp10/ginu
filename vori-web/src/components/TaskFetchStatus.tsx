import { useEffect } from 'react';
import { useLive } from '../store/live';
import type { AgentRecordResult } from '../store/useAgentRecord';
import { Spinner } from './Loaders';

/** What stands where the task popup will be while its one record is on the
 *  way, or when fetching it failed (Retry) — never an empty gap. */
export function TaskFetchStatus({ fetch, show }: { fetch: AgentRecordResult; show: boolean }) {
  if (!show || (!fetch.loading && !fetch.error)) return null;
  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-24 z-40 flex justify-center">
      <div className="pointer-events-auto rounded-md border border-line bg-raised px-lg py-sm text-label text-fg-muted">
        {fetch.loading
          ? <Spinner label="Loading task" />
          : <>Couldn’t load that task. <button type="button" className="text-fg underline" onClick={fetch.refresh}>Retry</button></>}
      </div>
    </div>
  );
}

/** A label the server has never heard of is not a dead end: say so, then close the popup. */
export function useCloseUnknownTask(
  fetch: AgentRecordResult, held: boolean, label: string, close: () => void,
): void {
  useEffect(() => {
    if (!fetch.notFound || held) return;
    useLive.getState().toast(`No task named “${label}”.`, true);
    close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetch.notFound, held, label]);
}
