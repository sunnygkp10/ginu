/**
 * The typed line's local echo (remote-state-transport design §8.4, build
 * L5): the ONE thing "immediate" can honestly mean on a 500 ms round trip,
 * because it is the phone's own request state, which the phone knows
 * before the Mac does. `InputRow.send` writes it the instant `say` goes
 * out; `Conversation` reads it, reconciles it against the next matching
 * `conversation` append, and clears it on a failed ack. Not schema state —
 * nothing here ever came from the server — so it lives beside `view.ts`,
 * not `slices.ts`.
 */
import { create } from 'zustand';

export interface PendingSay {
  /** the act's rid, so a stray late ack for an abandoned line never
   *  reconciles the WRONG one */
  rid: string;
  text: string;
  /** the `ack.why` once the server has refused it; null while in flight */
  failed: string | null;
}

interface PendingSayState {
  pending: PendingSay | null;
  start: (rid: string, text: string) => void;
  fail: (rid: string, why: string) => void;
  resolve: (rid: string) => void;
  clear: () => void;
}

export const usePendingSay = create<PendingSayState>((set) => ({
  pending: null,
  start: (rid, text) => set({ pending: { rid, text, failed: null } }),
  fail: (rid, why) =>
    set((s) => (s.pending?.rid === rid ? { pending: { ...s.pending, failed: why || 'failed' } } : s)),
  resolve: (rid) => set((s) => (s.pending?.rid === rid ? { pending: null } : s)),
  clear: () => set({ pending: null }),
}));
