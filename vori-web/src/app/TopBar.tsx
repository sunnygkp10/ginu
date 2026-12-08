/**
 * The one global top bar (shell brief + addendum): a single
 * horizontal line spanning the FULL viewport width — over the nav rail
 * too, so every column hangs beneath the same edge. Left to right: the
 * STATIC Ginu logo (an identity mark, never a status indicator —
 * liveness lives in the rail footer), the beta mark beside it, then the
 * global session facts
 * (time · model), then one slot that shows either `RemoteChip` (a phone
 * is attached to THIS session, useful only to the Mac watching it) or
 * `RemoteSessionControls` (time-left + Disconnect, on whichever client
 * IS the remote peer — never both, see below), the machine chip, the
 * connection badge, and the bell docked at the right end: in flow,
 * occupying real space, unable to overlap anything.
 *
 * Screen-specific controls do NOT hoist here (addendum §B): they are
 * screen state, not global chrome, and a bar whose contents change per
 * route is the restlessness this bar exists to remove. The breadcrumb
 * lives with each screen's own content for the same reason (crumbs.tsx).
 * HEIGHT (placement call): 56px below `md` — a proper phone
 * app bar, not the 48px desktop strip shrunk onto a touch screen — and
 * 48px at `md` and up, unchanged. `h-14`/`md:h-12` are Tailwind's own
 * scale, not a one-off pixel.
 * There used to be a second row below the bar on narrow screens, just for
 * the remote client's time-left and Disconnect (mobile chrome). Deleted the
 * same day, from a real phone: on a screen this short, a whole strip for a
 * countdown and one button was costing more room than it earned, and the chip
 * it displaced (`RemoteChip`) was telling the phone something the phone
 * already knew. `RemoteSessionControls` now folds both facts into the one row,
 * on every width. The rendered height is still measured and published as
 * `--phone-topbar-h` — the scratchpad's full-height sheet anchors to that var
 * rather than a hardcoded assumption (scratchpad/panel.tsx) — in case content ever
 * wraps to a second line on a narrow enough screen.
 */

import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ChevronLeft } from 'lucide-react';
import { Bell } from '../attention/Bell';
import { IdeChip } from '../components/IdeChip';
import { ResyncButton } from '../components/ResyncButton';
import { ModelModeChip } from './ModelModeChip';
import { RemoteChip } from '../components/RemoteChip';
import { UpdateChip } from '../components/UpdateChip';
import { ConnBadge } from '../components/VoiceBar';
import { RemoteSessionControls } from '../remote/RemoteSessionControls';
import { useRemoteEnd } from '../remote/endContext';
import { useSession } from '../store/slices';
import { useWired } from '../store/wired';
import { useIsDesktop } from './useBreakpoint';
import { isTabRoot, phoneChromeFor } from './phoneChrome';
import { goBack } from './phoneNav';
import { HelpMenu } from '../help/HelpMenu';
import { SearchButton } from '../search/SearchButton';
import { BRAND } from '../brand';
import { GinuLockup } from '../components/GinuLockup';
import { Divider, DividerGroup } from '../components/Divider';
import { ICON } from '../components/icons'
import { IconButton } from '../components/IconButton';
import { InfoIcon } from '../infopanel/InfoIcon';
import { infoContent, type InfoSurface } from '../infopanel/content';

function SessionFacts() {
  const session = useSession((s) => s.data);
  const wired = useWired({ slices: ['session'] });
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(t);
  }, []);
  if (!wired.wired) return null;
  const total = session.started_at > 0
    ? Math.max(session.duration_s, Math.floor(now - session.started_at))
    : session.duration_s;
  const pad = (n: number) => String(n).padStart(2, '0');
  return (
    <DividerGroup className="hidden gap-md font-mono text-body text-fg-muted sm:flex">
      <span>
        {Math.floor(total / 3600)}:{pad(Math.floor((total % 3600) / 60))}:{pad(total % 60)}
      </span>
      <ModelModeChip model={session.model} rawMode={session.permission_mode} />
    </DividerGroup>
  );
}

/** The phone's bar (mobile nav v2 §1): back · title · search · bell, the
 *  same on every tab and page. Everything else the desktop bar carries has
 *  a phone home elsewhere — the machine, session and sign-in on the Profile
 *  tab, the update pip on its avatar, connection and voice state on the
 *  strip. Chosen by width, not hidden: below md this is the only header. */
