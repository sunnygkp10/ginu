/**
 * Pure helpers behind the Backlog list: the title filter, the page that holds
 * an item, the priority bands, and the plain-words fact on a row's meta line.
 * No React, no clock of their own (`now` is passed in, epoch seconds like
 * `queued_at`), so every one of them tests without a screen.
 */

import type { AgentRecord } from 'vori-types';
import { plainTitle } from '../tasks/plainTitle';

/** the title filter: case-insensitive, matches the title (as stored and as
 *  shown) and the label. An empty or blank query matches everything. */
export function matchesQuery(r: AgentRecord, q: string): boolean {
  const needle = q.trim().toLowerCase();
  if (!needle) return true;
  const title = r.title ?? '';
  return [title, plainTitle(title), r.label ?? ''].some((s) => s.toLowerCase().includes(needle));
}

/** the 1-based page that holds `label`, or 0 when it is not in `rows` (or the
 *  page size is unusable) */
export function pageOf(rows: AgentRecord[], label: string, size: number): number {
  if (!(size > 0)) return 0;
  const i = rows.findIndex((r) => r.label === label);
  return i < 0 ? 0 : Math.floor(i / size) + 1;
}

export type PriorityName = 'high' | 'normal' | 'low';
export interface PriorityBand {
  priority: PriorityName;
  count: number;
  rows: AgentRecord[];
  /** "High · 7"; `null` when only one band is present, so no headings show */
  heading: string | null;
}

const BANDS: readonly { priority: PriorityName; name: string }[] = [
  { priority: 'high', name: 'High' },
  { priority: 'normal', name: 'Normal' },
  { priority: 'low', name: 'Low' },
];

/** split rows into High / Normal / Low bands, keeping each band's incoming
 *  order. Empty bands are left out; a lone band carries no heading. */
export function groupByPriority(rows: AgentRecord[]): PriorityBand[] {
  const of = (r: AgentRecord): PriorityName => (r.priority === 'high' || r.priority === 'low' ? r.priority : 'normal');
  const bands = BANDS
    .map((b) => ({ priority: b.priority, rows: rows.filter((r) => of(r) === b.priority), name: b.name }))
    .filter((b) => b.rows.length > 0);
  const headed = bands.length > 1;
  return bands.map((b) => ({
    priority: b.priority,
    count: b.rows.length,
    rows: b.rows,
    heading: headed ? `${b.name} · ${b.rows.length}` : null,
  }));
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "just now", "5 minutes ago", "2 days ago", "3 weeks ago"; past a year, the date */
export function agoWords(ts: number, now: number): string {
  const s = Math.max(0, Math.floor(now - ts));
  const unit = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'} ago`;
  if (s < 60) return 'just now';
  if (s < 3600) return unit(Math.floor(s / 60), 'minute');
  if (s < 86400) return unit(Math.floor(s / 3600), 'hour');
  if (s < 7 * 86400) return unit(Math.floor(s / 86400), 'day');
  if (s < 60 * 86400) return unit(Math.floor(s / (7 * 86400)), 'week');
  if (s < 365 * 86400) return unit(Math.floor(s / (30 * 86400)), 'month');
  return exactDate(ts);
}

/** "14 Nov 2026, 09:30" — the row's tooltip for its created date */
export function exactDate(ts: number): string {
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}, ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export interface RowLine {
  /** the one muted line under the title: `created 2 days ago · developer · High · due 14 Nov` */
  text: string;
  /** the created part alone, for its tooltip; '' when the record has no date */
  created: string;
  createdTitle: string;
  /** everything after the created part */
  context: string;
  overdue: boolean;
}

/** What a row says under its title: when it was created and the most useful
 *  context the record carries — who it is for (role, or "reminder"), priority
 *  beyond normal, a due date, comments. The project is the folder's, so it is
 *  not repeated. `showPriority` is false under a priority heading, which says
 *  it. `now` is epoch seconds. */
export function rowLine(r: AgentRecord, now: number, showPriority: boolean): RowLine {
  const created = r.queued_at ? `created ${agoWords(r.queued_at, now)}` : '';
  const parts: string[] = [];
  parts.push(r.executor === 'me' ? 'reminder' : (r.executor || r.role || 'assistant'));
  let overdue = false;
  const due = (r.due ?? '').trim();
  if (due) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(due);
    const month = m ? Number(m[2]) : 0;
    if (m && month >= 1 && month <= 12) {
      const t = new Date(now * 1000);
      const today = t.getFullYear() * 10000 + (t.getMonth() + 1) * 100 + t.getDate();
      overdue = Number(m[1]) * 10000 + month * 100 + Number(m[3]) < today;
      parts.push(`${overdue ? 'overdue' : 'due'} ${Number(m[3])} ${MONTHS[month - 1]}`);
    } else {
      parts.push(`due ${due}`);
    }
  }
  if (showPriority && (r.priority === 'high' || r.priority === 'low')) parts.push(r.priority === 'high' ? 'High' : 'Low');
  const comments = r.comment_count ?? 0;
  if (comments > 0) parts.push(`${comments} ${comments === 1 ? 'comment' : 'comments'}`);
  const context = parts.join(' · ');
  return {
    text: [created, context].filter(Boolean).join(' · '),
    created, createdTitle: r.queued_at ? exactDate(r.queued_at) : '', context, overdue,
  };
}

/** a leading task number ("3.3", "12.", "4)") and the rest of the title, so
 *  the number can sit in its own faint column; no number leaves `num` empty */
export function splitNumber(title: string): { num: string; rest: string } {
  const m = /^(\d+(?:\.\d+)*)[.)]?\s+(\S[\s\S]*)$/.exec(plainTitle(title).trim());
  return m ? { num: m[1], rest: m[2] } : { num: '', rest: plainTitle(title) };
}

export interface SectionGroup {
  key: string;
  /** the project's own heading for these tasks ("3. Homepage sections"); '' for tasks whose line is gone */
  heading: string;
  rows: AgentRecord[];
}

/** Group a page of rows, already in file order, by the heading of the
 *  `tasks.md` line each is bound to. Consecutive rows with one heading form a
 *  group, so the file's own order is never rearranged. A row whose line is gone
 *  has no heading and keeps its place at the end. */
export function groupBySection(rows: AgentRecord[], headingOf: (r: AgentRecord) => string): SectionGroup[] {
  const out: SectionGroup[] = [];
  for (const r of rows) {
    const heading = headingOf(r);
    const last = out[out.length - 1];
    if (last && last.heading === heading) last.rows.push(r);
    else out.push({ key: `${out.length}:${heading}`, heading, rows: [r] });
  }
  return out;
}
