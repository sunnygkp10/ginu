/**
 * Whether the global search dialog is open, and where focus goes back to. A
 * leaf store (like store/overlays.ts): the top-bar icon, the `search.global`
 * action and the "search everything" links all point it; the one dialog that
 * paints it is mounted once in App.
 */
import { create } from 'zustand';

interface SearchUiState {
  open: boolean;
  /** text to pre-fill when opened from another surface (find's "search everything") */
  seed: string;
  opener: Element | null;
  openSearch: (seed?: string) => void;
  closeSearch: () => void;
  toggleSearch: () => void;
}

export const useSearchUi = create<SearchUiState>((set, get) => ({
  open: false,
  seed: '',
  opener: null,
  openSearch: (seed = '') => {
    if (get().open) { set({ seed }); return; }
    set({ open: true, seed, opener: document.activeElement });
  },
  closeSearch: () => {
    const { opener } = get();
    set({ open: false, opener: null });
    const back = opener as HTMLElement | null;
    if (back?.isConnected) back.focus();
  },
  toggleSearch: () => (get().open ? get().closeSearch() : get().openSearch()),
}));
