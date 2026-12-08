/**
 * What the user is looking at, as one line — composed, not hard-coded.
 *
 * The marker used to be the route and nothing else: `browser: /`. That is
 * true and useless. "What does eagerness mean?" asked from the settings
 * screen is about the eagerness slider; asked with a diagram full screen it
 * is about something else entirely, and the route said `/` in both cases.
 *
 * So the report is a base (the route) plus FACETS: any component that knows
 * something about the current view registers a fragment under a stable key
 * and clears it on the way out. Nothing here needs editing when a screen
 * gains a tab or a pane — the screen contributes its own fragment. Keys sort
 * alphabetically so the line is stable between renders rather than
 * reordering as components mount.
 */

import { useEffect, useId } from 'react';
import { useLeaving } from './motion';
import { create } from 'zustand';

interface Facet {
  owner: string;
  value: string;
}

interface ViewReport {
  facets: Record<string, Facet>;
  setFacet: (owner: string, key: string, value: string | null) => void;
}

export const useViewReport = create<ViewReport>((set) => ({
  facets: {},
  setFacet: (owner, key, value) =>
    set((s) => {
      const cur = s.facets[key];
      const next = value || '';
      if (!next) {
        // Only the component that WROTE this fragment may clear it. Two
        // Scratchpads can be mounted at once (the CrossFade holds the
        // outgoing pane; the phone sheet is a second one), and both write
        // the key `scratchpad` — without an owner, the one leaving wiped
        // the one arriving and the marker went back to a bare route.
        if (!cur || cur.owner !== owner) return s;
        const facets = { ...s.facets };
        delete facets[key];
        return { facets };
      }
      if (cur && cur.owner === owner && cur.value === next) return s; // no churn
      return { facets: { ...s.facets, [key]: { owner, value: next } } };
    }),
}));

/**
 * Contribute one fragment for as long as this component is mounted. Pass
 * null to say nothing right now while staying mounted (a closed panel, an
 * unselected tab) — the key is dropped rather than reported empty.
 *
 * The newest writer of a key wins, and only it can clear the key. That is
 * what makes a swap between two panes read correctly rather than flickering
 * back to nothing as the old one leaves.
 */
export function useViewFacet(key: string, value: string | null) {
  const me = useId();
  // the outgoing crossfade layer reports nothing: it is not where the user is
  const leaving = useLeaving();
  const setFacet = useViewReport((s) => s.setFacet);
  useEffect(() => {
    if (leaving) return;
    setFacet(me, key, value);
  }, [me, leaving, key, value, setFacet]);
  useEffect(() => {
    if (leaving) return;
    return () => setFacet(me, key, null);
  }, [me, leaving, key, setFacet]);
}

/** The composed line: `<route> · <facet> · <facet>`, keys in a stable order. */
export function composeReport(pathname: string, facets: Record<string, Facet>): string {
  const parts = Object.keys(facets).sort().map((k) => facets[k].value);
  return [pathname, ...parts].join(' · ');
}
