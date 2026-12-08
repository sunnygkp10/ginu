/**
 * Nav rail (Slack-style restyle, look-and-see build): a single fixed
 * width, RAIL_WIDTH, that never changes. Each item stacks its icon over
 * its label instead of running them in a row — sized so the longest
 * label, Extensions, sits on one line. The rail begins BELOW the global
 * top bar, which carries the static logo — the state-coloured face at
 * the rail top is deliberately gone (shell brief : the identity
 * mark never animates, liveness stays in the footer). The rail is
 * raised chrome (bg-raised, mobile chrome), so the active
 * marker is fg + a 2px fg left bar on --bg, the content's own shade —
 * accent identifies the current destination as well as attention. The bar is
 * ONE element that floats to the active item on `transform` (§4.7: transform
 * only, never a per-item border switching on and off) — strong ease-out at
 * --dur-swap, so it leaves the moment you click and settles fast; it lands
 * without motion on first paint and under reduced motion (§4.9).
 *
 * Secondary navigation (block 10o): on a section WITH children (the
 * manifest in sections.ts — Settings, Extensions) a ~190px child column
 * sits between rail and content — an explicit rule keyed on the route,
 * not a width accident. The child column's active bar is the rail's bar
 * (same hook, same classes); the column is chrome, so it rides the
 * section crossfade and never floats in on its own. Work (D14) is the
 * third child-bearing section: products · projects. Phone: four tabs —
 * Home, Live, Library, Profile (mobile nav v2), under the voice strip
 * (PhoneBottomChrome below). Every surface exists on a phone; the tabs are
 * hubs over them.
 */

import {
  Activity, Briefcase, Database, GitBranch, House, Library, Menu, Package,
  SlidersHorizontal, SquareKanban, Terminal,
} from 'lucide-react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import { Fragment, useEffect, useRef, useState } from 'react';
import { countActionable, useStage, useStageItems, useStageReady } from '../attention/stage';
import { connection } from '../connection/connection';
import { Tooltip } from '../components/Tooltip';
import { SubNavRow } from '../components/SubNav';
import { VoiceStrip } from '../components/VoiceStrip';
import { Avatar } from '../components/Avatar';
import { NavBadge } from '../components/NavBadge';
import { FeedbackBugRailButton } from '../feedback/FeedbackModule';
import { RAIL_ITEM_CLASS, RailItemBody, RailTip, railItemStyle, useNavLabels } from './RailNavItem';
import { allChildren, childKeyFor, childSectionFor, markKeyboardNav, recentKeyboardNav } from './sections';
import { composeReport, useViewReport } from './viewReport';
import { extensionsRailTo } from './extensionsRail';
import { isRunning } from '../screens/shell/shellState';
import { useLive } from '../store/live';
import { useExtensions, useSession, useShells, useUpdateAvailable } from '../store/slices';
import { useView } from '../store/view';
import { useRunningCount } from '../store/projections';
import { WantLinger, toWant, wantedKeys } from '../connection/surfaceWants';
import { useSearchUi } from '../search/searchUi';
import { useTermStore } from '../store/agentTerm';
import { useWiredStore } from '../store/wired';
import { useFloatingMarker } from './useFloatingMarker';
import { ChildColumn } from './ChildColumn';
import { phoneChromeFor } from './phoneChrome';
import { useIsDesktop } from './useBreakpoint';
import { BRAND } from '../brand';
import { StatusDot } from '../components/StatusDot';
import { Divider, ROW_RULE } from '../components/Divider';
import { Sheet } from '../components/Sheet';
import { ICON } from '../components/icons'

/**
 * Every top-level destination, once. Nothing is hidden on a phone: the
 * same surfaces exist at every width (mobile nav v2 reverses mobile-view
 * R1, which hid memory and extensions below `md`). Which of them the phone
 * tab bar shows is PHONE_TAB_LIST below, not a property of the surface.
 */
