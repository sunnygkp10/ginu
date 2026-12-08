/**
 * The attention stage: ONE derivation of what is outstanding, consumed by
 * the bell, the panel, the nav badge and the phone's Live badge — never
 * re-implemented per surface. Resolving anywhere resolves everywhere
 * because every view reads the same list.
 * Attention is an action due on the user, written as the action. The server
 * decides what is owed and in what order: the attention slice's `items` arrive
 * already ranked, in one shape whether stored (a review, a reminder, a
 * decision) or adapted from a live gate (a permission ask, a blocked question,
 * a missing Work artifact, a failing trigger, a service notice). The browser
 * is handed the verdict and never re-derives it, so there is no tier, no news
 * and no read state here any more: a finished task is not an item, and an item
 * leaves when the action is done.
 *
 * Against a backend older than the redesign the slice has no `items`
 * (frontend-must-tolerate-old-backend). Then only the live gates that are
 * safe to derive here are shown — permission asks, a standing consent,
 * blocked questions and service notices — as the same action-shaped items.
 */

import { create } from 'zustand';
import type { AttentionRow, PermissionAsk, ServiceNotice } from 'vori-types';
import { useAgents, useAgentsNews, useAttention, usePermissions } from '../store/slices';
import { useNewsAgents, useServes } from '../store/projections';
import { askFrom } from './askOrigin';
import { useLiveNotices } from './notices';
import { deriveBlocked, type BlockedItem } from './taskNews';

type Kind = AttentionRow['kind'];

/** Which live gate an item adapts, from its id prefix; '' for a stored item. */
export type Gate = 'permission' | 'consent' | 'blocked' | 'work' | 'trigger' | 'notice' | '';

export interface StageItem {
  id: string;
  /** the action, verb first — the card headline */
  text: string;
  why: string;
  kind: Kind;
  /** when it was raised (wall seconds) */
  at: number;
  /** when it is due (wall seconds), 0 when it has no time */
  due: number;
  /** where Open goes: a task label, a route, an https link or empty */
  ref: string;
  goalId: string;
  goalKind: string;
  sourceKind: string;
  /** folded contributions, for the checklist under the card */
  parts: AttentionRow['parts'];
  /** a live gate: its exit is the gate, so it has no Done, Snooze or Not needed */
  live: boolean;
  gate: Gate;
  irreversible: boolean;
  ask?: PermissionAsk;
  /** blocked: the record's label, what the in-place task popup opens */
  taskLabel?: string;
  /** trigger: the slug the Pause button acts on */
  triggerSlug?: string;
  /** notice: the id notice_dismiss takes */
  noticeId?: string;
  /** notice: an https link the card offers as "details" */
  url?: string;
}

interface Consent {
  label?: string;
  obj?: unknown;
}

const GATE_PREFIXES: Array<[string, Gate]> = [
  ['perm:', 'permission'], ['consent:', 'consent'], ['blocked:', 'blocked'],
  ['work:', 'work'], ['trigger:', 'trigger'], ['notice:', 'notice'],
];

function gateOf(id: string): Gate {
  for (const [p, g] of GATE_PREFIXES) if (id.startsWith(p)) return g;
  return '';
}

const isHttps = (s: string) => /^https:\/\//i.test(s);

/** Server rows to stage items, order kept: the server ranked them. `asks`
 *  only lets a permission card carry its ask (always-allow, VS Code). */
export function deriveStageItems(rows: AttentionRow[] | undefined,
                                 asks: PermissionAsk[] = []): StageItem[] {
  const out: StageItem[] = [];
  const byId = new Map(asks.map((a) => [`perm:${a.agent}:${a.asked_at}`, a]));
  for (const r of rows ?? []) {
    if (!r || typeof r.id !== 'string' || !r.id || !r.action) continue;
    const gate = gateOf(r.id);
    const ref = typeof r.ref === 'string' ? r.ref : '';
    out.push({
      id: r.id,
      text: r.action,
      why: r.why ?? '',
      kind: r.kind,
      at: r.raised_at || 0,
      due: r.due_at || 0,
      ref,
      goalId: r.goal_id ?? '',
      goalKind: r.goal_kind ?? '',
      sourceKind: r.source_kind ?? '',
      parts: Array.isArray(r.parts) ? r.parts : [],
      live: gate !== '',
      gate,
      irreversible: r.facts?.irreversible === true,
      ask: gate === 'permission' ? byId.get(r.id) : undefined,
      taskLabel: gate === 'blocked' ? r.id.slice('blocked:'.length) : undefined,
      triggerSlug: gate === 'trigger' ? r.id.slice('trigger:'.length) : undefined,
      noticeId: gate === 'notice' ? r.id.slice('notice:'.length) : undefined,
      url: gate === 'notice' && isHttps(ref) ? ref : undefined,
    });
  }
  return out;
}

/** The safe subset for a backend with no `items`: what is still true there
 *  without re-deriving the server's verdict. */
