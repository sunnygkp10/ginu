/**
 * Which slices are catching up after (re)entering a scoped client's `want`
 * (on-demand remote design §3.1, T14).
 *
 * A slice that left the `want` stops arriving; the client keeps its last
 * copy. When the screen asks for it again the Mac sends what was missed —
 * usually a few hundred bytes, sometimes the whole slice in parts — and the
 * copy on screen is out of date until that lands. A held slice shows its
 * stale copy under a thin "updating" bar; a never-held one shows the
 * skeleton (`SurfaceSkeleton`, which already keys on `version < 0`).
 *
 * `catching[slice]` is set when a slice newly enters a sent `want` and
 * cleared when it arrives (`noteReady`, from `Connection.settle` and the
 * hello). The Mac sends nothing for a slice that was already at head, so a
 * `want_ack` also starts a short grace: when it runs out and no part is
 * mid-assembly the slice was current, and the bar goes. It never sticks.
 *
 * Only a scoped link ever calls `noteSent`, so against any other server
 * `catching` stays empty and nothing here shows.
 */

import { create } from 'zustand';
import { sliceVersion } from './slices';

export const CATCHUP_GRACE_MS = 3000;

interface CatchupState {
  catching: Record<string, true>;
}

export const useCatchup = create<CatchupState>(() => ({ catching: {} }));

let sent = new Set<string>();
const timers = new Map<string, ReturnType<typeof setTimeout>>();

function clear(slice: string): void {
  const t = timers.get(slice);
  if (t) clearTimeout(t);
  timers.delete(slice);
  if (!useCatchup.getState().catching[slice]) return;
  useCatchup.setState((s) => {
    const { [slice]: _gone, ...rest } = s.catching;
    return { catching: rest };
  });
}

/** a `want` left carrying these slices */
export function catchupNoteSent(slices: readonly string[]): void {
  const now = new Set(slices);
  const entering = slices.filter((s) => !sent.has(s));
  sent = now;
  if (!entering.length) return;
  useCatchup.setState((s) => {
    const next = { ...s.catching };
    for (const name of entering) next[name] = true;
    return { catching: next };
  });
}

/** the slice arrived (a patch settled, or the hello carried it) */
export function catchupNoteReady(slice: string): void {
  clear(slice);
}

/** the Mac acknowledged a `want` carrying these slices; `assembling` says
 *  whether a slice still has parts or a sync in flight */
export function catchupNoteAck(slices: readonly string[], assembling: (slice: string) => boolean): void {
  for (const name of slices) {
    if (!useCatchup.getState().catching[name] || timers.has(name)) continue;
    const check = () => {
      timers.delete(name);
      if (!useCatchup.getState().catching[name]) return;
      if (assembling(name)) { timers.set(name, setTimeout(check, CATCHUP_GRACE_MS)); return; }
      clear(name);
    };
    timers.set(name, setTimeout(check, CATCHUP_GRACE_MS));
  }
}

/** the link ended: the next `have` re-sends everything, so start clean */
export function catchupReset(): void {
  sent = new Set();
  for (const t of timers.values()) clearTimeout(t);
  timers.clear();
  useCatchup.setState({ catching: {} });
}

/** the slice is held (an earlier copy) and is being brought up to date */
export function useCatchingUp(...slices: string[]): boolean {
  return useCatchup((s) => slices.some((name) => s.catching[name] && sliceVersion(name) >= 0));
}
