import { Plus, X } from 'lucide-react';
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import type { IdeTab } from 'vori-types';
import { ConfirmDialog } from '../components/ConfirmDialog';
import { useAction } from '../keys/useAction';
import { connection } from '../connection/connection';
import { tabState } from './tabState';
import { StatusDot } from '../components/StatusDot';
import { ICON } from '../components/icons'
import { TextField } from '../components/Field';

/**
 * The chat tabs of one folder: titles, a dot when a tab needs you, **+** for
 * a new chat, double-click (or F2) to rename, × to close. Closing a tab that
 * is mid-turn asks first, and only **Stop and close** sends `stop: true`.
 */
export function TabStrip({ tabs, front, onSelect, onNew, onClosed }: {
  tabs: IdeTab[];
  front: string;
  onSelect: (id: string) => void;
  onNew: () => void;
  /** a tab was closed; `next` is the tab to show instead, if any */
  onClosed: (id: string, next: string | null) => void;
}) {
  const [renaming, setRenaming] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [confirm, setConfirm] = useState<IdeTab | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => { if (renaming) input.current?.select(); }, [renaming]);

  const startRename = (t: IdeTab) => { setRenaming(t.id); setName(t.title); };
  const commit = (t: IdeTab) => {
    const title = name.trim();
    setRenaming(null);
    if (!title || title === t.title) return;
    connection?.act('ide_rename', { tab_id: t.id, title }, (ok, why) => {
      if (!ok) setFailed(why || 'Ginu did not rename that chat.');
    });
  };
  const onRenameKey = (e: KeyboardEvent<HTMLInputElement>, t: IdeTab) => {
    if (e.key === 'Enter') { e.preventDefault(); commit(t); }
    else if (e.key === 'Escape') { e.stopPropagation(); setRenaming(null); }
  };

  // F2 renames the focused tab (the key is a registry action, so it can be rebound)
  const strip = useRef<HTMLDivElement>(null);
  useAction('ide.rename-tab', (e) => {
    const id = (e.target as Element | null)?.closest?.('[data-tab]')?.getAttribute('data-tab');
    const t = tabs.find((x) => x.id === id);
    if (!t || renaming) return false;
    startRename(t);
  }, { within: () => strip.current });

  const close = (t: IdeTab, stop: boolean) => {
    setConfirm(null);
    connection?.act('ide_close', stop ? { tab_id: t.id, stop: true } : { tab_id: t.id }, (ok, why) => {
      if (!ok) { setFailed(why || 'Ginu did not close that chat.'); return; }
      const rest = tabs.filter((x) => x.id !== t.id);
      onClosed(t.id, rest.length ? rest[Math.max(0, tabs.indexOf(t) - 1)]?.id ?? rest[0].id : null);
    });
  };
  const askClose = (t: IdeTab) => {
    if (tabState(t.status) === 'busy') setConfirm(t); else close(t, false);
  };

  return (
    <div className="flex min-w-0 flex-1 flex-col" data-testid="ide-tabs">
      <div ref={strip} role="tablist" className="flex min-w-0 items-center gap-2xs overflow-x-auto">
        {tabs.map((t) => {
          const needs = tabState(t.status) === 'needs-you';
          const here = t.id === front;
          return (
            <div
              key={t.id}
              role="tab"
              aria-selected={here}
              data-tab={t.id}
              className={`group flex max-w-[11rem] shrink-0 items-center gap-2xs rounded-sm border px-sm py-2xs transition ${here ? 'border-edge bg-raised text-fg' : 'border-transparent text-fg-muted hover:text-fg'}`}
            >
              {renaming === t.id ? (
                <TextField
                  bare
                  ref={input}
                  value={name}
                  aria-label="Chat name"
                  maxLength={32}
                  onChange={(e) => setName(e.target.value)}
                  onKeyDown={(e) => onRenameKey(e, t)}
                  onBlur={() => commit(t)}
                  className="w-28 text-label"
                />
              ) : (
                <button
                  type="button"
                  onClick={() => onSelect(t.id)}
                  onDoubleClick={() => startRename(t)}
                  title="Double-click to rename"
                  className="min-w-0 truncate text-label"
                >
                  {t.title}
                </button>
              )}
              {needs && (
                <StatusDot label="needs you" data-testid="needs-you" color="accent" />
              )}
              <button
                type="button"
                aria-label={`Close ${t.title}`}
                onClick={() => askClose(t)}
                className="shrink-0 text-fg-faint transition hover:text-fg"
              >
                <X size={ICON.micro} />
              </button>
            </div>
          );
        })}
        <button
          type="button"
          aria-label="New chat"
          title="New chat"
          onClick={onNew}
          className="shrink-0 rounded-sm p-2xs text-fg-muted transition hover:text-fg"
        >
          <Plus size={ICON.inline} />
        </button>
      </div>
      {failed && <span role="alert" className="text-label text-error">{failed}</span>}

      <ConfirmDialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        ariaLabel="Close a chat that is working"
        title={confirm ? `“${confirm.title}” is working` : ''}
        cancelLabel="Keep working" confirmLabel="Stop and close" variant="danger"
        onConfirm={() => { if (confirm) close(confirm, true); }}
      >
        <span className="text-body text-fg-muted">
          Closing it now stops the turn. Anything it was part-way through is not finished.
        </span>
      </ConfirmDialog>
    </div>
  );
}