function PhoneHeader() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { title, parentTo, infoSurface } = phoneChromeFor(pathname);
  // the page's own ⓘ steps aside on a phone (InfoIcon); this is its one home
  const info = infoSurface && infoSurface in infoContent() ? (infoSurface as InfoSurface) : null;
  const parentTitle = parentTo ? phoneChromeFor(parentTo).title || 'Home' : null;
  return (
    <header className="flex h-14 items-center gap-2xs bg-bar shadow-elev-bar pl-sm pr-sm">
      {!isTabRoot(pathname) && parentTo && (
        <IconButton variant="ghost" size="compact" tooltip={false}
                    label={`back to ${parentTitle}`}
                    onClick={() => goBack(navigate, pathname)} className="shrink-0">
          <ChevronLeft size={ICON.nav} strokeWidth={1.5} />
        </IconButton>
      )}
      {pathname === '/' ? (
        // Home's title slot is the brand (face mark + the drawn wordmark),
        // not a link — Home is already the page.
        <span className="flex select-none items-center gap-xs pl-sm">
          <GinuLockup beta />
        </span>
) : (
        <span className="min-w-0 truncate pl-sm text-subhead font-semibold text-fg">{title}</span>
      )}
      <span className="flex-1" />
      {/* two bare icons with room between them and a hairline, icon-high,
          rather than a box round either */}
      <span className="flex items-center gap-md pr-2xs">
        {info && <InfoIcon surface={info} inBar />}
        <ResyncButton />
        <SearchButton />
        <Divider placement="bar" />
        <Bell />
      </span>
    </header>
  );
}

export function TopBar() {
  const end = useRemoteEnd();
  const isDesktop = useIsDesktop();

  const wrap = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const root = document.documentElement;
    // Same measurement idiom VoiceBar and PhoneTabBar use on themselves:
    // publish the rendered height rather than let a consumer guess it.
    // Desktop never varies (48px, always one row) so nothing subscribes
    // to it there, and the var is removed rather than left stale.
    const publish = () => {
      if (!isDesktop) root.style.setProperty('--phone-topbar-h', `${el.getBoundingClientRect().height}px`);
      else root.style.removeProperty('--phone-topbar-h');
    };
    publish();
    const ro = new ResizeObserver(publish);
    ro.observe(el);
    return () => { ro.disconnect(); root.style.removeProperty('--phone-topbar-h'); };
  }, [isDesktop]);

  const desktopHeader = (
    <header className="flex h-14 items-center gap-md bg-bar shadow-elev-bar px-lg md:h-12">
        {/* static: no state colour, no animation, no reaction to anything
            — but it IS the way home: a real link, flat, a hover surface on
            a desktop and the 44px hit area on a phone (vori-tap-min) */}
        <Link
          to="/"
          aria-label={`${BRAND.name} — home`}
          className="vori-tap-min -ml-sm flex select-none items-center gap-xs rounded-sm py-2xs pl-sm pr-sm transition hover:bg-hover-raised"
        >
          {/* face + name + beta tag: one lockup inside the link's hover
              surface (see GinuLockup for the optical alignment) */}
          <GinuLockup beta />
        </Link>
        <span className="flex-1" />
        <DividerGroup className="flex gap-md">
        <IdeChip />
        <SessionFacts />
        {/* Exactly one of these two, never both: `end` is non-null only on
            the device PairGate itself carried to `connected` — the remote
            client's own screen — which is the one client `RemoteChip`
            must never appear on (it answers "is a phone attached to ME",
            a question only the Mac has). */}
        {end ? <RemoteSessionControls onEnd={end} /> : <RemoteChip />}
        {/* Desktop: the one help/feedback menu. The machine picker is gone
            from the bar — a desktop app is local and always current; a
            remote client gets only the resync icon (nothing renders when
            this is not a remote client). The machine/connection row is
            still on the phone's More tab (mobile-view R1). */}
        <ResyncButton />
        <HelpMenu />
        {/* The update indication (§4.2, D6; FR-7): persistent, quiet, and
            gone the moment it is dismissed. It renders itself away when
            there is nothing to say, so there is no condition here — and
            it cannot change this header's height, which is fixed. */}
        <UpdateChip />
        {/* wrapper: the badge truncates (overflow hidden), which would clip
            the separator drawn on its left edge; empty:hidden so a badge
            that renders nothing leaves no gap or stray line */}
        <span className="flex items-center empty:hidden"><ConnBadge /></span>
        <SearchButton />
        <Bell />
        </DividerGroup>
    </header>
  );

  return (
    <div ref={wrap} className="flex shrink-0 flex-col">
      {/* CHROME IS RAISED (mobile chrome): the bar, the rail
          and the phone tab bar all sit on --bg-raised; the content beneath
          stays on --bg, the reading surface, never sunk. The hairline
          border marks where chrome ends. Same shade on every width. */}
      {isDesktop ? desktopHeader : <PhoneHeader />}
    </div>
  );
}
