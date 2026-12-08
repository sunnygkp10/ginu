/**
 * The native Help menu's page half (in-app help design §4). The shell's
 * Help items show the window and emit `vori://open-help` with a target
 * (`vori-desktop/src-tauri/src/menu.rs` `HELP_ITEMS`); this is the one
 * place that knows what each target means, so the shell knows no routes.
 * The page's Help strip offers the same items.
 */

import { useFeedbackShell } from '../feedback/FeedbackModule';
import { useWiredStore } from '../store/wired';
import { useSession } from '../store/slices';
import { startTour } from '../tours/EntryPoints';
import { useTour } from '../tours/store';

export const HELP_TARGETS = ['tour', 'index', 'shortcuts', 'bug', 'whats-new'] as const;
export type HelpTarget = (typeof HELP_TARGETS)[number];

const feedbackWired = () => {
  const s = useWiredStore.getState();
  return Boolean(s.ready && s.acts?.has('feedback_excerpt') && s.acts.has('feedback_submit'));
};

/** Act on one Help menu target. An unknown target does nothing and says so
 *  in the console — it never falls back to some other page. Report a Bug
 *  with feedback unwired opens Help instead, where the strip shows what
 *  this build offers. */
export function openHelpTarget(target: unknown, navigate: (to: string) => void): void {
  switch (target) {
    case 'tour':
      // an engine older than tours publishes no slot: Help, not a dead door;
      // a tour already running is left alone
      if (useSession.getState().data.tour === undefined) navigate('/help');
      else if (useTour.getState().run === null) void startTour('first-run');
      return;
    case 'index': navigate('/help'); return;
    case 'shortcuts': navigate('/settings/shortcuts'); return;
    case 'whats-new': navigate('/settings/updates'); return;
    case 'bug':
      if (feedbackWired()) useFeedbackShell.getState().setOpen(true, 'bug');
      else navigate('/help');
      return;
    default:
      console.warn('[help] unknown Help menu target', target);
  }
}
