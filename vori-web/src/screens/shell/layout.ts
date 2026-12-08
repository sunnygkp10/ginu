/** Which shells the panes show, and how many columns they wrap into (design
 *  D1, D2, D9). Every running shell is shown unless a person closed its pane;
 *  the picker is the COLUMN count, as on the Agents wall. Panes show existing shells only: nothing here ever asks the host to
 *  create one, and a route id that resolves to nothing is dropped, never
 *  matched to another shell by name (ADR 0035). */
import { useCallback, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { create } from 'zustand';
import type { ShellRow } from 'vori-types';
import { useIsDesktop } from '../../app/useBreakpoint';
import { useServerQuery } from '../../connection/query';
import { useShells } from '../../store/slices';
import { useView } from '../../store/view';
import { useWired } from '../../store/wired';
import { shellCommand, useShellAction } from './ShellForms';
import { isLost, isRunning, shellPath } from './shellState';

/** the most columns the picker offers, and the most panes a phone carries */
export const MAX_PANES = 4;

export function idsFromPath(pathname: string): string[] {
  return [...new Set((pathname.split('/')[2] || '').split('+').filter(Boolean))];
}
const touched = (s: ShellRow) => Math.max(s.activity_at || 0, s.last_input_at || 0);

/** `options` are the column counts: 1..min(shown, 4), one on a phone; `panes`
 *  is the stored choice clamped for use and never written back. `shown` is how
 *  many panes are on screen (default: every running shell). */
export function paneLayout(shells: ShellRow[], preferred: number, desktop: boolean, shown?: number) {
  const running = shells.filter(isRunning);
  const max = desktop ? Math.min(MAX_PANES, Math.max(1, shown ?? running.length)) : 1;
  return { running, options: Array.from({ length: max }, (_, i) => i + 1), panes: Math.min(Math.max(1, preferred || 1), max) };
}

/** The route's own shells first (kept when stopped, so a shell that stops in
 *  a pane stays there to be read and restarted), then other running shells,
 *  most recently touched first, until `fillTo` is reached (all of them on a
 *  desktop). A lost shell, an id that does not resolve, or a duplicate is
 *  dropped; `skip` are running shells whose pane was closed, which are not
 *  filled back in. `fillTo` can sit below `limit` for a phone, which shows the
 *  route's shells but only ever fills one. */
export function resolveVisible(routeIds: string[], shells: ShellRow[], limit: number, fillTo = limit, skip: string[] = []): string[] {
  const byId = new Map(shells.map((s) => [s.id, s]));
  const out: string[] = [];
  for (const id of routeIds) {
    const row = byId.get(id);
    if (out.length < limit && row && !isLost(row) && !out.includes(id)) out.push(id);
  }
  const spare = shells.filter((s) => isRunning(s) && !out.includes(s.id) && !skip.includes(s.id)).sort((a, b) => touched(b) - touched(a));
  for (const s of spare) { if (out.length >= fillTo) break; out.push(s.id); }
  return out;
}

/** Which pane has the keyboard (not persisted: a reload focuses the first),
 *  and, on a phone, the shells the person has opened, so the list can be the
 *  landing view without losing the panes to swipe between. */
export const useShellFocus = create<{ id: string; set: (id: string) => void; phone: string[]; setPhone: (ids: string[]) => void; hidden: string[]; setHidden: (ids: string[]) => void }>((set) => ({
  id: '', set: (id) => set({ id }), phone: [], setPhone: (phone) => set({ phone }), hidden: [], setHidden: (hidden) => set({ hidden }),
}));

export const routeFor = (ids: string[]) => (ids.length ? `/shell/${ids.join('+')}` : '/shell');

export function useShellLayout() {
  const { pathname } = useLocation(); const navigate = useNavigate();
  const shells = useShells((s) => s.data.shells) ?? [];
  const preferred = useView((s) => s.shellPaneCount); const setView = useView((s) => s.set);
  const desktop = useIsDesktop();
  const hidden = useShellFocus((s) => s.hidden); const setHidden = useShellFocus((s) => s.setHidden);
  const routeIds = idsFromPath(pathname);
  // desktop: every running shell is shown (the picker only sets columns); a
  // phone never fills: with no route the list is the landing view
  const visible = resolveVisible(routeIds, shells, desktop ? Infinity : MAX_PANES, desktop ? Infinity : 0, hidden);
  const { running, options, panes } = paneLayout(shells, preferred, desktop, visible.length);
  const focusId = useShellFocus((s) => s.id); const setFocus = useShellFocus((s) => s.set); const phone = useShellFocus((s) => s.phone);
  const focused = visible.includes(focusId) ? focusId : visible[0] ?? '';
  const go = useCallback((ids: string[], replace = false) => navigate(routeFor(ids), { replace }), [navigate]);
  /** the panes now shown: a shell taken out of them stays running but is not
   *  filled back in; one put in is shown again */
  const setShown = (ids: string[]) => {
    setHidden([...new Set([...hidden, ...visible.filter((v) => !ids.includes(v))])].filter((h) => !ids.includes(h)));
    go(ids, true);
  };
  /** D9: a shell already on screen takes focus; one whose pane was closed
   *  comes back as a new pane. */
  const open = (id: string) => {
    if (!desktop) {
      // the tapped shell opens first; the ones opened before it stay one swipe away
      const rest = phone.filter((x) => x !== id && shells.some((s) => s.id === x && !isLost(s)));
      go([id, ...rest].slice(0, MAX_PANES)); setFocus(id); return;
    }
    if (visible.includes(id)) { setFocus(id); return; }
    setHidden(hidden.filter((h) => h !== id)); go([...visible, id]); setFocus(id);
  };
  const canOpenInNewPane = (row: ShellRow) => desktop && isRunning(row) && !visible.includes(row.id);
  const openInNewPane = (id: string) => { if (!visible.includes(id)) open(id); };
  return { shells, running, options, panes, routeIds, visible, focused, setFocus, setPanes: (n: number) => setView({ shellPaneCount: n as 1 | 2 | 3 | 4 }), go, setShown, open, canOpenInNewPane, openInNewPane, desktop };
}
export type ShellLayout = ReturnType<typeof useShellLayout>;

/** The host queues its slice update after the create ack, so the new id is
 *  not in the list yet when the ack lands. Route to it only once it is. */
const LISTED_TIMEOUT_MS = 4000;
export function waitForShell(id: string): Promise<void> {
  const listed = () => useShells.getState().data.shells?.some((s) => s.id === id);
  if (listed()) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { unsubscribe(); reject(new Error('The shell was created but has not appeared in the list yet. Check the list before trying again.')); }, LISTED_TIMEOUT_MS);
    const unsubscribe = useShells.subscribe(() => { if (listed()) { clearTimeout(timer); unsubscribe(); resolve(); } });
  });
}

/** The one way a shell appears (D9): a single `shell.create`, shown in the
 *  focused pane, or alone if nothing was on screen. It never fills a pane. */
export function useCreateShell() {
  const layout = useShellLayout();
  const latest = useRef(layout); latest.current = layout;
  const wired = useWired({ acts: ['shell.create'] }).wired;
  const located = useServerQuery<{ active_path: string }>('work.locate', { paths: [...new Set(layout.shells.map(shellPath))].sort() });
  const action = useShellAction();
  const run = (group?: string) => void action.run(async () => {
    if (!wired) return;
    const data = await shellCommand('shell.create', { cwd: located.data?.active_path || '~', group: group || '' }) as { id?: string };
    if (!data?.id) throw new Error('The host did not return a shell ID. Check the list before trying again.');
    await waitForShell(data.id);
    latest.current.open(data.id);
  });
  return { create: run, wired, pending: action.pending, error: action.error };
}
