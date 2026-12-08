/**
 * The one record a declared `view` entity asked for, held as soon as the part
 * carrying it lands — before the rest of its slice has (build L6, phone Home
 * payload option 1).
 *
 * A whole slice commits only on its last part (`Connection.stagePart`), and
 * Home's `agents` follows at tier 3 behind everything Home draws. The Mac
 * puts the view's entity in part 1, so a task opened from Home before the
 * registry has arrived can be shown from that part alone. Single slot: one
 * view, one entity. A reader still prefers the committed slice when it has
 * it — this is only ever the stopgap.
 */

import { create } from 'zustand';

interface FocusedState {
  slice: string;
  key: string;
  record: unknown;
  put: (slice: string, key: string, record: unknown) => void;
}

export const useFocused = create<FocusedState>((set) => ({
  slice: '',
  key: '',
  record: null,
  put: (slice, key, record) => set({ slice, key, record }),
}));

/** The staged record for `slice`/`key`, or null when no part carrying it
 *  has landed. */
export function useFocusedRecord<T>(slice: string, key: string): T | null {
  return useFocused((s) => (key && s.slice === slice && s.key === key
    ? s.record as T : null));
}
