/**
 * The undo toast after deleting a project task. Deleting a queued, project-bound
 * task removes its `tasks.md` line and its card in one vault commit, and the
 * reply carries the file as it was; Undo writes that file back (the same
 * `section_write` Work's own delete uses). One store and one host, mounted once
 * in `GlobalOverlays`, so a delete from the Board, Backlog, History or Home all
 * land on the same toast.
 */

import { create } from 'zustand';
import { pendingAct } from '../../components/pendingAction';
import { ActionToast } from '../../components/Toasts';

interface Pending { text: string; slug: string; content: string; hash: string }

const useUndo = create<{ pending: Pending | null; set: (p: Pending | null) => void }>((set) => ({
  pending: null, set: (pending) => set({ pending }),
}));

/** the shape `task_delete` answers with for a project task (Work's undo payload) */
export function offerUndo(title: string, slug: string, data: unknown): void {
  const u = data as { previous_content?: string; content_hash?: string } | undefined;
  if (!slug || u?.previous_content === undefined) return;
  useUndo.getState().set({ text: `Deleted “${title}”`, slug, content: u.previous_content, hash: u.content_hash ?? '' });
}

export function TaskUndoHost() {
  const pending = useUndo((s) => s.pending);
  const clear = () => useUndo.getState().set(null);
  return (
    <ActionToast
      message={pending && {
        text: pending.text, label: 'Undo',
        run: () => {
          void pendingAct('section_write', {
            scope: `projects/${pending.slug}`, file: 'tasks.md',
            content: pending.content, expected_hash: pending.hash,
          });
        },
      }}
      onDismiss={clear}
    />
  );
}