export const ITEMS = [
  { to: '/', label: 'Home', icon: House },
  { to: '/agents', label: 'Agents', icon: GitBranch, match: '/agents' },
  { to: '/tasks', label: 'Tasks', icon: SquareKanban, match: '/tasks' },
  { to: '/work/projects', label: 'Work', icon: Briefcase, match: '/work' },
  { to: '/memory', label: 'Memory', icon: Database, match: '/memory' },
  { to: '/extensions', label: 'Extensions', icon: Package, match: '/extensions' },
  { to: '/shell', label: 'Shell', icon: Terminal, match: '/shell' },
  { to: '/settings', label: 'Settings', icon: SlidersHorizontal, match: '/settings' },
] as const;

export type NavItem = (typeof ITEMS)[number];

/** Whether a path is a section's own page or one of its sub-routes. The
 *  boundary is a `/`, so `/shell` and `/shell/abc` match and `/shellfoo`
 *  does not. */
function inSection(pathname: string, prefix: string): boolean {
  return pathname === prefix || pathname.startsWith(`${prefix}/`);
}

/** the ITEMS entry a path belongs to — a `match` section for the entries
 *  with sub-routes, the exact route otherwise (Home) */
export function itemFor(pathname: string): NavItem | undefined {
  return ITEMS.find(({ to, ...rest }) =>
    'match' in rest && rest.match ? inSection(pathname, rest.match) : pathname === to);
}

/** Set by the longest label (Extensions, 10 characters) at text-body:
 *  the width where it sits on one line with no wrap, clip or ellipsis. */
const RAIL_WIDTH = 76;
/** With Show labels off the rail holds icons only. */
const RAIL_WIDTH_ICONS = 56;

/** Reports the current route to the server (act `navigate_report`) so the
 *  per-turn marker knows what the user is looking at. */
export function useNavigateReport() {
  const { pathname } = useLocation();
  // Route plus whatever the screens are contributing (viewReport.ts): a tab,
  // a selected item, what the scratchpad is showing, whether it is full
  // screen. Re-sent whenever any of it changes, not only on navigation —
  // opening a modal never changed the pathname, so the old version reported
  // the same `/` before and after.
  const facets = useViewReport((s) => s.facets);
  const view = composeReport(pathname, facets);
  useEffect(() => {
    connection?.act('navigate_report', { view });
  }, [view]);
}

/** The surface a path resolves to (remote-state-transport design §5.1):
 *  the same first-segment rule `App.tsx` uses for its own `section` (the
 *  ErrorBoundary `surface` prop on every route) — kept here rather than
 *  imported from there because `App.tsx` computes it inline and nothing
 *  else needed it as a function before this. */
export function surfaceFor(pathname: string): string {
  return pathname.split('/')[1] || 'home';
}

/** The level-2 key of the surface's main slice (design §5.2): an agent
 *  label, a project slug, a shell id — or, on Home, the task its detail
 *  popup has open (`/?task=<label>`), whose full record the Mac then sends
 *  ahead of the rest of `agents`. Undefined for a surface with no entity
 *  of its own (tasks, memory, extensions, settings, gate) or a route that
 *  named none. */
export function entityFor(pathname: string, surface: string, search = ''): string | undefined {
  if (surface === 'home') return new URLSearchParams(search).get('task') || undefined;
  const parts = pathname.split('/').filter(Boolean);
  if (surface === 'agents' && parts[1]) return parts[1];
  if (surface === 'work' && parts[2]) return parts[2];
  if (surface === 'shell' && parts[1]) return parts[1];
  return undefined;
}

/** Declares what this client is showing (design §5.1, build L4) — surface,
 *  entity, and whether the tab is actually visible — so the Mac can weigh
 *  it against what's queued (`PeerSender._select_bulk_item`) rather than
 *  sending every screen's data at the same priority. Sent on every route
 *  change, on visibility change, and (inside `Connection` itself) once
 *  right after every `have`. A no-op against a server that predates
 *  `view` — it answers nothing back and nothing here waits on one. */
export function useDeclareView() {
  const { pathname, search } = useLocation();
  const surface = surfaceFor(pathname);
  const entity = entityFor(pathname, surface, search);
  useEffect(() => {
    const send = () => connection?.setView?.(surface, entity, document.visibilityState === 'visible');
    send();
    document.addEventListener('visibilitychange', send);
    return () => document.removeEventListener('visibilitychange', send);
  }, [surface, entity]);
}

