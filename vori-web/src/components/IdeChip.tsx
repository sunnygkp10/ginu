/**
 * "VS Code connected · N" in the top bar (design §5): shown while a VS Code
 * window is attached to any chat tab, with the count of open tabs in the
 * connected folders — the same number the dock's satellites add up to. Absent
 * otherwise, and absent from an engine that predates the VS Code worker.
 */

import { useMemo } from 'react';
import { dockLayout } from '../ide/dock';
import { useIde } from '../store/slices';

export function IdeChip() {
  const tabs = useIde((s) => s.data.tabs);
  const count = useMemo(
    () => dockLayout(tabs ?? {}).reduce((n, d) => n + d.tabs.length, 0),
    [tabs],
  );
  if (count === 0) return null;
  return (
    <span data-ide-chip className="hidden items-center gap-xs font-mono text-label sm:flex"
          style={{ color: 'var(--ide)' }}
          title="A VS Code window is connected to Ginu">
      <span aria-hidden className="inline-block h-1.5 w-1.5 rounded-pill" style={{ background: 'var(--ide)' }} />
      VS Code connected · {count} {count === 1 ? 'chat' : 'chats'}
    </span>
  );
}
