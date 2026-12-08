/**
 * The scratchpad's one-occupant resolution (scratchpad brief),
 * now split into shell vs. content-state ownership (padstate fix): review
 * > component > agent panel, where the component may come from the server
 * channel (agents.scratchpad, the `show-component` verb) or from a
 * conversation stub re-push — a client-side gesture that needs no server
 * round trip because the stub holds its own payload. Newest wins: a fresh
 * server push replaces a local one and vice versa.
 *
 * A ScratchpadOwner is who the pad's content belongs to, not how it's
 * drawn — panel.tsx's shell is agnostic and renders whatever occupant its
 * owner resolves to. Two owners exist:
 *
 *  - the GLOBAL owner (Home): one store for the whole session, `since: 0`
 *    so it always mirrors the current server slot. It persists across
 *    navigation because nothing here ever tears it down.
 *  - a LOCAL owner (Work, `useLocalScratchpadOwner`): a fresh store
 *    created on mount and cleared on unmount, `since` pinned to its own
 *    mount time so a server occupant that already existed before Work
 *    opened does NOT auto-show (it belongs to whoever had it before) —
 *    only a push landing while it's actually mounted counts as fresh.
 *    That fresh push is also "claimed" away from the global owner (its
 *    dismissedAt watermark advances), so it doesn't also surface on Home
 *    the next time Home mounts — a local owner's content must never leak
 *    into the global one.
 *
 * A voice `hide` publishes the empty slot; that transition also clears
 * whichever local occupant a given owner is holding, so "take the screen
 * back" means all of it, wherever it's currently showing.
 */

import { create } from 'zustand';
import { useEffect, useState } from 'react';
import type { Component, PairingPayload } from 'vori-types';
import { connection } from '../connection/connection';
import { useAgents, useReview, useSession } from '../store/slices';
import { useLive } from '../store/live';

interface LocalComponent {
  obj: Component | null;
  at: number;                       // wall seconds, comparable to opened_at
  /** server occupants at or before this stamp were manually closed in
   *  the browser, OR claimed by another owner; a NEWER server push
   *  shows again */
  dismissedAt: number;
  push: (obj: Component) => void;
  clear: () => void;
  dismissServer: (stamp: number) => void;
}

/**
 * Motion rule 4 for the scratchpad: a spoken command or a server push
 * applies instantly; only a gesture in the browser (a stub click, the
 * board's Open agent panel, the pane's ×) earns the enter/exit motion.
 * The gesture is stamped here and read when the occupant changes.
 */
let gestureAt = 0;
export function markUserGesture(): void {
  gestureAt = performance.now();
}
export function recentUserGesture(): boolean {
  return performance.now() - gestureAt < 2000;
}

function createLocalStore() {
  return create<LocalComponent>((set) => ({
    obj: null,
    at: 0,
    dismissedAt: 0,
    push: (obj) => { markUserGesture(); set({ obj, at: Date.now() / 1000 }); },
    clear: () => set({ obj: null, at: 0 }),
    dismissServer: (stamp) => set((s) => ({
      dismissedAt: Math.max(s.dismissedAt, stamp),
    })),
  }));
}

type ScratchpadStore = ReturnType<typeof createLocalStore>;

/** a server-side close (voice `hide`) clears a store's local occupant
 *  too; returns the unsubscribe for an owner whose store doesn't outlive
 *  its component. */
function clearOnHide(store: ScratchpadStore): () => void {
  let lastSlotEmpty = true;
  return useAgents.subscribe((s) => {
    const empty = !s.data.scratchpad?.agent && !s.data.scratchpad?.component;
    if (empty && !lastSlotEmpty) store.getState().clear();
    lastSlotEmpty = empty;
  });
}

export interface ScratchpadOwner {
  local: ScratchpadStore;
  /** server occupants opened at/before this stamp are not this owner's
   *  to show — 0 for the global owner (always fresh); a mount stamp for
   *  a scoped owner, so it only opens for a push landing after it
   *  mounted, never one that was already open elsewhere. */
  since: number;
}

/** Home's global scratchpad content (padstate rule 1): the one store
 *  that persists for the session and that the conversation's stub
 *  re-push (Conversation.tsx) writes into directly — a stub only ever
 *  lives in the Home transcript, so it only ever targets the global pad. */
export const useGlobalScratchpad = createLocalStore();
clearOnHide(useGlobalScratchpad); // module lifetime, never unsubscribed

export function useGlobalScratchpadOwner(): ScratchpadOwner {
  return { local: useGlobalScratchpad, since: 0 };
}

