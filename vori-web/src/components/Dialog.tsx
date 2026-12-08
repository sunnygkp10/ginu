/**
 * The one dialog box (design-system phase 8, spec §4.6). Wraps `Modal` (which
 * owns the scrim, the enter/exit motion, focus and the dialog role) and fixes
 * everything a dialog shares: three sizes and three zones.
 *
 *   header band : title (or a `header` slot) and a ghost close icon, on the
 *                 `--band` tint, at least 52px tall
 *   body        : the only zone that scrolls; `p-xl`, `gap-lg` between blocks
 *   footer band : the actions, right-aligned, on the same tint, at least 60px.
 *                 Rendered when the caller passes a `footer`.
 *
 * The bands are parted from the body by the `row` Divider, so no line touches
 * the edge. There is deliberately no className escape hatch for width,
 * padding, radius, border or background — a dialog that wants a different box
 * is not a dialog. Callers pass a title or header, children and a footer.
 *
 * Sizes: sm = 400px (confirmations, short action lists), md = 560px (forms),
 * lg = 880px (content-heavy views). All stop at 85% of the window height and
 * scroll inside the body. On a phone, md and lg are the full-screen sheet with
 * drag-to-close (the header is the handle) and sm stays a centred card.
 *
 * Four surfaces look like dialogs and deliberately are not this:
 *   - SearchDialog: a full-screen sheet, not a box
 *   - TourOverlay: a non-modal coach mark that must not block the page
 *   - VoiceBar's device picker: a popover anchored to its button
 *   - AgentModelOverride's confirm: inline, in the row it confirms
 */

import { X } from 'lucide-react';
import type { ReactNode } from 'react';
import { Divider } from './Divider';
import { ICON } from './icons';
import { IconButton } from './IconButton';
import { Modal } from './Modal';

export type DialogSize = 'sm' | 'md' | 'lg';

export const DIALOG_SIZE: Record<DialogSize, string> = {
  sm: 'max-w-[400px]',
  md: 'max-w-[560px]',
  lg: 'max-w-[880px]',
};

/** the box's layout; its surface is the Modal's `Sheet level="overlay"` at the
 *  sheet radius (frosted by glass.css where allowed). md and lg fill the phone
 *  screen; sm keeps its card shape. */
const BOX = 'w-full md:max-h-[85vh]';
const PHONE_SHEET = ' max-md:h-full max-md:max-w-none';

export function Dialog({
  open, onClose, size = 'md', tall, title, header, closeLabel = 'close', ariaLabel, children, footer, overlayClassName,
}: {
  open: boolean;
  onClose: () => void;
  size?: DialogSize;
  /** a reading view (a long log): the box takes the full 85% of the window
   *  height instead of sizing to its content, so the body scrolls at length.
   *  Not for forms or confirmations. */
  tall?: boolean;
  /** the dialog heading; also the accessible name unless `ariaLabel` is given */
  title?: ReactNode;
  /** a richer header than a title (replaces `title` in the band) */
  header?: ReactNode;
  /** the close icon's accessible name */
  closeLabel?: string;
  ariaLabel?: string;
  children?: ReactNode;
  /** actions, right-aligned, in the footer band */
  footer?: ReactNode;
  /** the fixed wrapper's classes (its phone anchoring only; never a box) */
  overlayClassName?: string;
}) {
  const label = ariaLabel ?? (typeof title === 'string' ? title : undefined);
  const sheet = size !== 'sm';
  return (
    <Modal
      open={open}
      onClose={onClose}
      ariaLabel={label}
      overlayClassName={overlayClassName ?? (sheet ? 'md:p-3xl' : 'p-lg md:p-3xl')}
      dialogClassName={`${BOX}${sheet ? PHONE_SHEET : ''} ${tall ? 'md:h-[85vh]' : ''} ${DIALOG_SIZE[size]}`}
      dragToClose={sheet}
      phoneFull={sheet}
    >
      <div data-dialog-zone="header" data-drag-handle="" className="flex min-h-[52px] shrink-0 touch-none items-center gap-md bg-band px-xl">
        <div className="min-w-0 flex-1">
          {header ?? (title != null && <h2 className="text-subhead font-semibold text-fg">{title}</h2>)}
        </div>
        <IconButton label={closeLabel} variant="ghost" size="compact" onClick={onClose}>
          <X size={ICON.control} strokeWidth={1.5} />
        </IconButton>
      </div>
      <Divider placement="row" />
      <div data-dialog-zone="body" className="flex min-h-0 flex-1 flex-col gap-lg overflow-y-auto p-xl">
        {children}
      </div>
      {footer != null && (
        <>
          <Divider placement="row" />
          <div data-dialog-zone="footer" className="flex min-h-[60px] shrink-0 items-center justify-end gap-sm bg-band px-xl">
            {footer}
          </div>
        </>
      )}
    </Modal>
  );
}
