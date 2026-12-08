/**
 * The one Filter control for Board, Backlog and History.
 *
 * The three tabs used to carry three toolbars (a project picker, a category
 * picker, a workflow toggle, a status select, a Filters disclosure). They are
 * now one button on the tab row and one popover holding whichever groups the
 * tab has — Project, Category, Status, Type, "Include workflow tasks". Set
 * something and the button reads `Filter · 2` and a removable chip per active
 * value sits under the tabs; set nothing and there is no row at all, so the
 * default screen has no chrome between the tabs and the work.
 *
 * Desktop hangs the popover off the button; below `md` it is `InfoPanel`'s
 * bottom sheet, as every other flyout is on a phone. The rows are the same
 * component either way. All state is the caller's (it lives in the URL).
 */

import { Check, SlidersHorizontal, X } from 'lucide-react';
import { useRef, useState } from 'react';
import { useIsDesktop } from '../../app/useBreakpoint';
import { AnchoredPopover } from '../../components/AnchoredPopover';
import { Button } from '../../components/Button';
import { ICON } from '../../components/icons';
import { InfoPanel } from '../../infopanel/InfoPanel';

export interface FilterOption { value: string; label: string }

export type FilterGroup =
  /** any number of values at once (projects, categories) */
  | { kind: 'multi'; id: string; label: string; options: FilterOption[]; selected: Set<string>; onToggle: (v: string) => void }
  /** exactly one value; `value === off` means the filter is not set */
  | { kind: 'single'; id: string; label: string; options: FilterOption[]; value: string; off: string; onChange: (v: string) => void }
  /** one yes/no (workflow tasks) */
  | { kind: 'flag'; id: string; label: string; on: boolean; onChange: (on: boolean) => void };

/** what is set right now, one entry per removable chip */
export function activeChips(groups: FilterGroup[]): Array<{ key: string; label: string; remove: () => void }> {
  const out: Array<{ key: string; label: string; remove: () => void }> = [];
  for (const g of groups) {
    if (g.kind === 'multi') {
      for (const v of g.selected) {
        out.push({ key: `${g.id}:${v}`, label: g.options.find((o) => o.value === v)?.label ?? v, remove: () => g.onToggle(v) });
      }
    } else if (g.kind === 'single') {
      if (g.value !== g.off) {
        out.push({ key: g.id, label: g.options.find((o) => o.value === g.value)?.label ?? g.value, remove: () => g.onChange(g.off) });
      }
    } else if (g.on) {
      out.push({ key: g.id, label: g.label, remove: () => g.onChange(false) });
    }
  }
  return out;
}

const ROW = 'flex w-full items-center gap-sm justify-start text-left';

function Rows({ groups }: { groups: FilterGroup[] }) {
  return (
    <div className="flex flex-col gap-sm p-sm">
      {groups.map((g) => (
        <div key={g.id} role="group" aria-label={g.label} className="flex flex-col gap-3xs">
          {g.kind !== 'flag' && <div className="px-sm pt-xs text-label uppercase text-fg-faint">{g.label}</div>}
          {g.kind === 'multi' && g.options.map((o) => {
            const on = g.selected.has(o.value);
            return (
              <Button key={o.value} variant="ghost" size="compact" role="checkbox" aria-checked={on} className={ROW}
                      onClick={() => g.onToggle(o.value)}>
                <span className="flex min-w-0 flex-1 items-center gap-sm">
                  <span className={`min-w-0 flex-1 truncate ${on ? 'text-fg' : 'text-fg-muted'}`}>{o.label}</span>
                  {on && <Check aria-hidden size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg" />}
                </span>
              </Button>
            );
          })}
          {g.kind === 'single' && g.options.map((o) => {
            const on = g.value === o.value;
            return (
              <Button key={o.value} variant="ghost" size="compact" role="radio" aria-checked={on} className={ROW}
                      onClick={() => g.onChange(o.value)}>
                <span className="flex min-w-0 flex-1 items-center gap-sm">
                  <span className={`min-w-0 flex-1 truncate ${on ? 'text-fg' : 'text-fg-muted'}`}>{o.label}</span>
                  {on && <Check aria-hidden size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg" />}
                </span>
              </Button>
            );
          })}
          {g.kind === 'flag' && (
            <Button variant="ghost" size="compact" role="checkbox" aria-checked={g.on} className={ROW}
                    onClick={() => g.onChange(!g.on)}>
              <span className="flex min-w-0 flex-1 items-center gap-sm">
                <span className={`min-w-0 flex-1 truncate ${g.on ? 'text-fg' : 'text-fg-muted'}`}>{g.label}</span>
                {g.on && <Check aria-hidden size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg" />}
              </span>
            </Button>
          )}
        </div>
      ))}
    </div>
  );
}

export function TasksFilter({ groups }: { groups: FilterGroup[] }) {
  const isDesktop = useIsDesktop();
  const anchor = useRef<HTMLSpanElement | null>(null);
  const [open, setOpen] = useState(false);
  const shown = groups.filter((g) => g.kind !== 'multi' || g.options.length > 0);
  if (shown.length === 0) return null;
  const count = activeChips(shown).length;
  return (
    <>
      <span ref={anchor} className="inline-flex shrink-0">
        <Button variant="secondary" size="compact" aria-haspopup="dialog" aria-expanded={open}
                aria-label={count > 0 ? `Filter, ${count} set` : 'Filter'}
                data-tasks-filter="" className="whitespace-nowrap"
                onClick={() => setOpen((o) => !o)}>
          <span className="flex items-center gap-xs">
            <SlidersHorizontal aria-hidden size={ICON.micro} strokeWidth={1.5} />
            Filter{count > 0 ? ` · ${count}` : ''}
          </span>
        </Button>
      </span>
      {isDesktop ? (
        <AnchoredPopover anchor={anchor} open={open} minWidth={240}
                         onClose={(reason) => { setOpen(false); if (reason === 'escape') anchor.current?.querySelector('button')?.focus(); }}>
          <Rows groups={shown} />
        </AnchoredPopover>
      ) : (
        <InfoPanel open={open} onClose={() => setOpen(false)} title="Filter" ignoreCloseSelector="[data-tasks-filter]">
          <Rows groups={shown} />
        </InfoPanel>
      )}
    </>
  );
}

/** the removable chips under the tabs; nothing at all when nothing is set */
export function FilterChips({ groups }: { groups: FilterGroup[] }) {
  const chips = activeChips(groups);
  if (chips.length === 0) return null;
  return (
    <div role="group" aria-label="Active filters" className="flex flex-wrap items-center gap-sm">
      {chips.map((c) => (
        <Button key={c.key} variant="secondary" size="compact" aria-label={`remove filter ${c.label}`} onClick={c.remove}>
          <span className="flex items-center gap-xs">{c.label}<X aria-hidden size={ICON.micro} strokeWidth={1.5} /></span>
        </Button>
      ))}
    </div>
  );
}
