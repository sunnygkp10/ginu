/**
 * The one unfinished-not-broken component (frontend-arch §7.3). Renders in
 * place of any region whose slices/acts this server does not serve. No fake
 * chrome behind it, no zeroes, no empty charts.
 */

import { Button } from './Button';
import { Tooltip } from './Tooltip';

export function NotWired({ what }: { what: string }) {
  return (
    <div className="flex min-h-24 flex-1 items-center justify-center rounded-md border border-dashed border-line p-2xl">
      <span className="font-mono text-body text-fg-faint">
        {what} — not wired to a backend yet
      </span>
    </div>
  );
}

/** Disabled control affordance for a missing act — same rule, button-shaped.
 *  A disabled native button fires no pointer events at all (browser
 *  behaviour, not React's), so the tooltip trigger is the wrapping span
 *  instead — the button just goes along for the ride, `pointer-events:
 *  none` so it never steals the hover from it. */
export function NotWiredButton({ label }: { label: string }) {
  return (
    <Tooltip content="not wired to a backend yet">
      <span className="inline-flex cursor-not-allowed">
        <Button variant="secondary" size="compact" disabled className="pointer-events-none">
          {label}
        </Button>
      </span>
    </Tooltip>
  );
}
