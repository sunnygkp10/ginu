import { useEffect, useRef } from 'react';
import { dispatcher, type ActionHandler } from './dispatch';

/**
 * Subscribe a component to an action id for as long as it is mounted and
 * `enabled`. The handler may close over fresh state: the latest one is called.
 * Subscribing when enabled flips on puts this handler on top of the stack,
 * which is what makes Escape close the most recently opened overlay.
 */
export function useAction(id: string, handler: ActionHandler, opts: { enabled?: boolean; when?: () => boolean; within?: () => Element | null } = {}): void {
  const latest = useRef(handler);
  latest.current = handler;
  const when = useRef(opts.when);
  when.current = opts.when;
  const within = useRef(opts.within);
  within.current = opts.within;
  const enabled = opts.enabled ?? true;
  useEffect(() => {
    if (!enabled) return undefined;
    return dispatcher.subscribe(id, (e) => latest.current(e), {
      when: () => (when.current ? when.current() : true),
      within: within.current ? () => within.current?.() ?? null : undefined,
    });
  }, [id, enabled]);
}
