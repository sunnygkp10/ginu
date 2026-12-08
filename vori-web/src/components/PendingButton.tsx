import { forwardRef, useRef, useState, type ButtonHTMLAttributes, type MouseEvent } from 'react';
import { useLive } from '../store/live';

export type PendingButtonProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'onClick'> & {
  pending?: boolean;
  /** Draw the current children while pending instead of the frozen idle ones:
   *  for an optimistic control whose icon already shows the intended value. */
  liveWhilePending?: boolean;
  onClick?: (event: MouseEvent<HTMLButtonElement>) => unknown;
};

/** Native button styling, with one pending treatment for callbacks and promises.
 * Keep the idle content mounted so its label and dimensions never flicker. */
export const PendingButton = forwardRef<HTMLButtonElement, PendingButtonProps>(function PendingButton(
  { pending = false, liveWhilePending = false, disabled, children, className = '', onClick, ...props }, ref,
) {
  const [working, setWorking] = useState(false);
  const lock = useRef(false);
  const busy = pending || working;
  const idle = useRef(children);
  if (!busy) idle.current = children;
  return <button {...props} ref={ref} disabled={disabled || busy}
    aria-busy={busy || undefined}
    className={`vori-pending-button ${className}`}
    onClick={(event) => {
      if (lock.current || busy) return;
      const result = onClick?.(event);
      if (result && typeof (result as PromiseLike<unknown>).then === 'function') {
        lock.current = true;
        setWorking(true);
        // Existing handlers may consume refusals; surface unhandled rejections.
        const settle = () => { lock.current = false; setWorking(false); };
        void Promise.resolve(result).then(settle, (error: unknown) => {
          settle();
          useLive.getState().toast(error instanceof Error ? error.message : 'The action could not be completed.', true);
        });
      }
    }}>
    <span className="vori-button-label">{busy && !liveWhilePending ? idle.current : children}</span>
    <span className="vori-button-progress" aria-hidden="true"><span className="vori-button-spinner" /></span>
  </button>;
});
