/**
 * What the pad is doing for THIS sitting, as opposed to what the user has asked it
 * to remember (view.ts): whether it is expanded to the whole window.
 * It used to be `useState` inside the pane, and the pane is keyed by the
 * occupant, so every push remounted it and threw the user out of full screen
 * mid-read. Here it outlives a push. It ends when the pad CLOSES (panel.tsx
 * clears it as the occupant goes), and it is deliberately not persisted: a
 * reload landing inside an overlay would be a surprise.
 */

import { create } from 'zustand';

interface PadSession {
  expanded: boolean;
  setExpanded: (v: boolean | ((prev: boolean) => boolean)) => void;
  reset: () => void;
}

export const usePadSession = create<PadSession>((set) => ({
  expanded: false,
  setExpanded: (v) => set((s) => ({ expanded: typeof v === 'function' ? v(s.expanded) : v })),
  reset: () => set({ expanded: false }),
}));
