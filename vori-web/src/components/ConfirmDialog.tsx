/**
 * The one confirmation: a `Dialog` at the small size (400px) with a title, a body, and a
 * footer of Cancel plus a single confirm button (primary or danger).
 * Every caller keeps its own copy and handlers; this owns only the shape,
 * so two confirmations in a row are the same width and padding.
 *
 * `pending` spins the confirm button, disables Cancel and refuses to close
 * (scrim, Escape-via-onClose) until the work settles. `asForm` wraps the
 * body in a form so Enter in a field confirms — the confirm button, which
 * lives in the footer band, becomes the form's submit button (`form=` id).
 */

import { useId, type ReactNode } from 'react';
import { Button } from './Button';
import { Dialog } from './Dialog';

export function ConfirmDialog({
  open, onClose, title, ariaLabel, children, confirmLabel, onConfirm, variant = 'primary',
  pending = false, confirmDisabled = false, cancelLabel = 'Cancel', asForm = false,
  overlayClassName,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  ariaLabel?: string;
  /** the body: copy, and any inline error the caller wants above the buttons */
  children?: ReactNode;
  confirmLabel: ReactNode;
  /** may return a promise: the confirm button spins until it settles */
  onConfirm: () => unknown;
  variant?: 'primary' | 'danger';
  pending?: boolean;
  confirmDisabled?: boolean;
  cancelLabel?: ReactNode;
  asForm?: boolean;
  /** the fixed wrapper's classes (e.g. a phone top-offset for a keyboard) */
  overlayClassName?: string;
}) {
  const formId = useId();
  const footer = (
    <>
      <Button variant="ghost" size="compact" type="button" disabled={pending} onClick={onClose}>{cancelLabel}</Button>
      <Button variant={variant} size="compact" type={asForm ? 'submit' : 'button'} form={asForm ? formId : undefined} pending={pending}
              disabled={pending || confirmDisabled} onClick={asForm ? undefined : onConfirm}>
        {confirmLabel}
      </Button>
    </>
  );
  const guardedClose = () => { if (!pending) onClose(); };
  return (
    <Dialog open={open} onClose={guardedClose} size="sm" title={title} ariaLabel={ariaLabel}
            overlayClassName={overlayClassName}
            footer={footer}>
      {asForm ? (
        <form id={formId} className="contents" onSubmit={(e) => { e.preventDefault(); onConfirm(); }}>
          {children}
        </form>
      ) : children}
    </Dialog>
  );
}
