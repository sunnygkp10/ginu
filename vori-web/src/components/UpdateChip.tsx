/**
 * The update indication (updates-and-distribution §4.2, D6; FR-7).
 *
 * One chip in the top bar, beside `MachineChip`, reading `0.2.0
 * available` and routing to `/settings/updates`. It is persistent, quiet,
 * out of the conversation's way, and that is the whole of it.
 *
 * What it deliberately is NOT:
 *
 * - **Not a banner.** A full-width strip across the top of the app is how
 *   a UI stops being read: `StaleBundleBanner` was exactly that, fired on
 *   every unrebuilt bundle, and was removed for it. This chip is the only
 *   place Ginu says a newer version exists.
 * - **Not a toast.** `Toasts.tsx` says what toasts are — act results,
 *   transient only. FR-7 asks for persistent; wrong lifetime.
 * - **Never spoken.** No `Mouth.say`, no attention-queue entry, no sound,
 *   not ever. The same rule extension auto-updates already run under:
 *   flagged, not told.
 *
 * The rule is `available && latest !== dismissed` — an exact string
 * comparison against what the person waved away, so 0.2.1 raises the chip
 * again on its own with nothing to clear (§4.4, FR-11).
 *
 * **Motion (§4.3, D7).** The slice is pushed the moment a check resolves,
 * never deferred to a session-idle queue — `scratchpad-lags-announcement`
 * is the record of what a second queue costs. What makes the arrival
 * non-interrupting is what it does, not when: it enters on `--dur-enter`
 * / `--ease-enter` and leaves on `--dur-exit` (the `toast` phase classes,
 * which are exactly those tokens), steals no focus, changes no route, and
 * cannot reflow anything — the header is a fixed `h-14 md:h-12`, so the
 * chip arriving or leaving never moves the conversation beneath it. Under
 * `prefers-reduced-motion` the global block in index.css strips transform
 * out of every transition, so the entrance becomes a plain fade.
 */

import { Link } from 'react-router-dom';
import { phaseClass, usePresence } from '../app/motion';
import { useUpdateAvailable, useUpdates } from '../store/slices';

export function UpdateChip() {
  const u = useUpdates((s) => s.data);

  // The no-fake-data rule (frontend-arch §7): `available` defaults false,
  // so a never-received slice shows nothing anyway — but gate on the
  // received version too, so this reads the same way as every other
  // surface rather than relying on a default happening to be falsy.
  const show = useUpdateAvailable();
  const presence = usePresence(show, true);

  // Held mounted through its own exit, so the removal gets `--dur-exit`
  // rather than vanishing between frames.
  if (!presence.mounted) return null;

  return (
    <Link
      ref={presence.ref}
      to="/settings/updates"
      // The accessible name says what it is and what clicking does; the
      // visible text alone ("0.2.0 available") is a fragment out of
      // context (NFR Accessibility). A real link, so it is in the tab
      // order and reachable by keyboard for free.
      aria-label={`Ginu ${u.latest} is available — open update settings`}
      className={`vori-tap-min flex shrink-0 items-center gap-xs whitespace-nowrap rounded-sm px-sm py-xs font-mono text-body font-medium text-fg-muted transition hover:bg-hover-raised ${phaseClass('toast', presence.phase, presence.instant)}`}
    >
      {/* the one mark of colour: an update is worth noticing and nothing
          more. No count, no badge, no pulse — a dot that moves would be a
          second way of interrupting. */}
      <span aria-hidden className="h-[5px] w-[5px] shrink-0 rounded-pill bg-accent" />
      {u.latest} available
    </Link>
  );
}
