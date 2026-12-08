/**
 * Breadcrumb (brief part 2): an app-wide primitive that
 * derives its trail FROM THE ROUTE — the crumb config lives here, next
 * to the route table, and no screen passes ad-hoc props. It renders as
 * the first element of each screen's own content area (never the global
 * top bar), at the same position every screen uses, so it does not jump
 * as you navigate. Ancestors are links in --fg-muted, the accent on hover; the `/`
 * separator is --line; the leaf is fg 600, never a link. Past
 * three levels the middle collapses into a `…` dropdown; the leaf keeps
 * 18ch then ellipsizes. Phone renders `‹ Parent / leaf` — the parent
 * navigates at depth 2 and opens the full trail past that. A
 * param-derived label renders the raw param while anything loads —
 * never a spinner in the bar.
 */

import { useEffect, useRef, useState } from 'react';
import { Link, matchPath, useLocation } from 'react-router-dom';
import { useIsDesktop } from './useBreakpoint';
import { Sheet } from '../components/Sheet';
import { AREAS, type Crumb, type CrumbRoute } from '../extensions/areas';

export type { Crumb };

/**
 * Colocated with the route table in App.tsx — one entry per route.
 * The routes under Extensions that belong to a registered area (skills,
 * surfaces, agents, integrations, ...) are spliced in from that area's own
 * file via AREAS below, rather than hand-listed here.
 *
 * Built lazily (`crumbRoutes()`, called from `crumbsFor` at render time)
 * rather than as a top-level `const`: `areas/index.ts` is only reachable
 * from this module through a genuine cycle (an area's own detail screen
 * imports `Breadcrumb` from here, and an area file is one of AREAS's own
 * dependencies) — a plain `const CRUMB_ROUTES = [...AREAS.flatMap(...)]`
 * reads `AREAS` while `areas/index.ts` is still mid-evaluation on some
 * import orderings, throwing "Cannot access 'AREAS' before initialization"
 * (reproduced in both `vite dev` and the production Rollup bundle). Reading
 * `AREAS` lazily, the first time a route actually needs a crumb, happens
 * well after the whole module graph has finished loading, so the binding
 * is always initialized by then.
 */
function buildCrumbRoutes(): CrumbRoute[] {
  return [
    { path: '/', trail: () => [] },
    { path: '/live', trail: () => [{ label: 'Live' }] },
    { path: '/library', trail: () => [{ label: 'Library' }] },
    { path: '/more', trail: () => [{ label: 'More' }] },
    { path: '/attention', trail: () => [{ label: 'Attention' }] },
    { path: '/agents', trail: () => [{ label: 'Agents' }] },
    {
      path: '/agents/:label',
      trail: (p) => [{ label: 'Agents', to: '/agents' },
                     { label: p.label ?? '' }],
    },
    { path: '/tasks', trail: () => [{ label: 'Tasks' }] },
    { path: '/work', trail: () => [{ label: 'Work' }] },
    {
      path: '/work/:child',
      trail: (p) => [{ label: 'Work', to: '/work/projects' },
                     { label: p.child ?? '' }],
    },
    {
      // 10q: the shelf carries the selection; the crumb stays at the side
      path: '/work/:child/:slug',
      trail: (p) => [{ label: 'Work', to: '/work/projects' },
                     { label: p.child ?? '' }],
    },
    { path: '/memory', trail: () => [{ label: 'Memory' }] },
    { path: '/extensions', trail: () => [{ label: 'Extensions' }] },
    {
      path: '/extensions/settings',
      trail: () => [{ label: 'Extensions', to: '/extensions' }, { label: 'settings' }],
    },
    {
      path: '/extensions/vocabulary',
      trail: () => [{ label: 'Extensions', to: '/extensions' }, { label: 'vocabulary' }],
    },
    {
      // task 41 `runhistory`: Triggers' one page-shaped route (its detail
      // is a modal, not a tab area yet, so this is hand-listed here the
      // same way settings/vocabulary are above rather than through AREAS)
      path: '/extensions/triggers/:slug/runs',
      trail: () => [{ label: 'Extensions', to: '/extensions' },
                    { label: 'triggers', to: '/extensions/triggers' },
                    { label: 'runs' }],
    },
    ...AREAS.flatMap((area) => area.crumbs),
    {
      path: '/extensions/:tab',
      trail: (p) => [{ label: 'Extensions', to: '/extensions' },
                     { label: p.tab ?? '' }],
    },
    { path: '/shell', trail: () => [{ label: 'Shell' }] },
    {
      // `+`-joined shell ids (design §1.5); the panes carry the names
      path: '/shell/:ids',
      trail: (p) => {
        const n = (p.ids ?? '').split('+').filter(Boolean).length;
        return [{ label: 'Shell', to: '/shell' }, { label: n > 1 ? `${n} panes` : 'pane' }];
      },
    },
    { path: '/settings', trail: () => [{ label: 'Settings' }] },
    {
      path: '/settings/:group',
      trail: (p) => [{ label: 'Settings', to: '/settings' },
                     { label: p.group ?? '' }],
    },
    { path: '/help', trail: () => [{ label: 'Help' }] },
    {
      // the slug, not the article title: the titles live in the help
      // chunk, which the crumb must not pull into the main bundle
      path: '/help/:slug',
      trail: (p) => [{ label: 'Help', to: '/help' }, { label: p.slug ?? '' }],
    },
    { path: '/gate', trail: () => [] },
  ];
}

