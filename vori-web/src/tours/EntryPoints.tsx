/**
 * The ways into a tour (guided-tours design §3 "Entry points"). Every one
 * of them runs `/tour` through the command door — the same command voice
 * reaches — so a tour only ever starts on the user's click or their word.
 *
 * - `FirstRunOffer`: the one-time card on Home, "Take a tour / Not now".
 *   Shown while the server says the offer stands (not seen, not declined);
 *   Not now declines it for good, and closing it any other way is fine too.
 * - The Help page's strip and the native Help menu's Take the Tour, which
 *   call `startTour('first-run')` directly.
 * - `TourReplayLink`: the quiet, always-there replay, at the foot of every
 *   ⓘ panel — beside the help it belongs with, on the phone's sheet as
 *   well as the desktop flyout, and never a banner or a nav item.
 */

import { pendingAct } from '../components/pendingAction';
import { Button } from '../components/Button';
import { PendingButton } from '../components/PendingButton';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';
import { useTour } from './store';
import { useUpdates } from '../store/slices';
import { whatsNewTour } from './whatsNew';
import { Card } from '../components/Card';

/** The one door: also the Help page's and the native Help menu's
 *  Take the tour (help/menu.ts, screens/help/HelpScreen.tsx). */
export function startTour(arg: string) {
  return pendingAct('session_command', { name: 'tour', arg }, (ok, why) => {
    if (!ok) useLive.getState().toast(why || 'the tour did not start', true);
  });
}

export function FirstRunOffer() {
  const offer = useSession((s) => s.data.tour?.offer === true);
  const running = useTour((s) => s.run !== null);
  if (!offer || running) return null;
  return (
    <Card className="vori-mark-enter mx-2xl mb-sm flex shrink-0 flex-wrap items-center gap-md"
         data-testid="tour-offer">
      <span className="min-w-0 flex-1 text-body text-fg-muted">New here? Ginu can show you around the main screens.</span>
      <PendingButton type="button" className="vori-tap-min rounded-sm px-sm py-2xs text-body text-fg-muted hover:text-fg"
                     onClick={() => startTour('decline')}>Not now</PendingButton>
      <PendingButton type="button" className="vori-tap-min rounded-sm bg-fg px-md py-2xs text-body text-bg"
                     onClick={() => startTour('first-run')}>Take a tour</PendingButton>
    </Card>
  );
}

/** Settings → Updates: the what's-new tour, beside the running version. */
export function WhatsNewButton({ onNothing }: { onNothing?: (nothing: boolean) => void }) {
  const running = useTour((s) => s.run !== null);
  const known = useSession((s) => s.data.tour !== undefined);
  const seen = useSession((s) => s.data.tour?.seen?.['whats-new']);
  const current = useUpdates((s) => s.data.current);
  if (!known) return null;
  // Decided here, the same way the tour decides it (findTour), so an empty
  // answer never starts a tour only to end it for the voice side alone.
  const click = () => {
    if (!whatsNewTour({ seen, current }).steps.length) { onNothing?.(true); return; }
    onNothing?.(false);
    return startTour('whats-new');
  };
  return (
    <div className="py-2xs">
      <Button size="compact" disabled={running} onClick={click}>See what’s new</Button>
    </div>
  );
}

export function TourReplayLink({ onStart }: { onStart?: () => void }) {
  const running = useTour((s) => s.run !== null);
  // an engine older than tours publishes no slot: no link to a dead door
  const known = useSession((s) => s.data.tour !== undefined);
  if (running || !known) return null;
  return (
    <PendingButton type="button" className="vori-tap-min self-start rounded-sm text-body text-fg-faint hover:text-fg-muted"
                   onClick={() => { onStart?.(); return startTour('first-run'); }}>
      Take the tour
    </PendingButton>
  );
}