export function deriveFallback(asks: PermissionAsk[],
                               consent: Consent | null | undefined,
                               blocked: BlockedItem[] = [],
                               notices: ServiceNotice[] = []): StageItem[] {
  const base = { why: '', due: 0, ref: '', goalId: '', goalKind: '', sourceKind: '',
                 parts: [] as AttentionRow['parts'], live: true, irreversible: false };
  const out: StageItem[] = [];
  for (const n of notices) {
    out.push({ ...base, id: `notice:${n.id}`, text: n.title, why: n.body ?? '',
               kind: 'acknowledge', at: 0, gate: 'notice', noticeId: n.id, sourceKind: 'work',
               url: n.url });
  }
  const owed: StageItem[] = [];
  for (const ask of asks) {
    owed.push({ ...base, id: `perm:${ask.agent}:${ask.asked_at}`,
                text: `Approve ${typeof ask.obj === 'string' ? ask.obj : ask.action_class}`,
                why: askFrom(ask), kind: 'approve', at: ask.asked_at, gate: 'permission',
                sourceKind: 'lane', irreversible: !!ask.irreversible, ask });
  }
  if (consent && (consent.label || consent.obj)) {
    owed.push({ ...base, id: `consent:${consent.label ?? ''}`,
                text: `Answer the consent for ${String(consent.obj ?? 'a spoken ask')}`,
                why: consent.label ? `agent ${consent.label} is waiting` : '',
                kind: 'answer', at: 0, gate: 'consent', sourceKind: 'conversation' });
  }
  for (const b of blocked) {
    owed.push({ ...base, id: `blocked:${b.label}`,
                text: b.question ? `Answer ${b.label}: ${b.question}` : `Answer ${b.label}`,
                why: 'the lane cannot continue until the user answers',
                kind: 'answer', at: b.since, gate: 'blocked', sourceKind: 'lane',
                ref: `/tasks?task=${encodeURIComponent(b.label)}`, taskLabel: b.label });
  }
  owed.sort((a, b) => Number(b.irreversible) - Number(a.irreversible) || a.at - b.at);
  return [...out, ...owed];
}

interface StageState {
  panelOpen: boolean;
  /** false when the open/close was keyboard-initiated (motion rule 4) */
  animate: boolean;
  openPanel: (animate?: boolean) => void;
  closePanel: (animate?: boolean) => void;
  togglePanel: (animate?: boolean) => void;
}

export const useStage = create<StageState>((set, get) => ({
  panelOpen: false,
  animate: true,
  openPanel: (animate = true) => set({ panelOpen: true, animate }),
  closePanel: (animate = true) => set({ panelOpen: false, animate }),
  togglePanel: (animate = true) => {
    const s = get();
    if (s.panelOpen) s.closePanel(animate);
    else s.openPanel(animate);
  },
}));

/** Hook: the stage — the items to show and the one number every badge
 *  shows, which is simply how many there are: the server only sends what is
 *  open and visible (not snoozed, not held back, not expired). */
export function useStageItems(): { items: StageItem[]; count: number } {
  const rows = useAttention((s) => s.data.items);
  const pending = useAttention((s) => s.data.pending_consent);
  const asksRaw = usePermissions((s) => s.data.pending);
  const agents = useNewsAgents();
  const notices = useLiveNotices();
  const asks = (asksRaw ?? []) as PermissionAsk[];
  const items = Array.isArray(rows)
    ? deriveStageItems(rows, asks)
    : deriveFallback(asks, pending as Consent,
                     deriveBlocked(agents ?? {}, new Set(asks.map((a) => a.agent))), notices);
  return { items, count: items.length };
}

/** What the phone's Live badge counts: only items where a live gate has
 *  something stopped until the person acts — a permission ask, a standing
 *  consent, a blocked question. It counts gates, not kinds: a stored `att_`
 *  row of kind approve/answer (a janitor's "merge or drop" decision, say)
 *  waits for you but stops nothing, so it stays in the bell (`count` above),
 *  as do reviews, reminders and acknowledgements. */
export function countActionable(items: StageItem[]): number {
  return items.filter((i) => i.gate === 'permission' || i.gate === 'consent' || i.gate === 'blocked').length;
}

/** Every slice the count is derived from has arrived and none is catching
 *  up. Until then a count would be a guess (zero reads as "nothing needs
 *  you"), so the phone's Live badge shows a placeholder instead. A backend
 *  with no `items` also needs the registry its fallback reads. */
export function useStageReady(): boolean {
  const ok = (s: { version: number; gap: boolean }) => s.version >= 0 && !s.gap;
  const permissions = usePermissions(ok);
  const attention = useAttention(ok);
  const hasItems = useAttention((s) => Array.isArray(s.data.items));
  const newsServed = useServes('agents_news');
  const agents = useAgents(ok);
  const news = useAgentsNews(ok);
  return permissions && attention && (hasItems || (newsServed ? news : agents));
}

/** What opening an item does: an in-app route, an https link, or a task label. */
export type Opening =
  | { to: 'route'; path: string }
  | { to: 'link'; url: string }
  | { to: 'task'; label: string }
  | { to: 'none' };

export function openingOf(it: StageItem): Opening {
  const ref = it.ref;
  if (it.taskLabel) return { to: 'task', label: it.taskLabel };
  if (!ref) {
    if (it.gate === 'permission' || it.gate === 'consent') return { to: 'route', path: '/agents' };
    return { to: 'none' };
  }
  if (ref.startsWith('/')) return { to: 'route', path: ref };
  if (isHttps(ref)) return { to: 'link', url: ref };
  // a proposed workflow: the server's ref is `workflow-proposal:<slug>` (plan §4.6)
  if (ref.startsWith('workflow-proposal:')) {
    return { to: 'route', path: `/extensions/workflows/proposals/${encodeURIComponent(ref.slice('workflow-proposal:'.length))}` };
  }
  return { to: 'task', label: ref };
}
