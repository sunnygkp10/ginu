/**
 * Resolving a hit's `jump` (search design §4.4). A jump is a route plus
 * params; this is the one place that knows which ones point at something that
 * can have rolled away.
 *
 * A live conversation line or a machine-feed row has no id in the page, only
 * its text, and both are bounded buffers: by the time a person picks the hit
 * the row may have been trimmed off. That is checked HERE, before the dialog
 * lets go of the query, so "that's gone" leaves them where they were.
 */
import { useOverlay } from '../store/overlays';
import { useConversation, useMachineChannel } from '../store/slices';
import { jumpUrl } from './results';
import type { SearchJump } from './types';

export const GONE = "That's gone — it rolled off or was deleted.";

const squash = (s: string) => s.replace(/\s+/g, ' ').trim();

/** False only when the jump names a Home row that is no longer there. */
export function jumpExists(j: SearchJump): boolean {
  if (j.route !== '/') return true;
  const { view, text } = j.params;
  if (!view || !text) return true;
  if (view === 'conversation') {
    return useConversation.getState().data.lines.some((l) => squash(l.text).startsWith(text));
  }
  if (view === 'feed') {
    return useMachineChannel.getState().data.lines.some((l) => squash(l.text).startsWith(text));
  }
  return true;
}

/**
 * Go there. A closed run opens in the app's own log overlay by its run id — one
 * record fetched by id, so it resolves wherever the run sits in History's pages
 * and says "not found" if it was pruned, rather than landing on a list that
 * does not hold it. Everything else is a route.
 */
export function openJump(j: SearchJump, navigate: (to: string) => void): void {
  if (j.route === '/agents' && j.params.log) {
    useOverlay.getState().openLog(j.params.log);
    return;
  }
  navigate(jumpUrl(j));
}
