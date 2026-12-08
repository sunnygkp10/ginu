/**
 * The phone chrome table (mobile nav v2, tasks.md §2.2): for any pathname,
 * what the top bar titles itself, where back goes, which tab is lit and
 * which ⓘ surface it opens. One function, read by the top bar, the tab bar
 * and goBack(), so the three can never disagree about where a page lives.
 *
 * Area detail routes take their title from the area's own `crumbs`. Those
 * are read through `crumbsFor()` at call time, never at import time — the
 * AREAS import cycle (areas → screens → app) is real, and `crumbs.tsx`
 * already defers it the same way.
 */

import { matchPath } from 'react-router-dom';
import { AREAS } from '../extensions/areas';
import { crumbsFor } from './crumbs';

export type PhoneTab = 'home' | 'live' | 'library' | 'more';

export interface PhoneChrome {
  /** '' on Home, where the Ginu brand fills the title slot */
  title: string;
  /** null on Home (nothing above it) and outside the shell */
  parentTo: string | null;
  /** the lit tab; null on /attention and outside the shell */
  tab: PhoneTab | null;
  /** the InfoSurface key ⓘ opens; null outside the shell */
  infoSurface: string | null;
}

export const TAB_ROOTS: readonly string[] = ['/', '/live', '/library', '/more'];

export function isTabRoot(pathname: string): boolean {
  return TAB_ROOTS.includes(normalise(pathname));
}

/** `data` -> `Data`; the group/tab keys the routes carry are single words */
export function titleCase(key: string): string {
  return key.charAt(0).toUpperCase() + key.slice(1);
}

function normalise(pathname: string): string {
  return pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname;
}

/** the settings groups whose ⓘ key is not the route's own word */
const GROUP_INFO: Record<string, string> = { data: 'settings-data' };

function decode(s: string | undefined): string {
  if (!s) return '';
  try { return decodeURIComponent(s); } catch { return s; }
}

function chrome(title: string, parentTo: string | null, tab: PhoneTab | null,
                infoSurface: string | null): PhoneChrome {
  return { title, parentTo, tab, infoSurface };
}

export function phoneChromeFor(rawPath: string): PhoneChrome {
  const path = normalise(rawPath);
  const at = (pattern: string) => matchPath({ path: pattern, end: true }, path)?.params;

  if (path === '/') return chrome('', null, 'home', 'home');
  if (path === '/live') return chrome('Live', '/', 'live', 'live');
  if (path === '/agents') return chrome('Agents', '/live', 'live', 'agents');
  let p = at('/agents/:label');
  if (p) return chrome(decode(p.label), '/agents', 'live', 'agents');
  if (path === '/tasks') return chrome('Tasks', '/live', 'live', 'tasks');
  if (path === '/shell') return chrome('Shell', '/live', 'live', 'shell');
  if (at('/shell/:ids')) return chrome('Shell', '/shell', 'live', 'shell');

  if (path === '/library') return chrome('Library', '/', 'library', 'library');
  p = at('/work/projects/:slug/files/:stage');
  if (p) return chrome('Work', `/work/projects/${p.slug}`, 'library', 'work-stage');
  p = at('/work/:child/:slug');
  if (p) return chrome('Work', `/work/${p.child}`, 'library', p.child === 'products' ? 'work-product' : 'work-project');
  p = at('/work/:child');
  if (p) return chrome('Work', '/library', 'library', p.child === 'products' ? 'work-products' : 'work-projects');
  if (path === '/work') return chrome('Work', '/library', 'library', 'work-projects');
  if (path === '/memory') return chrome('Memory', '/library', 'library', 'memory');

  if (path === '/more') return chrome('More', '/', 'more', 'more-tab');
  if (path === '/settings') return chrome('Settings', '/more', 'more', 'settings');
  p = at('/settings/:group');
  if (p) {
    const group = p.group ?? '';
    return chrome(titleCase(group), '/settings', 'more', GROUP_INFO[group] ?? group);
  }
  if (path === '/help') return chrome('Help', '/more', 'more', 'help');
  if (at('/help/:slug')) return chrome('Help', '/help', 'more', 'help');

  if (path === '/extensions') return chrome('Extensions', '/settings', 'more', 'extensions');
  if (path === '/extensions/settings') {
    return chrome('Extensions settings', '/settings', 'more', 'extensions-settings');
  }
  if (path === '/extensions/vocabulary') {
    return chrome('Vocabulary', '/settings', 'more', 'extensions-vocabulary');
  }
  if (path.startsWith('/extensions/')) {
    const [, , tab = '', ...rest] = path.split('/');
    const area = AREAS.find((a) => a.key === tab);
    // a workflow's runs have their own entry, one level below the area's
    const infoSurface = tab === 'workflows' && rest[1] === 'runs'
      ? 'extensions-workflow-runs' : area?.infoSurface ?? 'extensions';
    if (rest.length === 0) return chrome(titleCase(tab), '/settings', 'more', infoSurface);
    const trail = crumbsFor(path);
    const leaf = trail[trail.length - 1]?.label ?? '';
    return chrome(leaf, `/extensions/${tab}`, 'more', infoSurface);
  }

  // The real parent is "the previous entry if one exists in this app, else
  // /" (history.state.idx > 0) — a runtime fact goBack() decides; the
  // table's static answer is the fallback.
  if (path === '/attention') return chrome('Attention', '/', null, 'attention');
  if (path === '/gate') return chrome('', null, null, null);

  return chrome('', '/', null, 'home');
}
