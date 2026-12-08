/**
 * One agent record, fetched (on-demand remote design §3.3).
 *
 * A scoped phone does not hold the whole `agents` slice, so a record that
 * is not in `agents_live` — a finished task opened from Home, a finished
 * agent's detail — is read with `agent.record {label}`: one row of 1.5–3 KB,
 * no stream (a running task's live record is already in `agents_live`).
 * Against a backend that does not serve the query `rec` stays null and
 * `served` is false: the caller reads the slice it always read.
 */

import type { AgentRecord } from 'vori-types';
import { useServerQuery } from '../connection/query';
import { useWiredStore } from './wired';

export interface AgentRecordResult {
  rec: AgentRecord | null;
  /** the server serves `agent.record` */
  served: boolean;
  loading: boolean;
  /** the server says no agent has this label */
  notFound: boolean;
  /** the fetch failed for another reason; `refresh` tries again */
  error: boolean;
  refresh: () => void;
}

export function useAgentRecord(label: string | undefined, enabled = true): AgentRecordResult {
  const served = useWiredStore((s) => s.queries?.has('agent.record') ?? false);
  const q = useServerQuery<AgentRecord>('agent.record', { label: label ?? '' }, {
    enabled: enabled && !!label,
    // a finished run does not change, and a live one is read from agents_live
    staleTime: 60_000,
  });
  const notFound = (q.error as { code?: string } | null)?.code === 'not_found';
  return {
    rec: q.data ?? null,
    served,
    loading: served && enabled && !!label && q.isPending && !q.error,
    notFound,
    error: !!q.error && !notFound,
    refresh: () => { void q.refetch(); },
  };
}
