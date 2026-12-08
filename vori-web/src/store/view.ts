/**
 * View state — local only, persisted per device under a versioned key,
 * never shared across surfaces (frontend-arch §5.3). Not schema state:
 * nothing here ever came from or goes to the server.
 */

import { create } from 'zustand';
import type { EditorChoice } from '../app/editorLinks';

const KEY = 'vori.view.v1';

import type { Accent, ThemeName } from '../themes/catalog';
import {
  DEFAULT_ACCENT, DEFAULT_THEME_PREF, FOLLOW_PREFIX, RETIRED_FAMILY_ACCENT, RETIRED_THEMES, THEMES,
  isAccent, isThemeName, systemPref, themeId, type SystemPreference,
} from '../themes/catalog';
export type { ThemeName } from '../themes/catalog';

/** A pinned palette (`dark-iris`) or `system:<accent>`, which follows the
 *  device's light/dark in that accent and keeps tracking it live. Bare
 *  `system` is retired: it migrates to `system:iris`. */
export type ThemePreference = ThemeName | SystemPreference;

/** The accent a following preference names, or null for a pinned palette. */
export function followAccent(pref: ThemePreference): Accent | null {
  return pref.startsWith(FOLLOW_PREFIX) ? (pref.slice(FOLLOW_PREFIX.length) as Accent) : null;
}

function systemPrefersDark(): boolean {
  return typeof window === 'undefined' || typeof window.matchMedia !== 'function'
    // matches index.html's static data-theme="dark-iris" fallback for the same case
    ? true
    : window.matchMedia('(prefers-color-scheme: dark)').matches;
}

export function resolveTheme(pref: ThemePreference, systemDark: boolean): ThemeName {
  if (pref.startsWith(FOLLOW_PREFIX)) {
    const accent = pref.slice(FOLLOW_PREFIX.length);
    return themeId(systemDark ? 'dark' : 'light', isAccent(accent) ? accent : DEFAULT_ACCENT);
  }
  return pref as ThemeName;
}

/** The accent of a resolved palette. */
export function accentOf(theme: ThemeName): Accent {
  return THEMES[theme].accent;
}

/** The door for a persisted theme id (decisions/0035, design-system §5.4).
 *  A live id passes; a retired id (all 57 old palettes, `void`, `ink`, bare
 *  `system`, and `system:`/`follow:` plus an old family) is rewritten to its
 *  replacement, a deliberate mapping and never the :root default by accident;
 *  anything else is refused, logged, and the preference goes back to following
 *  the OS, because there is no narrower thing to do with a palette that does
 *  not exist. Runs on every read, so an old backend that keeps sending
 *  `cherry` still lands on `dark-rose`. */
export function migrateTheme(stored: unknown): ThemePreference {
  if (stored === undefined || stored === 'system') return DEFAULT_THEME_PREF;
  if (isThemeName(stored)) return stored;
  if (typeof stored === 'string') {
    const follow = stored.startsWith(FOLLOW_PREFIX) ? stored.slice(FOLLOW_PREFIX.length)
      : stored.startsWith('follow:') ? stored.slice('follow:'.length) : null;
    if (follow !== null) {
      if (isAccent(follow)) return systemPref(follow);
      if (Object.hasOwn(RETIRED_FAMILY_ACCENT, follow)) return systemPref(RETIRED_FAMILY_ACCENT[follow]);
    } else if (Object.hasOwn(RETIRED_THEMES, stored)) {
      return RETIRED_THEMES[stored];
    }
  }
  console.warn(`Ginu: stored theme "${String(stored)}" is not a palette — following the OS instead`);
  return DEFAULT_THEME_PREF;
}

import { migrateMachines, type SavedMachine } from './machines';
export type { SavedMachine } from './machines';

/** Text size (settings/appearance): a slider from 85% to 130% that snaps every
 *  1%. Sets --type-scale (index.css) and nothing else; every role is derived
 *  from that one variable, so this is one multiplier at the root, never a
 *  per-surface override. Stored as the multiplier (1 = 100%). */
export const ZOOM_MIN = 0.85;
export const ZOOM_MAX = 1.3;
export const ZOOM_STEP = 0.01;
export type Zoom = number;

/** The door for a stored text size: anything numeric lands on the nearest 1%
 *  inside the range (the old 150% step becomes 130%); anything else is 100%. */
export function migrateZoom(stored: unknown): Zoom {
  if (typeof stored !== 'number' || !Number.isFinite(stored)) return 1;
  const clamped = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, stored));
  return Math.round(clamped * 100) / 100;
}

/** Reduced motion: follow the device (default) or always reduce. */
export type MotionPref = 'system' | 'reduce';
export function migrateMotion(stored: unknown): MotionPref {
  return stored === 'reduce' ? 'reduce' : 'system';
}

