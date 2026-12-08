/**
 * A small surface hung off the control that opened it.
 *
 * Why it exists: the app had two shapes and neither is this one.
 * `InfoPanel` is a fixed right-edge flyout — it explains a screen, so it
 * lands at the edge of the screen and has no idea what was clicked; using
 * it for a five-row dropdown throws the pointer across 1400px to read a
 * list that belongs under the button. `CommandMenu` sits inline in the
 * input row it serves and so needs no positioning at all. A dropdown
 * anchored to a toolbar button needs the third thing: `position: fixed`
 * (so nothing in the board's grid reflows when it opens, and no
 * `overflow: hidden` ancestor can clip it) with coordinates measured from
 * the trigger's own `getBoundingClientRect()`.
 *
 * Placement is below-left of the trigger, flipping above it when the
 * space below cannot hold the box and the space above can, and clamped
 * to 8px of every viewport edge — an anchored box that runs off-screen is
 * worse than one that sits slightly off its anchor. It re-measures on
 * resize and on scroll (capture, so a scrolling ancestor counts) for as
 * long as it is open; it does not follow its anchor otherwise, because
 * nothing that opens one of these moves underneath it.
 *
 * The surface carries no ARIA role of its own. What the popover holds
 * decides that — the project filter puts a `listbox` inside it — and a
 * wrapper announcing itself as a `dialog` would put a second, false
 * landmark around a list of five toggles.
 *
 * Motion is the modal dialog's tokens (scale + opacity, exit faster than
 * enter), the same shape the tooltip already uses — the nearest existing
 * relative of a small surface that pops out of a control. The global
 * reduced-motion rule strips the transform and keeps the fade.
 */

import { createPortal } from 'react-dom';
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react';
import { useAction } from '../keys/useAction';
import { phaseClass, usePresence } from '../app/motion';
import { Sheet } from './Sheet';

/** breathing room between the trigger and the box, and between the box
 *  and any viewport edge */
const GAP = 6;
const EDGE = 8;

export interface AnchoredPopoverProps {
  /** the control the box hangs from — its rect is the whole layout input */
  anchor: RefObject<HTMLElement | null>;
  open: boolean;
  /** click-out and Escape both route here; the caller owns `open`. The
   *  reason matters for focus: a key that dismisses the box should hand
   *  focus back to the trigger, a click somewhere else should leave
   *  focus where it was clicked. */
  onClose: (reason: 'escape' | 'pointer') => void;
  children: ReactNode;
  /** false for a keyboard- or voice-initiated open (motion rule 4) */
  animate?: boolean;
  /** floor for the box's width, so a one-word list still reads as a menu */
  minWidth?: number;
}

export function AnchoredPopover({
  anchor, open, onClose, children, animate = true, minWidth = 200,
}: AnchoredPopoverProps) {
  const presence = usePresence(open, animate);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  // usePresence's ref only tracks the node for transition-end timing;
  // placement and click-out both need a queryable one (InfoPanel merges
  // the two the same way).
  const setBoxRef = useCallback((node: HTMLDivElement | null) => {
    boxRef.current = node;
    presence.ref(node);
  }, [presence.ref]);

  useLayoutEffect(() => {
    if (!open) { setPos(null); return; }
    const place = () => {
      const a = anchor.current?.getBoundingClientRect();
      if (!a) return;
      // the box's own size only refines the placement (the flip and the
      // right/bottom clamp); with no box yet, its floor width and a zero
      // height still put it under the trigger rather than at 0,0
      const box = boxRef.current;
      const w = Math.max(box?.offsetWidth ?? 0, minWidth);
      const h = box?.offsetHeight ?? 0;
      const below = a.bottom + GAP;
      const above = a.top - GAP - h;
      const flip = below + h > window.innerHeight - EDGE && above >= EDGE;
      setPos({
        top: flip ? above : Math.max(EDGE, Math.min(below, window.innerHeight - EDGE - h)),
        left: Math.max(EDGE, Math.min(a.left, window.innerWidth - EDGE - w)),
      });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [open, presence.mounted, anchor, minWidth]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      const t = e.target as HTMLElement;
      if (boxRef.current?.contains(t)) return;
      // the trigger owns its own toggle — closing here too would
      // close-then-reopen within one gesture
      if (anchor.current?.contains(t)) return;
      onClose('pointer');
    };
    window.addEventListener('pointerdown', onDown);
    return () => window.removeEventListener('pointerdown', onDown);
  }, [open, onClose, anchor]);
  useAction('overlay.close', () => onClose('escape'), { enabled: open });

  if (!presence.mounted) return null;

  // portalled out of the trigger's own subtree: an ancestor with a transform (a
  // dialog panel mid- or post-animation) becomes the containing block of
  // `position: fixed`, which offsets the box by the ancestor's origin. The
  // target is the nearest type scope (Work re-declares the role sizes on
  // `.work-design`) so the list reads at the size of the control that opened
  // it, and the body when there is none.
  return createPortal(
    <Sheet
      level="overlay"
      ref={setBoxRef}
      className={`fixed z-[60] flex max-h-[min(60vh,420px)] flex-col overflow-y-auto ${phaseClass('modal-dialog', presence.phase, presence.instant)}`}
      style={{
        top: pos?.top ?? 0,
        left: pos?.left ?? 0,
        minWidth,
        transformOrigin: 'top left',
        // measured before it is seen: one frame at the wrong coordinates
        // reads as a jump, and there is nothing to read in that frame
        visibility: pos ? undefined : 'hidden',
      }}
    >
      {children}
    </Sheet>,
    anchor.current?.closest<HTMLElement>('.work-design') ?? document.body,
  );
}
