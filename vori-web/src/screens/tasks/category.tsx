/**
 * A task's category tag — a label, never a place. The janitor guesses it
 * (`janitor.classify_tasks`), a person can change it in one action, and a
 * person's choice is never overwritten. The list of categories is the
 * server's (`TASK_CATEGORIES`); the browser only offers what it is told, with
 * a default for a server that predates the tag.
 */

import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import type { AgentRecord } from 'vori-types';
import { Dropdown } from '../../components/Dropdown';
import { Tag } from '../../components/Tag';
import { pendingAct } from '../../components/pendingAction';
import { connection } from '../../connection/connection';
import { useWired } from '../../store/wired';
import { parseProjectFilter, serializeProjectFilter } from './shared';

export const DEFAULT_CATEGORIES = ['Personal', 'Work', 'Ginu'];

/** the filter value for "no tag" — what the server's `none` means */
export const UNTAGGED = 'none';

let cached: string[] | null = null;

/** The category list, asked once per page load. */
export function useCategories(): string[] {
  const [list, setList] = useState<string[]>(cached ?? DEFAULT_CATEGORIES);
  useEffect(() => {
    if (cached) return;
    connection.act('task_categories', {}, (ok, _why, data) => {
      const got = (data as { categories?: string[] } | undefined)?.categories;
      if (ok && Array.isArray(got) && got.length > 0) { cached = got; setList(got); }
    });
  }, []);
  return list;
}

/** the small tag on a row or card; nothing when the task is untagged */
export function CategoryChip({ r }: { r: AgentRecord }) {
  if (!r.category) return null;
  return (
    <Tag verbatim className="shrink-0" data-category={r.category}
         title={r.category_by === 'user' ? 'Category (set by you)' : 'Category (guessed by Ginu)'}>
      {r.category}
    </Tag>
  );
}

/** change the tag in one action; the first option clears it */
export function CategoryPicker({ r, onDone }: { r: AgentRecord; /** called after a choice, so an inline row can close */ onDone?: () => void }) {
  const wired = useWired({ acts: ['task_category'] });
  const cats = useCategories();
  const known = r.category && !cats.includes(r.category) ? [r.category] : [];
  const options = [
    { value: '', label: 'No category' },
    ...[...cats, ...known].map((c) => ({ value: c, label: c })),
  ];
  return (
    <Dropdown aria-label="Category" value={r.category ?? ''} options={options} mono
              disabled={!wired.wired} className="w-44"
              onChange={(v) => { void pendingAct('task_category', { label: r.label, category: v }); onDone?.(); }} />
  );
}

/** `?category=` — shared across Board, Backlog and History like `?project=`. */
export function useCategoryFilter() {
  const [params, setParams] = useSearchParams();
  const selected = useMemo(() => parseProjectFilter(params.get('category')), [params]);
  const param = serializeProjectFilter(selected);
  const set = (next: Set<string>) => {
    const p = new URLSearchParams(params);
    const v = serializeProjectFilter(next);
    if (v) p.set('category', v); else p.delete('category');
    p.delete('page'); // a changed filter is a different list
    setParams(p);
  };
  const toggle = (c: string) => {
    const next = new Set(selected);
    if (next.has(c)) next.delete(c); else next.add(c);
    set(next);
  };
  return { selected, param, toggle, clear: () => set(new Set()),
           matches: (r: AgentRecord) => selected.size === 0 || selected.has(r.category || UNTAGGED) };
}
