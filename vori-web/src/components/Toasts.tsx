/** Toast: act results, transient only (export component inventory). */

import { useEffect, useRef, useState } from 'react';
import { phaseClass, usePresence } from '../app/motion';
import { useLive, type Toast } from '../store/live';
import { Button } from './Button';

/**
 * The store drops a toast from `toasts` the instant its timer fires — a
 * bare `.map()` over that array would unmount each one with no exit, the
 * same bug A1 had (motion audit A9). `shown` is a local superset that
 * keeps a toast mounted until its own exit finishes, then `onExited`
 * drops it for good; `present` is the one signal each row watches.
 */
export function Toasts() {
  const toasts = useLive((s) => s.toasts);
  const [shown, setShown] = useState<Toast[]>([]);

  useEffect(() => {
    setShown((prev) => {
      const known = new Set(prev.map((t) => t.id));
      const added = toasts.filter((t) => !known.has(t.id));
      return added.length ? [...prev, ...added] : prev;
    });
  }, [toasts]);

  if (shown.length === 0) return null;
  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-20 z-50 flex flex-col items-center gap-sm md:bottom-6">
      {shown.map((t) => (
        <ToastRow
          key={t.id}
          t={t}
          present={toasts.some((x) => x.id === t.id)}
          onExited={() => setShown((prev) => prev.filter((x) => x.id !== t.id))}
        />
      ))}
    </div>
  );
}

function ToastRow({ t, present, onExited, action }: {
  t: Toast; present: boolean; onExited: () => void;
  action?: { label: string; run: () => void };
}) {
  const presence = usePresence(present, true);
  useEffect(() => {
    if (!presence.mounted) onExited();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [presence.mounted]);
  if (!presence.mounted) return null;
  return (
    <div
      ref={presence.ref}
      role="status"
      className={`pointer-events-auto flex items-center gap-md rounded-raised border bg-overlay px-lg py-sm font-mono text-body ${phaseClass('toast', presence.phase, presence.instant)}`}
      style={{
        borderColor: t.error ? 'var(--error)' : 'var(--line)',
        color: t.error ? 'var(--error)' : 'var(--fg)',
      }}
    >
      {t.text}
      {action && <Button size="compact" disabled={!present} onClick={action.run}>{action.label}</Button>}
    </div>
  );
}

/** Transient local actions use the same presentation and motion as act-result
 * toasts. The callback ref prevents incidental parent renders extending TTL. */
export function ActionToast({ message, onDismiss, duration = 6000 }: {
  message: { text: string; label: string; run: () => void } | null;
  onDismiss: () => void;
  duration?: number;
}) {
  const last = useRef(message);
  const dismiss = useRef(onDismiss);
  const invoked = useRef(false);
  dismiss.current = onDismiss;
  if (message) last.current = message;
  useEffect(() => {
    if (!message) return;
    invoked.current = false;
    const timer = setTimeout(() => dismiss.current(), duration);
    return () => clearTimeout(timer);
  }, [message, duration]);
  const m = last.current;
  if (!m) return null;
  return <div className="pointer-events-none fixed inset-x-0 bottom-20 z-50 flex justify-center md:bottom-6">
    <ToastRow t={{ id: 0, text: m.text, error: false }} present={Boolean(message)} onExited={() => {}}
      action={{ label: m.label, run: () => { if (invoked.current) return; invoked.current = true; dismiss.current(); m.run(); } }} />
  </div>;
}