interface ViewState {
  /** persisted preference — 'system' until an explicit choice is made */
  theme: ThemePreference;
  /** the concrete palette actually applied — `theme` resolved against the
   *  live OS scheme when `theme` is 'system'. Read this (not `theme`) for
   *  anything that needs to react to the palette, since it's the field that
   *  changes when the OS setting flips under a 'system' preference. */
  resolvedTheme: ThemeName;
  zoom: Zoom;
  /** Settings > Appearance > Show labels. true (default): the side nav shows icon and
   *  text; false: icons only, each named by a tooltip. Device-local. The phone's
   *  bottom bar ignores it. */
  navLabels: boolean;
  /** Settings > Appearance > Motion. Device-local; see app/reducedMotion.ts. */
  motion: MotionPref;
  /** the scratchpad's light reading mode — the user's choice, kept across pushes
   *  and reloads until the user flips it */
  padLight: boolean;
  /** columns in the live agent wall. The ceiling is not fixed: the
   *  screen decides how many will fit (AgentsScreen), and this is only
   *  what the user last chose — clamped on the way out, never on the way in, so
   *  a wide-screen choice survives a spell on a laptop. */
  density: number;
  /** where the user dragged the floating voice bar, in viewport pixels. null =
   *  the default bottom-right corner. Remembered because moving it is
   *  always a reaction to something the bar was covering, and that thing
   *  is still there tomorrow. */
  voiceBarPos: { x: number; y: number } | null;
  extensionsTab: 'agents' | 'skills' | 'triggers' | 'surfaces' | 'integrations' | 'workflows';
  /** home brief 10r: ALT A (the orbital instrument) ships; ALT B (the
   *  rack) stays behind this flag */
  livingMark: 'orbital' | 'rack';
  /** which desktop editor an edit line's file links open in (T24); none = no link */
  editor: EditorChoice;
  /** Shell's list arrangement (side-navigation design §4): groups is the
   *  flat default, clock (last touched) is the other view the user switches to */
  shellView: 'groups' | 'clock';
  /** Work nav column: the grouped list (default) or one card per project.
   *  Picking cards also widens the column (NavSplit's `expandTo`) — that
   *  width is NavSplit's own persisted state, this is only which view. */
  workNavView: 'list' | 'cards';
  /** panes in the Shell split — clamped for use against the running shells,
   *  never written back (density's rule), ceiling 4 */
  shellPaneCount: 1 | 2 | 3 | 4;
  machines: SavedMachine[];
  activeMachine: string;   // immutable id in `machines`, '' = same-origin default
  machineIdentityVersion: 1;
  /** D3 (machine-channel.md §5, collapse amendment): the
   *  machine feed below the orbital instrument. Shown by default; a click
   *  collapses it to a bottom strip and gives the instrument the column
   *  back. Persisted here, same as `livingMark`. */
  machineFeedCollapsed: boolean;
  /** the owned-work register above the orbital instrument (register task):
   *  collapsed by default, unlike the feed — it is the one Home surface
   *  that was crowding the orbits before this existed, so it opens quiet
   *  and the user expands it on purpose. Persisted the same as `machineFeedCollapsed`. */
  streamsRegisterCollapsed: boolean;
  set: (patch: Partial<Omit<ViewState, 'set'>>) => void;
}

function load(): Partial<ViewState> {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || '{}');
    const migrated = migrateMachines(raw);
    if (migrated.theme !== undefined) migrated.theme = migrateTheme(migrated.theme);
    // the Gradient switch is gone (no gradients on surfaces): drop a stored value
    delete (migrated as { frameGradient?: unknown }).frameGradient;
    // the Frosted overlays switch is gone (glass falls back to solid by itself)
    delete (migrated as { frostedOverlays?: unknown }).frostedOverlays;
    if (migrated.zoom !== undefined) migrated.zoom = migrateZoom(migrated.zoom);
    if (typeof migrated.navLabels !== 'boolean') delete (migrated as { navLabels?: unknown }).navLabels;
    if (migrated.motion !== undefined) migrated.motion = migrateMotion(migrated.motion);
    // Persist IDs before the connection resolves its selection. Failure to
    // persist still uses this one in-memory migration for the current page.
    try { localStorage.setItem(KEY, JSON.stringify(migrated)); } catch { /* unavailable storage */ }
    return migrated;
  } catch {
    return {};
  }
}

const loaded = load();
const initialTheme: ThemePreference = migrateTheme(loaded.theme);

export const useView = create<ViewState>((set) => ({
  zoom: 1,
  padLight: false,
  motion: 'system',
  navLabels: true,
  density: 2,
  voiceBarPos: null,
  extensionsTab: 'agents',
  livingMark: 'orbital',
  editor: 'none',
  shellView: 'groups',
  workNavView: 'list',
  shellPaneCount: 1,
  machines: [],
  activeMachine: '',
  machineIdentityVersion: 1,
  machineFeedCollapsed: false,
  streamsRegisterCollapsed: true,
  ...loaded,
  // Never trust a persisted resolvedTheme — the OS scheme may have changed
  // since the last save, so it's always freshly resolved here.
  theme: initialTheme,
  resolvedTheme: resolveTheme(initialTheme, systemPrefersDark()),
  set: (patch) =>
    set((prev) => {
      const next = { ...prev, ...patch };
      if (patch.theme !== undefined) next.resolvedTheme = resolveTheme(next.theme, systemPrefersDark());
      const { set: _unused, ...persisted } = next;
      try {
        localStorage.setItem(KEY, JSON.stringify(persisted));
      } catch {
        // storage unavailable — view prefs just don't persist
      }
      document.documentElement.dataset.theme = next.resolvedTheme;
      document.documentElement.style.setProperty('--type-scale', String(next.zoom));
      document.documentElement.dataset.motion = next.motion;
      return next;
    }),
}));

// index.html's inline script already painted a guess before this module ever
// ran (that's the whole point — no flash while the bundle loads); this
// reconciles it against the same resolution the rest of the app now trusts,
// so the two copies of the OS-default logic can never drift apart visibly.
document.documentElement.dataset.theme = useView.getState().resolvedTheme;
document.documentElement.dataset.motion = useView.getState().motion;
document.documentElement.style.setProperty('--type-scale', String(useView.getState().zoom));

// Live tracking while no explicit choice is stored: flips resolvedTheme (and
// the painted palette) the moment the OS setting changes, without waiting for
// any other store write. Inert once an explicit theme is picked.
if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', (event) => {
    if (followAccent(useView.getState().theme) === null) return;
    const resolvedTheme = resolveTheme(useView.getState().theme, event.matches);
    document.documentElement.dataset.theme = resolvedTheme;
    useView.setState({ resolvedTheme });
  });
}
