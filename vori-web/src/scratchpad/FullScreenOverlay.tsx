/**
 * The full-screen door, generalised. Mermaid's diagram viewer built this
 * shell first (a dimmed backdrop, a floating 92%-of-viewport card, Esc or
 * an X to leave) — the scratchpad's own full-screen control (padread)
 * reuses it rather than inventing a second "cover the window" mechanism.
 * A caller supplies whatever belongs in the header (Mermaid: its pan/zoom
 * buttons; the scratchpad: its reading controls) and whatever goes below
 * the header as content.
 */

import { createPortal } from 'react-dom';
import { useEffect, type ReactNode } from 'react';
import { brightBehindOpened } from '../app/glass';
import { useAction } from '../keys/useAction';
import { useEngageOnMount, usePadScope } from './padEngage';
import { ROW_RULE } from '../components/Divider';

export function FullScreenOverlay({
  title, controls, footer, onClose, onScroll, onPointerMove, children,
}: {
  title?: ReactNode;
  controls?: ReactNode;
  footer?: ReactNode;
  onClose: () => void;
  /** the caller's own idle/interaction tracking (padclose) — this is the
   *  actual scrolling element, so a caller can't listen for it any other
   *  way once its content is in here rather than inline. */
  onScroll?: () => void;
  /** same reasoning as `onScroll`, for pointer movement — this portal is
   *  a separate DOM subtree from the caller's own, so it has to be wired
   *  here rather than picked up by a listener on the caller's element. */
  onPointerMove?: () => void;
  children: ReactNode;
}) {
  useAction('overlay.close', () => onClose());
  // opening any full-screen view is deliberate reading: pin the pad's render
  useEngageOnMount();
  // a full-screen image or diagram is bright behind any overlay: they go solid while it shows
  useEffect(() => brightBehindOpened(), []);
  // Full screen is the same document in the same theme, not a second
  // surface with its own: the whole overlay (backdrop, header, content,
  // footer) sits in whatever palette the pad is reading in, which is the
  // app's own unless the sun button put the pad on paper.
  const padTheme = usePadScope();

  return createPortal(
    <div
      data-testid="fullscreen-overlay"
      data-owns-arrows=""
      data-theme={padTheme}
      className="fixed inset-0 z-50 flex items-center justify-center"
      onClick={onClose}
    >
      <div
        className="absolute inset-0"
        style={{ background: 'color-mix(in srgb, var(--bg) 88%, transparent)' }}
      />
      <div
        onClick={(e) => e.stopPropagation()}
        className="relative flex h-full w-full flex-col overflow-hidden bg-bg md:h-[92vh] md:w-[92vw] md:rounded-md md:border md:border-line md:shadow-elev-overlay"
      >
        <div className={`flex shrink-0 flex-wrap items-center gap-x-md gap-y-2xs px-lg py-md ${ROW_RULE.below}`}>
          {title && (
            <span className="truncate font-mono text-label uppercase text-fg-faint">{title}</span>
          )}
          {/* flex-wrap (scratchpad close-button audit): this
              header is full viewport width on a phone, same as the inline
              scratchpad header — a control cluster that doesn't fit spills
              past the edge rather than wrapping unless this allows it to. */}
          <span className="ml-auto flex flex-wrap items-center justify-end gap-2xs">{controls}</span>
        </div>
        <div
          className={`relative min-h-0 flex-1 overflow-auto ${padTheme ? 'bg-raised text-fg' : ''}`}
          onScroll={onScroll}
          onPointerMove={onPointerMove}
        >
          {children}
        </div>
        {footer && (
          <div className={`shrink-0 px-lg py-sm font-mono text-body text-fg-faint ${ROW_RULE.above}`}>
            {footer}
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}