/** Work's local scratchpad content (padstate rules 2–4): a fresh store
 *  per mount, discarded on unmount, that only honours a server push
 *  landing after it mounted. Any such push is also claimed away from the
 *  global owner (dismissServer) so it doesn't reappear on Home once Work
 *  discards it — the whole point being that the shell reaches for no
 *  global store at all; this owner is the only thing Work hands it. */
export function useLocalScratchpadOwner(): ScratchpadOwner {
  const [local] = useState(createLocalStore);
  const [since] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const unsubHide = clearOnHide(local);
    let lastClaimed = since;
    const unsubClaim = useAgents.subscribe((s) => {
      const at = s.data.scratchpad?.opened_at ?? 0;
      if (at > lastClaimed) {
        lastClaimed = at;
        useGlobalScratchpad.getState().dismissServer(at);
      }
    });
    return () => {
      unsubHide();
      unsubClaim();
      local.getState().clear();
    };
  }, [local, since]);
  return { local, since };
}

export type Occupant =
  | { kind: 'review' }
  | { kind: 'pairing'; url: string; passcode: string }
  | { kind: 'component'; obj: Component; at: number;
      /** pushed by the live conversation (the server slot), not re-opened
       *  from a transcript stub: a `choice` here can still be answered */
      live?: boolean }
  | { kind: 'agent'; label: string }
  | null;

/** Pure: the pairing card's whole appear/clear contract, factored out so
 *  it's testable without a React render (occupant.test.ts). `pairing`
 *  comes from `useLive`'s STREAM-only store (never a slice — decision
 *  0026, ruling 3), and the server re-sends it as `null` the tick after
 *  the phone connects or the unclaimed window times out, so this needs
 *  no clock or close handler of its own: it just mirrors whatever the
 *  stream currently says. */
export function pairingOccupant(pairing: PairingPayload | null): Occupant {
  return pairing
    ? { kind: 'pairing', url: pairing.url ?? '', passcode: pairing.passcode ?? '' }
    : null;
}

export function useScratchpadOccupant(owner: ScratchpadOwner): Occupant {
  const review = useReview((s) => s.data.active);
  const slot = useAgents((s) => s.data.scratchpad) ?? {};
  const agents = useAgents((s) => s.data.agents) ?? {};
  const sessionStarted = useSession((s) => s.data.started_at);
  const local = owner.local();
  // The remote pairing card outranks everything else here because it is
  // rare, explicitly asked for by voice, and short-lived by construction
  // (the lifecycle's ~2-minute unclaimed window) — never a state worth
  // hiding behind a review or an agent panel that happened to be open.
  const pairingSlot = pairingOccupant(useLive((s) => s.pairing));
  if (pairingSlot) return pairingSlot;

  if (review && Object.keys(review).length > 0) return { kind: 'review' };

  // an occupant left over from before a restart is not showing anything
  const thisSession = !sessionStarted || !slot.opened_at ||
    slot.opened_at >= sessionStarted;

  // a manual × in the browser closes the current server occupant, and so
  // does another owner claiming it; only a newer push reopens
  const dismissed = (slot.opened_at ?? 0) <= local.dismissedAt;

  // this owner's own freshness floor (0 for global, a mount stamp for a
  // scoped owner — rules 3–4)
  const fresh = (slot.opened_at ?? 0) > owner.since;

  const serverVisible = thisSession && !dismissed && fresh;
  const serverAt = serverVisible ? (slot.opened_at ?? 0) : 0;
  if (local.obj && local.at >= serverAt) {
    return { kind: 'component', obj: local.obj, at: local.at };
  }
  if (serverVisible && slot.kind === 'component' && slot.component) {
    return { kind: 'component', obj: slot.component, at: slot.opened_at ?? 0, live: true };
  }
  if (serverVisible && slot.agent && agents[slot.agent]) {
    return { kind: 'agent', label: slot.agent };
  }
  return null;
}

/** The pane's manual close: clears this owner's
 *  local occupant and dismisses the current server one for this owner
 *  alone — a newer server push shows again; a review is never closed
 *  this way (its lifecycle is Accept/Abandon). */
export function closeScratchpad(owner: ScratchpadOwner): void {
  markUserGesture();
  const st = owner.local.getState();
  st.clear();
  const slot = useAgents.getState().data.scratchpad;
  st.dismissServer(slot.opened_at ?? Date.now() / 1000);
  // padclose: reach the persisted slot too, not just this owner's local
  // dismissal — otherwise a reload re-reads the same server occupant and
  // replays it. `opened_at` is what THIS close saw; a push landing after
  // it wins the race server-side, same rule occupant.ts applies above.
  if (slot.opened_at) {
    connection.act('scratchpad_close', { opened_at: slot.opened_at });
  }
}
