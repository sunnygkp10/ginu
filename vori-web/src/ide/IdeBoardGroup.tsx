/**
 * The board's VS Code group (design §5): `kind: ide` records, one card per
 * open chat tab under a folder heading, at the top of Tasks. A tab is a
 * conversation in the user's own checkout, not a lane — no delivery badge, no
 * branch, no cancel, and the only action is Close chat.
 */

import { useState } from 'react';
import { Divider } from '../components/Divider';
import { Sheet } from '../components/Sheet';
import type { AgentRecord } from 'vori-types';
import { connection } from '../connection/connection';
import { folderName } from './dock';

const OPEN = new Set(['queued', 'spawned', 'running', 'blocked', 'idle', 'parked']);

/** an open VS Code chat tab */
export function isIdeTab(r: AgentRecord): boolean {
  return r.kind === 'ide' && OPEN.has(r.status);
}

function stateWord(r: AgentRecord): string {
  if (r.status === 'blocked') return 'needs you';
  if (r.status === 'running' || r.status === 'spawned') return 'working';
  if (r.status === 'parked') return 'parked';
  return 'idle';
}

export function IdeBoardGroup({ records }: { records: AgentRecord[] }) {
  // a refusal (a chat that is mid-turn) is the engine's own sentence, kept
  // beside the card it concerns
  const [refused, setRefused] = useState<Record<string, string>>({});
  const tabs = records.filter(isIdeTab);
  if (tabs.length === 0) return null;
  const byFolder = new Map<string, AgentRecord[]>();
  for (const r of tabs) {
    const f = r.workdir ?? '';
    byFolder.set(f, [...(byFolder.get(f) ?? []), r]);
  }
  const close = (r: AgentRecord) => {
    connection?.act('ide_close', { tab_id: r.label }, (ok, why) => {
      setRefused((m) => {
        const next = { ...m };
        if (ok) delete next[r.label]; else next[r.label] = why ?? 'could not close that chat';
        return next;
      });
    });
  };
  return (
    <section aria-label="VS Code chats" data-board-group="ide" className="flex shrink-0 flex-col gap-sm">
      <div className="flex h-7 shrink-0 flex-col">
        <span className="my-auto truncate font-mono text-label font-semibold uppercase" style={{ color: 'var(--ide)' }}>
          VS Code · {tabs.length}
        </span>
        <Divider placement="row" />
      </div>
      {[...byFolder.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([folder, rows]) => (
        <div key={folder} className="flex flex-col gap-xs">
          <div className="truncate font-mono text-label text-fg-faint" title={folder}>{folderName(folder)}</div>
          <div className="flex flex-wrap gap-sm">
            {rows.sort((a, b) => (a.spawned_at ?? 0) - (b.spawned_at ?? 0) || a.label.localeCompare(b.label)).map((r) => (
              <Sheet level="raised" key={r.label} data-ide-card={r.label}
                   className="flex min-w-48 flex-col gap-3xs px-sm py-xs"
                   style={{ borderLeft: '2px solid var(--ide)' }}>
                <span className="truncate text-body text-fg">{r.title || r.label}</span>
                <span className="font-mono text-label text-fg-faint">{stateWord(r)}</span>
                <button type="button" onClick={() => close(r)}
                        className="self-start font-mono text-label" style={{ color: 'var(--listening)' }}>
                  Close chat
                </button>
                {refused[r.label] && (
                  <span role="status" className="text-label text-fg-muted">{refused[r.label]}</span>
                )}
              </Sheet>
            ))}
          </div>
        </div>
      ))}
    </section>
  );
}
