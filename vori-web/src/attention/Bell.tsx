/**
 * The bell: the outstanding count's single home, docked at the right end
 * of the global top bar on every width — in flow, occupying real layout
 * space, so it can never overlap a pane. (The earlier fixed-overlay
 * placement is deliberately overridden by the shell brief; the
 * staged attention-panel spec §1 is updated to match. A phone-only
 * Tasks-tab badge + header opener briefly stood in for it and was reverted:
 * the bell belongs in the top bar on every
 * width, exactly as on desktop.) Click always toggles the panel; Esc
 * closes it (keyboard-initiated → no animation, motion rule 4). The count
 * is the one thing here that moves: a single tick on change, never a
 * pulse, never a repeat; the icon itself never moves.
 * Flat, not a chip (mobile chrome): the bar it sits on is
 * --bg-raised now, so the control shows no border and no fill of its own
 * — only a hover surface, one step up from the bar. `data-attention-bell`
 * is what the panel's click-out exempts, so tapping the bell to close the
 * panel doesn't also reopen it via this button's own onClick in the same
 * gesture. On a phone the panel is a page (`/attention`, mobile nav v2 C5):
 * the bell opens it, and on it the bell goes back.
 */

import { Bell as BellIcon } from 'lucide-react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useAction } from '../keys/useAction';
import { goBack } from '../app/phoneNav';
import { useIsDesktop } from '../app/useBreakpoint';
import { TickNumber } from '../app/motion';
import { useStage, useStageItems } from './stage';
import { ICON } from '../components/icons'
import { IconButton } from '../components/IconButton';

export function Bell() {
  const { count } = useStageItems();
  const panelOpen = useStage((s) => s.panelOpen);
  const toggle = useStage((s) => s.togglePanel);
  const close = useStage((s) => s.closePanel);
  // On a phone the panel is the /attention page: the bell is lit while you are
  // on it, and tapping it there goes back to where you came from
  const isDesktop = useIsDesktop();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const onPage = !isDesktop && pathname === '/attention';

  useAction('overlay.close', () => close(false), { enabled: panelOpen });

  return (
    <IconButton
      variant="ghost" size="compact" tooltip={false}
      label={`attention — ${count} outstanding`}
      aria-expanded={panelOpen || onPage}
      data-attention-bell
      onClick={() => (onPage ? goBack(navigate, pathname) : toggle(true))}
      className="shrink-0 gap-xs px-sm"
    >
      {/* the icon is static — the count beside it ticks once per change
          (--dur-micro, transitions so it retargets; surface brief §2) */}
      <BellIcon size={ICON.control} strokeWidth={1.5} className="text-fg" />
      <span className="font-mono text-label font-semibold">
        <TickNumber value={count > 0 ? String(count) : ''} style={{ color: 'var(--accent-text)' }} />
      </span>
    </IconButton>
  );
}
