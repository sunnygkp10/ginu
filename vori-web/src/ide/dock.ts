/**
 * The VS Code dock on the orbit (design §5): one node per connected folder,
 * its open tabs as satellites around it. Pure — no React, no slice reads —
 * so the geometry can be tested and so nothing here can reach a lane's slot.
 *
 * Angles are degrees, 0 = right, clockwise (SVG), the orbit's own convention.
 * The dock sits at the bottom of the dial (90°) at a radius past the outermost
 * lane ring, and a folder's satellites ride a tight circle around the node
 * itself, so they never touch the lane ring system.
 */

import type { IdeTab } from 'vori-types';
import { tauriCore } from '../app/desktop';
import { BRAND } from '../brand';

/** past RING_R.outer (124) with room for the satellites' own circle */
export const DOCK_R = 156;
/** a satellite's distance from its node's centre */
export const SATELLITE_R = 17;
/** the eighth satellite becomes `+n` */
export const MAX_SATELLITES = 8;
/** several folders spread across ±20° of the bottom */
const DOCK_SPREAD_DEG = 20;
const BOTTOM = 90;

export interface Satellite {
  /** the tab, or null for the `+n` overflow dot */
  tab: IdeTab | null;
  angle: number;
  /** only on the overflow dot: how many tabs it stands for */
  more?: number;
}

export interface DockNode {
  folder: string;
  /** the folder's basename */
  name: string;
  scheme: string;
  angle: number;
  /** every open tab, in strip order */
  tabs: IdeTab[];
  satellites: Satellite[];
}

/** Fields an engine may add to a tab that the shared type does not name yet:
 *  the editor's URI scheme, and the count of sub-agents its turn is running.
 *  Read defensively; absent means render nothing for it. */
export type TabExtras = { scheme?: string; subagents?: number };
export const extras = (t: IdeTab): TabExtras => t as IdeTab & TabExtras;

export function folderName(folder: string): string {
  const parts = folder.replace(/[\\/]+$/, '').split(/[\\/]/);
  return parts[parts.length - 1] || folder;
}

/** ordered like the tab strip: the order they were opened, then by id */
function stripOrder(a: IdeTab, b: IdeTab): number {
  return (a.opened_at ?? 0) - (b.opened_at ?? 0) || a.id.localeCompare(b.id);
}

export function satellitesFor(tabs: IdeTab[]): Satellite[] {
  const shown = tabs.length > MAX_SATELLITES ? MAX_SATELLITES - 1 : tabs.length;
  const total = tabs.length > MAX_SATELLITES ? MAX_SATELLITES : tabs.length;
  const step = 360 / Math.max(total, 1);
  // the first one sits straight up, toward the dial, so the cluster reads
  // as hanging off the orbit rather than sprouting from it
  const out: Satellite[] = tabs.slice(0, shown).map((tab, i) => ({ tab, angle: -90 + i * step }));
  if (tabs.length > MAX_SATELLITES) {
    out.push({ tab: null, angle: -90 + shown * step, more: tabs.length - shown });
  }
  return out;
}

/** Connected folders only: a folder with no VS Code window lives on the board
 *  alone. A parked tab keeps its satellite — it is open, only asleep. */
export function dockLayout(tabs: Record<string, IdeTab> | IdeTab[]): DockNode[] {
  const all = Array.isArray(tabs) ? tabs : Object.values(tabs);
  const byFolder = new Map<string, IdeTab[]>();
  for (const t of all) {
    if (!t.folder) continue;
    const list = byFolder.get(t.folder) ?? [];
    list.push(t);
    byFolder.set(t.folder, list);
  }
  const folders = [...byFolder.entries()]
    .filter(([, list]) => list.some((t) => t.connected))
    .sort(([a], [b]) => a.localeCompare(b));
  return folders.map(([folder, list], i) => {
    const sorted = [...list].sort(stripOrder);
    const angle = folders.length === 1 ? BOTTOM
      : BOTTOM - DOCK_SPREAD_DEG + (2 * DOCK_SPREAD_DEG * i) / (folders.length - 1);
    return {
      folder, name: folderName(folder),
      scheme: schemeOf(sorted), angle, tabs: sorted,
      satellites: satellitesFor(sorted),
    };
  });
}

/** what the extension reported from `vscode.env.uriScheme`; `vscode` until an
 *  engine carries it */
export function schemeOf(tabs: IdeTab[]): string {
  const s = tabs.map((t) => extras(t).scheme).find((x): x is string => !!x && /^[a-z][a-z0-9-]*$/.test(x));
  return s ?? 'vscode';
}

/** `<scheme>://file/<folder>` — opening a folder an editor already has open
 *  focuses that window. */
export function folderUri(scheme: string, folder: string): string {
  const path = folder.replace(/\\/g, '/').replace(/^\/+/, '');
  return `${scheme}://file/${encodeURI(path)}`;
}

/** `<scheme>://ginu.ginu/open?tab=<id>` — the extension's own handler
 *  (T20): reveals the panel and brings that tab forward. */
export function tabUri(scheme: string, tabId: string): string {
  return `${scheme}://${BRAND.vscode.publisher}.${BRAND.vscode.name}/open?tab=${encodeURIComponent(tabId)}`;
}

/** Bring the editor forward. Inside the app this is the named Tauri command,
 *  which holds the scheme allowlist; in a browser tab it is the plain link the
 *  browser asks about once. */
export async function openEditor(uri: string): Promise<void> {
  const core = tauriCore();
  if (core) {
    await core.invoke('open_editor_uri', { uri });
    return;
  }
  window.location.href = uri;
}

/** the card's one line per tab: `"parser fix" · editing parse.ts` */
export function tabLine(tab: IdeTab, updatedAt?: number, now = Date.now() / 1000): string {
  const name = `“${tab.title || tab.id}”`;
  let what: string;
  if (tab.status === 'running' || tab.status === 'spawned') {
    const last = tab.touching[tab.touching.length - 1];
    what = last ? `editing ${folderName(last)}` : 'working';
  } else if (tab.status === 'blocked') what = 'needs you';
  else if (tab.status === 'parked') what = 'parked';
  else {
    const s = updatedAt ? Math.max(0, Math.floor(now - updatedAt)) : 0;
    what = !updatedAt ? 'idle'
      : s < 60 ? 'idle' : s < 3600 ? `idle ${Math.floor(s / 60)}m` : `idle ${Math.floor(s / 3600)}h`;
  }
  return `${name} · ${what}`;
}

/** a satellite's state, for drawing */
export type SatelliteState = 'idle' | 'busy' | 'waiting';
export function satelliteState(tab: IdeTab): SatelliteState {
  if (tab.status === 'blocked') return 'waiting';
  if (tab.status === 'running' || tab.status === 'spawned') return 'busy';
  return 'idle';
}
