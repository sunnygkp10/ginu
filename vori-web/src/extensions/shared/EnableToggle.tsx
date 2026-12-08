/**
 * The pause switch (extshell brief) — the one new primitive this task
 * adds; every Extensions area reuses this exact component rather than
 * rolling its own. A real `role="switch"`, not a styled checkbox, so it
 * reads correctly to a screen reader and to keyboard `Space`/`Enter`
 * (native `<button>` gives both for free).
 *
 * Presentational only: it fires `onToggle` with the next value and
 * touches nothing else — no store, no verb call. The caller decides what
 * flipping `enabled` means and writes it back down as a new prop.
 *
 * The thumb slides on `transform` at `--dur-swap` (duration-swap), the
 * app's one "flip a small control" timing (nav's rail marker uses the
 * same token). Reduced motion is handled for free: index.css's global
 * `prefers-reduced-motion` block strips `transform` out of every
 * element's transitionable properties, so the thumb jumps instead of
 * sliding — no separate branch needed here.
 */
import { PendingButton } from '../../components/PendingButton';

export function EnableToggle({ enabled, onToggle, disabled = false, pending = false, label }: {
  enabled: boolean;
  onToggle: (next: boolean) => void;
  disabled?: boolean;
  pending?: boolean;
  /** accessible name — the item this switch pauses, e.g. "escalate" */
  label?: string;
}) {
  return (
    <PendingButton pending={pending}
      type="button"
      role="switch"
      aria-checked={enabled}
      aria-label={label}
      style={{ color: enabled ? 'var(--bg)' : 'var(--fg)' }}
      disabled={disabled}
      onClick={() => onToggle(!enabled)}
      className={`vori-tap-min relative inline-flex h-5 w-9 shrink-0 items-center rounded-pill border transition-colors duration-swap disabled:cursor-not-allowed disabled:opacity-50 ${
        enabled ? 'border-ok bg-ok' : 'border-line bg-line'
      }`}
    >
      <span
        aria-hidden
        className="pointer-events-none block h-3.5 w-3.5 rounded-pill bg-bg transition-transform duration-swap ease-move"
        style={{ transform: enabled ? 'translateX(17px)' : 'translateX(2px)' }}
      />
    </PendingButton>
  );
}
