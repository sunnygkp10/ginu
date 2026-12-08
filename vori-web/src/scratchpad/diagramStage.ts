/**
 * One live diagram, published by the Mermaid renderer so the pane's FIXED
 * header can carry the full-screen door.
 *
 * The button used to sit on the diagram card itself, revealed on hover. That
 * failed the only test that matters: scrolled to the bottom of a tall
 * diagram there was nothing on screen to tell you a bigger view existed.
 * The pane header is already pinned and already holds `copy`, so the door
 * belongs there — beside it, and only while a diagram is what's showing.
 *
 * OWNERSHIP is the whole subtlety. There is one store but there can be two
 * live renderers: the CrossFade deliberately keeps the OUTGOING pane mounted
 * through a swap, and the phone sheet mounts a second Scratchpad beside the
 * desktop one. Without an owner, the outgoing renderer's unmount withdrew the
 * incoming renderer's diagram and the header's button went dead — or worse,
 * pointed at an SVG that had already left the screen. So every write names
 * who is writing: the newest publisher takes the stage, and a withdraw from
 * anyone who no longer holds it is a no-op.
 * A markdown push can carry several diagrams, and "the newest publisher" is
 * the last one to finish drawing, which is the bottom of the document and
 * usually not the one the user is looking at. So the header's button does not open
 * the owner: every live diagram registers a way to find its own card and to
 * open itself, and `openNearest` opens the one closest to the middle of the
 * screen. Each diagram's own card opens itself regardless (Mermaid.tsx).
 */

import { create } from 'zustand';

interface DiagramStage {
  /** the rendered SVG of the diagram currently on the pad, or null */
  svg: string | null;
  title?: string;
  /** which renderer instance put it there */
  owner: string | null;
  open: boolean;
  publish: (owner: string, svg: string, title?: string) => void;
  /** only the current owner can take the stage down */
  withdraw: (owner: string) => void;
  setOpen: (open: boolean) => void;
}

export const useDiagramStage = create<DiagramStage>((set) => ({
  svg: null,
  title: undefined,
  owner: null,
  open: false,
  publish: (owner, svg, title) =>
    set((s) => (s.owner === owner && s.svg === svg && s.title === title
      ? s                                   // no churn on a re-render
      : { owner, svg, title, open: s.owner === owner ? s.open : false })),
  // a stale renderer leaving must not close the live one's diagram
  withdraw: (owner) =>
    set((s) => (s.owner !== owner
      ? s
      : { svg: null, title: undefined, owner: null, open: false })),
  setOpen: (open) => set((s) => ({ open: open && s.svg !== null })),
}));

/** One live diagram's handle for the header button: where its card is, and how
 *  to open it. Module state, not store state: nothing renders from it. */
interface DiagramHandle { rect: () => DOMRect | null; open: () => void }
const handles = new Map<string, DiagramHandle>();

export function registerDiagram(id: string, handle: DiagramHandle): () => void {
  handles.set(id, handle);
  return () => { if (handles.get(id) === handle) handles.delete(id); };
}

/** Open the diagram whose card is nearest the vertical middle of the window.
 *  Returns false when none can say where it is (then the caller falls back to
 *  the stage owner). */
export function openNearestDiagram(): boolean {
  const mid = window.innerHeight / 2;
  let best: { open: () => void; d: number } | null = null;
  for (const h of handles.values()) {
    const r = h.rect();
    if (!r) continue;
    const d = r.top > mid ? r.top - mid : r.bottom < mid ? mid - r.bottom : 0; // 0 = spans the middle
    if (!best || d < best.d) best = { open: h.open, d };
  }
  best?.open();
  return best !== null;
}