/** Declares what this screen wants pushed (on-demand remote design §2.2):
 *  its row of `SURFACE_WANTS`, plus the agent terminals that are mounted
 *  (focus and prefetch, `useAgentTerm`), each kept 10 s after it leaves.
 *  A hidden page drops its tails. Sent only to a server that advertised
 *  `scoped`; against any other this changes nothing. */
export function useDeclareWants() {
  const { pathname, search } = useLocation();
  const surface = surfaceFor(pathname);
  // The tasks board pages itself (`tasks.page`) wherever the server serves
  // it, so it asks for no `agents`; the Backlog tab still reads the slice.
  const boardPaged = useWiredStore((s) => s.queries?.has('tasks.page') ?? false);
  const backlogTab = surface === 'tasks' && new URLSearchParams(search).get('tab') === 'backlog';
  const tails = useTermStore((s) => s.interest);
  // global search reads `projects` in the page (the server searches stage
  // files, not project metadata), so the open dialog wants it
  const searching = useSearchUi((s) => s.open);
  const [visible, setVisible] = useState(() => document.visibilityState === 'visible');
  const [tick, setTick] = useState(0);
  const linger = useRef<WantLinger>();
  if (!linger.current) linger.current = new WantLinger();

  useEffect(() => {
    const on = () => setVisible(document.visibilityState === 'visible');
    document.addEventListener('visibilitychange', on);
    return () => document.removeEventListener('visibilitychange', on);
  }, []);

  useEffect(() => {
    const { keep, nextExpiry } = linger.current!.apply(wantedKeys({ surface, tails, visible, extra: [...(searching ? ['projects'] : []), ...(backlogTab ? ['agents'] : [])],
      without: surface === 'tasks' && boardPaged && !backlogTab ? ['agents'] : [],
    }));
    connection?.setWant?.(toWant(keep, visible));
    if (nextExpiry === null) return;
    const t = setTimeout(() => setTick((n) => n + 1), Math.max(0, nextExpiry - Date.now()) + 5);
    return () => clearTimeout(t);
  }, [surface, tails, visible, searching, boardPaged, backlogTab, tick]);
}

function FooterTime() {
  const session = useSession((s) => s.data);
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(t);
  }, []);
  if (!session.started_at) return null;
  const total = Math.max(session.duration_s, Math.floor(now - session.started_at));
  const pad = (n: number) => String(n).padStart(2, '0');
  return (
    <span>{Math.floor(total / 3600)}:{pad(Math.floor((total % 3600) / 60))}:{pad(total % 60)}</span>
  );
}

/** Rail badges (Tasks frame): a faint count of currently-running agents on
 *  Agents and of running shells on Shell (never archived/finished/failed history), and the needs-you
 *  count on Tasks as an accent chip — the one place accent appears in the
 *  nav, because it IS a needs-you signal. Both sit on the icon's
 *  top-right corner and always render — a stacked item has nowhere to
 *  push a trailing badge, so there's no `collapsed` to gate them on. */
