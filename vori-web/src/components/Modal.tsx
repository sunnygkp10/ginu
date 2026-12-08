/**
 * The shared modal shell (motion audit A7/A8): a scrim that fades and a
 * dialog that enters at `scale(0.95)` + opacity per §4.3, exits faster than
 * it enters. The task detail popup and the delete-confirmation dialog used
 * to be two copies of the same `fixed inset-0` + scrim + snap, neither with
 * any transition. One `<Modal>` now owns the motion for both.
 *
 * Built on `usePresence`, so the caller renders it unconditionally and just
 * flips `open` — the same mistake A1 already made once (a bare
 * `cond && <Dialog>` unmounts before the exit phase ever gets to run).
 *
 * Everything that is a dialog uses `Dialog` / `ConfirmDialog`, not this.
 * The only sanctioned direct callers are things that are not dialogs:
 *   - the two large views that still draw their own box until phase 9
 *     (src/app/overlays.tsx, src/screens/tasks/DetailPopup.tsx)
 */

import { useCallback, useRef, type ReactNode } from 'react';
import { phaseClass, usePresence } from '../app/motion';
import { useIsDesktop } from '../app/useBreakpoint';
import { Sheet } from './Sheet';

/** past this many px of downward drag the sheet is let go (task 16) */
const DRAG_CLOSE_PX = 120;

export function Modal({
  open, onClose, children, dialogClassName = '', overlayClassName = 'md:p-3xl',
  ariaLabel, dragToClose = false, phoneFull = false,
}: {
  open: boolean;
  onClose: () => void;
  children: ReactNode;
  /** classes for the dialog box itself — sizing only; the surface is a Sheet */
  dialogClassName?: string;
  /** classes for the fixed full-screen wrapper — mainly its padding */
  overlayClassName?: string;
  ariaLabel?: string;
  /** mobile-view task 16: below md, a downward drag that starts on an
   *  element the caller marks `data-drag-handle` follows the finger and,
   *  past DRAG_CLOSE_PX on release, slides the dialog out and closes it.
   *  Opt-in, so the small centred dialogs are untouched. */
  dragToClose?: boolean;
  /** below md the box fills the phone screen, square and borderless */
  phoneFull?: boolean;
}) {
  const presence = usePresence(open, true);
  const isDesktop = useIsDesktop();
  // usePresence's ref is an opaque callback; the gesture needs the node
  // itself, so both are merged onto the dialog (InfoPanel's setBoxRef).
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const setDialogRef = useCallback((node: HTMLDivElement | null) => {
    dialogRef.current = node;
    presence.ref(node);
  }, [presence.ref]);

  // The house pattern (NavSplit's divider, HomeScreen's FLIP): pointer
  // events on window, the transform written straight to the element
  // during the gesture, and a CSS transition on a token duration only
  // once the finger is up. Downward only — an upward drag is a scroll.
  const onDragStart = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragToClose || isDesktop) return;
    const el = dialogRef.current;
    if (!el || !(e.target as HTMLElement).closest('[data-drag-handle]')) return;
    const startY = e.clientY;
    let dy = 0;
    el.style.transition = 'none';
    const move = (ev: PointerEvent) => {
      dy = Math.max(0, ev.clientY - startY);
      el.style.transform = `translateY(${dy}px)`;
    };
    const up = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      window.removeEventListener('pointercancel', up);
      if (dy > DRAG_CLOSE_PX) {
        el.style.transition = 'transform var(--dur-exit) var(--ease-enter)';
        el.style.transform = 'translateY(100%)';
        onClose();
      } else {
        el.style.transition = 'transform var(--dur-micro) var(--ease-enter)';
        el.style.transform = 'translateY(0)';
        // hand the element back to the phase classes once it has settled,
        // so a later ✕ close still gets the dialog's own exit
        el.addEventListener('transitionend', () => {
          el.style.transition = '';
          el.style.transform = '';
        }, { once: true });
      }
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('pointercancel', up);
  };

  if (!presence.mounted) return null;

  return (
    <div
      className={`fixed inset-0 z-40 flex items-center justify-center ${overlayClassName}`}
      onClick={onClose}
    >
      <div
        className={`vori-scrim absolute inset-0 ${phaseClass('modal-scrim', presence.phase, presence.instant)}`}
      />
      <Sheet
        level="overlay"
        corner="sheet"
        phone={phoneFull ? 'full' : undefined}
        ref={setDialogRef}
        onClick={(e) => e.stopPropagation()}
        onPointerDown={dragToClose && !isDesktop ? onDragStart : undefined}
        role="dialog"
        aria-modal="true"
        aria-label={ariaLabel}
        className={`relative flex flex-col overflow-hidden ${phaseClass('modal-dialog', presence.phase, presence.instant)} ${dialogClassName}`}
      >
        {children}
      </Sheet>
    </div>
  );
}