let _crumbRoutes: CrumbRoute[] | null = null;
function crumbRoutes(): CrumbRoute[] {
  if (!_crumbRoutes) _crumbRoutes = buildCrumbRoutes();
  return _crumbRoutes;
}

export function crumbsFor(pathname: string): Crumb[] {
  for (const r of crumbRoutes()) {
    const m = matchPath(r.path, pathname);
    if (m) return r.trail(m.params as Record<string, string | undefined>);
  }
  // unknown route: leaf only, from the last path segment
  const leaf = pathname.split('/').filter(Boolean).pop();
  return leaf ? [{ label: leaf }] : [];
}

function TrailDropdown({ crumbs, onClose }: { crumbs: Crumb[]; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as HTMLElement)) onClose();
    };
    window.addEventListener('pointerdown', onDown);
    return () => window.removeEventListener('pointerdown', onDown);
  }, [onClose]);
  return (
    <Sheet level="overlay" ref={ref}
           className="absolute left-0 top-full z-50 mt-2xs flex min-w-36 flex-col py-2xs">
      {crumbs.map((c, i) => (
        <Link key={i} to={c.to ?? '#'} onClick={onClose}
              className="px-md py-xs text-body text-fg-muted transition hover:text-accent-text">
          {c.label}
        </Link>
      ))}
    </Sheet>
  );
}

const SEP = (
  <span aria-hidden style={{ color: 'var(--line)' }}>/</span>
);

export function Breadcrumb() {
  const { pathname } = useLocation();
  // The phone's top bar titles the page and carries its back arrow
  // (phoneChrome.ts), so the in-page trail is not drawn there at all.
  const isDesktop = useIsDesktop();
  const crumbs = crumbsFor(pathname);
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [pathname]);
  if (!isDesktop || !crumbs.length) return null;

  const leaf = crumbs[crumbs.length - 1];
  const ancestors = crumbs.slice(0, -1);
  // `flex-basis: 18ch` is a real length, so the auto-sized flex spans
  // above (lines 125, 150) size against it correctly. `minWidth: min(18ch,
  // 100%)` looked equivalent but wasn't: that 100% resolves against this
  // span's own containing block, which is ITSELF auto-sized off this span
  // in the same intrinsic-width pass — so the percentage collapses to
  // ~0 there, the ancestor ends up sized to fit only the sibling crumbs,
  // and the leaf then blows back out to 18ch inside that too-small box on
  // the real layout pass, overflowing past the ancestor (and anything
  // beside it, like the info-panel button) by however wide those earlier
  // crumbs are. `shrink` + `min-w-0` still let it shrink below 18ch, down
  // to 0, ellipsis taking over, when the row is genuinely tight.
  const leafEl = (
    <span className="min-w-0 shrink truncate text-body font-semibold text-fg"
          style={{ flexBasis: '18ch' }}>
      {leaf.label}
    </span>
  );

  // desktop: full trail; over 3 levels the middle collapses into …
  const collapse = crumbs.length > 3;
  const shown = collapse ? [ancestors[0]] : ancestors;
  const hidden = collapse ? ancestors.slice(1) : [];
  const desktop = (
    <span className="relative hidden min-w-0 items-center gap-xs md:flex">
      {shown.map((c, i) => (
        <span key={i} className="flex shrink-0 items-center gap-xs">
          <Link to={c.to ?? '#'} className="text-body text-fg-muted transition hover:text-accent-text">
            {c.label}
          </Link>
          {SEP}
        </span>
      ))}
      {hidden.length > 0 && (
        <span className="flex shrink-0 items-center gap-xs">
          <button aria-label="show the full trail"
                  onClick={() => setOpen((o) => !o)}
                  className="text-body text-fg-faint transition hover:text-fg-muted">
            …
          </button>
          {SEP}
        </span>
      )}
      {leafEl}
      {open && <TrailDropdown crumbs={hidden} onClose={() => setOpen(false)} />}
    </span>
  );

  return (
    <div className="flex min-w-0 items-center">
      {desktop}
    </div>
  );
}