function RailItems({ pathname }: { pathname: string }) {
  // from `agents_live` (the whole registry stays off a scoped phone);
  // the full `agents` slice on a backend that does not serve it
  const agentCount = useRunningCount();
  // only running shells: stopped and lost ones stay listed on the Shell screen but are not "running"
  const shellCount = useShells((s) => (s.data.shells ?? []).filter(isRunning).length);
  // the bell's number, everywhere (attention-panel spec §1) — and the
  // badge itself opens the panel, same as every other attention entry
  const { count: needsYou } = useStageItems();
  const openPanel = useStage((s) => s.openPanel);

  // rail "Extensions": last-used tab, unless nothing exists yet anywhere
  // in the six areas — then the overview, so a new user sees the six
  // areas before picking one (decision 1)
  const extensionsData = useExtensions((s) => s.data);
  const extensionsTab = useView((s) => s.extensionsTab);
  const extensionsTo = extensionsRailTo(extensionsData, extensionsTab);

  const activeTo = itemFor(pathname)?.to;
  const bar = useFloatingMarker(activeTo, []);

  return (
    <div className="relative flex flex-1 flex-col gap-3xs">
      {bar.node}
      {ITEMS.map(({ to, label, icon: Icon }, i) => {
        const active = to === activeTo;
        const href = label === 'Extensions' ? extensionsTo : to;
        const runningCount = label === 'Agents' ? agentCount : label === 'Shell' ? shellCount : 0;
        const badge = (
          <>
            {runningCount > 0 && (
              <NavBadge kind="count" knockout={active ? 'var(--bg)' : 'var(--bg-raised)'}>
                {runningCount}
              </NavBadge>
            )}
            {label === 'Tasks' && needsYou > 0 && (
              <NavBadge
                kind="attention"
                role="button"
                aria-label={`open attention — ${needsYou} outstanding`}
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  openPanel(true);
                }}
              >
                {needsYou}
              </NavBadge>
            )}
          </>
        );
        return (
          <Fragment key={to}>
            {/* between items only: a centred 60% divider */}
            {i > 0 && (
              <Divider placement="rail" />
            )}
          <RailTip label={label}>
          <NavLink
            to={href}
            ref={bar.register(to)}
            data-rail-item
            // one geometry, icon stacked over label, both centred at the
            // rail's fixed width — the row grows to fit two lines instead
            // of clipping a label, so nothing here varies by route or width
            // the rail is raised chrome now (mobile chrome), so
            // the active item drops to --bg: the one item on the same plane
            // as the content it opens, the tab metaphor by shade alone
            className={RAIL_ITEM_CLASS}
            style={railItemStyle(active)}
          >
            <RailItemBody icon={Icon} label={label} badge={badge} />
          </NavLink>
          </RailTip>
          </Fragment>
        );
      })}
    </div>
  );
}

export function NavRail() {
  const conn = useLive((s) => s.conn);
  const server = useWiredStore((s) => s.server);
  const { pathname } = useLocation();
  const labels = useNavLabels();

  return (
    <Sheet
      as="nav"
      level="sheet"
      className="hidden shrink-0 flex-col overflow-hidden md:flex"
      style={{ width: labels ? RAIL_WIDTH : RAIL_WIDTH_ICONS }}
    >
      <RailItems pathname={pathname} />

      {/* the bug door (block 10o addendum): a regular rail item, not a
          special widget, so it sits above its own divider rather than
          crowded against the profile. The machine name and session time
          that used to run alongside the dot don't fit this width; the dot
          stays, now a badge on the avatar (avatar brief) rather
          than alone, and carries them in a tooltip instead of losing them.
          The avatar is a real link to the profile (profile brief P4):
          keyboard-reachable, announced, and the status dot rides on it
          rather than becoming a control of its own — alone below its own
          divider, at the very bottom, so it never reads as grouped with
          the bug door above it. */}
      <div className={`flex flex-col gap-3xs ${ROW_RULE.above}`}>
        <FeedbackBugRailButton />
        <Divider placement="rail" />
        <Tooltip
          side="right"
          content={
            <span className="flex items-center gap-xs whitespace-nowrap">
              {!labels && <><span>Profile</span><span>·</span></>}
              <span className="min-w-0 truncate text-fg-muted">
                {server?.machine?.replace(/\.(local|lan)$/, '') || BRAND.name}
              </span>
              <span>·</span>
              <span className="shrink-0"><FooterTime /></span>
            </span>
          }
        >
          <NavLink
            to="/settings/profile"
            aria-label="Open your profile"
            className={RAIL_ITEM_CLASS}
            style={railItemStyle(false)}
          >
            <span className="relative flex h-6 w-6 shrink-0 items-center justify-center">
              <Avatar size={24} />
              <StatusDot
                color={conn === 'live' ? 'ok' : 'error'}
                className="absolute -bottom-px -right-px"
                style={{ boxShadow: '0 0 0 2px var(--bg-sheet)' }}
              />
            </span>
            <span className={labels ? 'text-body leading-tight' : 'sr-only'}>Profile</span>
          </NavLink>
        </Tooltip>
      </div>
    </Sheet>
  );
}

