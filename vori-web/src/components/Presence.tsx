import { cloneElement, isValidElement, useRef, type HTMLAttributes, type ReactNode } from 'react';
import { phaseClass, usePresence } from '../app/motion';

/** Retain a conditional DOM surface through its exit without a layout wrapper.
 * Use on panels, forms and feedback, never on a live transcript. */
export function Presence({ children }: { children: ReactNode }) {
  const child = isValidElement<HTMLAttributes<HTMLElement>>(children) ? children : null;
  const last = useRef(child);
  if (child) last.current = child;
  const presence = usePresence(Boolean(child), true);
  if (!presence.mounted || !last.current) return null;
  return cloneElement(last.current, {
    className: `${last.current.props.className ?? ''} ${phaseClass('fade', presence.phase, presence.instant)}`,
    // The existing presence helper waits for this element's computed duration.
    ...{ ref: presence.ref },
    ...(child ? {} : { inert: '', 'aria-hidden': true }),
  });
}
