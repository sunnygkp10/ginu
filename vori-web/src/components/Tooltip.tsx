/**
 * The one tooltip in the app — every native `title=` in vori-web goes
 * through this instead (they inherit the OS's font, colour and timing,
 * none of which match anything else here). Same raised-surface language
 * as Modal.tsx: the overlay surface. Motion is
 * the modal dialog's own shape (§4.3: scale + opacity), just smaller and
 * on the enter/exit tokens rather than usePresence — Radix drives
 * `data-state` itself and keeps the node mounted through the exit
 * transition, so there's no phase machine to wire up here.
 */

import * as TooltipPrimitive from '@radix-ui/react-tooltip';
import type { ReactElement, ReactNode } from 'react';
import { OVERLAY_SURFACE } from './RaisedSurface';

export function TooltipProvider({ children }: { children: ReactNode }) {
  return (
    <TooltipPrimitive.Provider delayDuration={400} skipDelayDuration={300}>
      {children}
    </TooltipPrimitive.Provider>
  );
}

export function Tooltip({ content, children, side = 'top' }: {
  /** falsy content (undefined/''/null) renders `children` bare — the
   *  same no-op a conditional `title` attribute used to have. */
  content: ReactNode;
  children: ReactElement;
  side?: 'top' | 'bottom' | 'left' | 'right';
}) {
  if (!content) return children;
  return (
    <TooltipPrimitive.Root>
      <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
      <TooltipPrimitive.Portal>
        <TooltipPrimitive.Content
          side={side}
          sideOffset={6}
          collisionPadding={8}
          className={`vori-tooltip-content z-[70] max-w-[240px] px-sm py-xs text-body text-fg ${OVERLAY_SURFACE}`}
        >
          {content}
          <TooltipPrimitive.Arrow width={8} height={4} style={{ fill: 'var(--bg-overlay)' }} />
        </TooltipPrimitive.Content>
      </TooltipPrimitive.Portal>
    </TooltipPrimitive.Root>
  );
}