/**
 * The child column (10o): group name + one-line description per row,
 * active row = accent tint + the floating accent bar. Lives
 * INSIDE the section's page so it rides the section crossfade as chrome.
 * Keyboard: ArrowUp/Down traverse, Enter commits (instant, §4.4), Esc
 * returns focus to the rail's active item. On the phone the column is
 * a horizontal row of links (Settings uses its own index list instead).
 */
export function ChildNav() {
  const { pathname } = useLocation();
  const section = childSectionFor(pathname);
  const active = childKeyFor(pathname);
  const [instant, setInstant] = useState(false);
  const bar = useFloatingMarker(section && active ? active : undefined, [section?.section], instant);
  const list = useRef<HTMLDivElement>(null);

  // a keyboard-committed change lands the bar; the next pointer click floats
  useEffect(() => { setInstant(recentKeyboardNav()); }, [pathname]);

  if (!section) return null;
  if (section.section === 'settings' && !active) return null;   // the phone index

  const onKey = (e: React.KeyboardEvent) => {
    const rows = Array.from(list.current?.querySelectorAll<HTMLAnchorElement>('[data-child-row]') ?? []);
    const i = rows.findIndex((r) => r === document.activeElement);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const next = e.key === 'ArrowDown' ? Math.min(rows.length - 1, i + 1) : Math.max(0, i - 1);
      rows[next]?.focus();
    } else if (e.key === 'Enter') {
      markKeyboardNav();                     // the click that follows is instant
    } else if (e.key === 'Escape') {
      e.preventDefault();
      document.querySelector<HTMLElement>('[data-rail-item][aria-current="page"]')?.focus();
    }
  };

  return (
    <ChildColumn
      ref={list}
      section={section.section}
      label={`${section.label} sections`}
      activeKey={section && active ? active : undefined}
      onKeyDown={onKey}
      markerDeps={[section?.section]}
      instant={instant}
      // Settings' column is desktop's index only; Extensions' is a row the
      // phone no longer draws — the Settings list is its index (mobile nav v2
      // E2), and a second horizontal row under the top bar is a second level.
      className={section.section === 'settings' ? 'hidden' : section.section === 'extensions' ? 'hidden md:flex' : 'flex'}
    >
      {allChildren(section).map((c) => {
        const Icon = c.icon;
        return (
          <SubNavRow
            key={c.key}
            to={`${section.base}/${c.key}`}
            ref={bar.register(c.key)}
            data-child-row
            selected={c.key === active}
            // the rail's icon grammar, one per child: 16px, 1.5 stroke,
            // sitting on the name's line; the description hangs beneath
            icon={<Icon size={ICON.control} strokeWidth={1.5} />}
            label={c.label}
            description={c.desc}
            descriptionDesktopOnly
          />
        );
      })}
    </ChildColumn>
  );
}

/** The collapsed list's rail: one icon per section, each reachable and
 *  named by its tooltip, the current one marked with the selection look. */
export function ChildRail() {
  const { pathname } = useLocation();
  const section = childSectionFor(pathname);
  const active = childKeyFor(pathname);
  if (!section) return null;
  return (
    <>
      {allChildren(section).map((c) => {
        const Icon = c.icon;
        return (
          <Tooltip key={c.key} content={c.label} side="right">
            <NavLink
              to={`${section.base}/${c.key}`}
              aria-label={c.label}
              aria-current={c.key === active ? 'page' : undefined}
              className={`vori-tap-min flex min-h-[var(--control-h)] min-w-[var(--control-h)] items-center justify-center rounded-sm text-fg-muted hover:bg-hover-soft hover:text-fg focus-visible:bg-hover-soft focus-visible:text-fg ${c.key === active ? 'bg-hover-soft text-accent-text' : ''}`}
            >
              <Icon size={ICON.control} strokeWidth={1.5} />
            </NavLink>
          </Tooltip>
        );
      })}
    </>
  );
}

/** The phone's four tabs (mobile nav v2 §1): fixed, not derived from ITEMS,
 *  because a tab is a hub and not a surface — Live and Library each hold
 *  several of the rail's destinations. Which one is lit comes from the chrome
 *  table, so the bar and the top bar's back arrow cannot disagree. */
