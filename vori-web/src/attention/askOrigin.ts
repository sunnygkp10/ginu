/**
 * Where a permission ask is waiting. An ask raised by a VS Code chat tab,
 * by a sub-agent inside one, or by a lane a tab spawned carries `origin`
 * (`ide:<tab id>`); until the engine sets `fallback` (the tab closed, or no
 * VS Code window for two minutes) it is waiting in VS Code and the app only
 * shows it. The engine decides; nothing here re-derives it.
 */
import type { PermissionAsk } from 'vori-types';

export function waitingInVSCode(ask: PermissionAsk): boolean {
  return !!ask.origin && ask.fallback !== true;
}

/** `agent <label>`, plus the sub-agent's own label when the ask names one. */
export function askFrom(ask: PermissionAsk): string {
  const sub = typeof ask.subagent === 'string' ? ask.subagent : '';
  return sub ? `agent ${ask.agent} · sub-agent ${sub}` : `agent ${ask.agent}`;
}

/** Where a grant was made, from the slice's `grant_origins`. */
export function grantWhere(origins: Record<string, string> | undefined, key: string): string {
  const o = origins?.[key];
  if (!o) return 'origin not recorded';
  return o.startsWith('ide:') ? `made in VS Code (${o.slice(4)})` : 'made in the app';
}
