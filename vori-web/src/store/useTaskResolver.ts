/**
 * The one resolver behind `?task=<label>` on the Tasks screen.
 *
 * Order: the live `agents` slice, then `agent.record {label}` (any record the
 * store still holds, closed ones included), then the archive (`archived_get`,
 * for a record that has aged out of both). Only a label none of the three
 * knows is "unknown". Every tab asks this one question, so a label opened
 * from Backlog is never judged by what History happens to have loaded.
 */

import { useEffect, useState } from 'react';
import type { AgentRecord } from 'vori-types';
import { connection } from '../connection/connection';
import { useWiredStore } from './wired';
import { useAgentRecord, type AgentRecordResult } from './useAgentRecord';

function useArchivedRecord(label: string, enabled: boolean) {
  const wired = useWiredStore((s) => s.acts?.has('archived_get') ?? false);
  const [got, setGot] = useState<{ label: string; rec: AgentRecord | null; done: boolean }>(
    { label: '', rec: null, done: false });
  useEffect(() => {
    if (!enabled || !label || !wired) return;
    let live = true;
    connection.act('archived_get', { run_id: label }, (ok, _why, data) => {
      if (!live) return;
      setGot({ label, rec: ok && data ? (data as AgentRecord) : null, done: true });
    });
    return () => { live = false; };
  }, [enabled, label, wired]);
  const mine = got.label === label;
  return {
    rec: mine ? got.rec : null,
    pending: enabled && !!label && wired && !(mine && got.done),
    missing: enabled && !!label && (!wired || (mine && got.done && !got.rec)),
  };
}

export function useTaskResolver(
  label: string, sliceRec: AgentRecord | null, paged: boolean,
): { rec: AgentRecord | null; fetch: AgentRecordResult } {
  // a paged board's slice holds slim rows: the whole record is always fetched
  const fetch = useAgentRecord(label, !!label && (paged || !sliceRec));
  const needArchive = !!label && !sliceRec && (fetch.notFound || (!fetch.served && !fetch.loading));
  const archive = useArchivedRecord(label, needArchive);
  const rec = paged
    ? fetch.rec ?? archive.rec
    : sliceRec ?? fetch.rec ?? archive.rec;
  const unknown = !rec && archive.missing;
  return {
    rec,
    fetch: {
      ...fetch,
      loading: !rec && (fetch.loading || archive.pending),
      notFound: unknown,
    },
  };
}