const PHONE_TAB_LIST = [
  { tab: 'home', to: '/', label: 'Home', icon: House },
  { tab: 'live', to: '/live', label: 'Live', icon: Activity },
  { tab: 'library', to: '/library', label: 'Library', icon: Library },
  { tab: 'more', to: '/more', label: 'More', icon: Menu },
] as const;

/** The Live tab's number. Until the slices it is derived from have all
 *  arrived (and while one is catching up) it shows a pulsing placeholder:
 *  a zero or a stale count would tell the person nothing needs them. */
function LiveBadge() {
  const count = countActionable(useStageItems().items);
  const ready = useStageReady();
  if (!ready) {
    return (
      <StatusDot role="status" label="Loading needs-you count" size="md" color="fg-faint"
                 className="absolute -right-2 -top-1.5 animate-pulse" />
    );
  }
  if (count <= 0) return null;
  return (
    <NavBadge kind="attention" aria-label={`${count} need you`}>{count}</NavBadge>
  );
}

/** the More tab's update pip: a 7px accent dot on the icon when an update is
 *  waiting (the UpdateChip rule, one hook) */
function MoreUpdatePip() {
  const update = useUpdateAvailable();
  if (!update) return null;
  return (
    <StatusDot data-update-pip label="update available" color="accent"
               className="absolute -right-px -top-px"
               style={{ boxShadow: '0 0 0 2px var(--bg-bar)' }} />
  );
}

/** The phone's bottom chrome (mobile nav v2 C3): the voice strip docked over
 *  the tab bar, one fixed block. It publishes its TOTAL height — safe-area
 *  inset included — as --phone-tabbar-h on the root, so everything that
 *  clears the bottom (the page's own padding, Home's pinned status bar, the
 *  tour strip) reads the number it actually renders at instead of a second
 *  hardcoded guess. Chosen by width, never drawn and hidden: below md this is
 *  the bottom chrome, at md and up it is not rendered at all. */
export function PhoneBottomChrome() {
  const isDesktop = useIsDesktop();
  return isDesktop ? null : <PhoneChromeBlock />;
}

function PhoneChromeBlock() {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const node = el.current;
    if (!node) return;
    const root = document.documentElement;
    const publish = () => root.style.setProperty('--phone-tabbar-h', `${node.getBoundingClientRect().height}px`);
    publish();
    const ro = new ResizeObserver(publish);
    ro.observe(node);
    return () => { ro.disconnect(); root.style.removeProperty('--phone-tabbar-h'); };
  }, []);
  return (
    <div ref={el} className="fixed inset-x-0 bottom-0 z-30 flex flex-col border-t border-edge bg-bar"
         style={{ paddingBottom: 'env(safe-area-inset-bottom)' }}>
      <VoiceStrip />
      <PhoneTabBar />
    </div>
  );
}

export function PhoneTabBar() {
  const { pathname } = useLocation();
  const lit = phoneChromeFor(pathname).tab;
  return (
    <nav className={`flex ${ROW_RULE.above}`}>
      {PHONE_TAB_LIST.map(({ tab, to, label, icon: Icon }, i) => {
        const active = tab === lit;
        return (
          <Fragment key={to}>
          {i > 0 && <Divider placement="bar" />}
          <Link
            to={to}
            // a tab switch replaces the history entry: back from a tab root
            // goes Home, it never walks the tabs in the order they were tapped
            replace
            aria-label={label}
            aria-current={active ? 'page' : undefined}
            className="-mt-px flex min-w-0 flex-1 flex-col items-center gap-xs pb-xs pt-sm"
            style={{
              color: active ? 'var(--fg)' : 'var(--fg-faint)',
              borderTop: active ? '2px solid var(--accent)' : '2px solid transparent',
            }}
          >
            <span className="relative flex h-6 w-6 shrink-0 items-center justify-center">
              <Icon size={ICON.nav} strokeWidth={1.5} />
              {tab === 'live' && <LiveBadge />}
              {tab === 'more' && <MoreUpdatePip />}
            </span>
            <span className="max-w-full truncate px-2xs font-mono text-label font-semibold uppercase">{label.toUpperCase()}</span>
          </Link>
          </Fragment>
        );
      })}
    </nav>
  );
}
