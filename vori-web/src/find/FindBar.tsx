import { useEffect } from 'react';
import type { ReactNode } from 'react';
import { ChevronDown, ChevronUp, Search, X } from 'lucide-react';
import { phaseClass, usePresence } from '../app/motion';
import { Tooltip } from '../components/Tooltip';
import { useActionLabel } from '../keys/useActionLabel';
import { MIN_QUERY, SKIP_ATTR } from './engine';
import type { FindPanel } from './useFindPanel';
import { ICON } from '../components/icons';
import { IconButton } from '../components/IconButton'
import { ROW_RULE } from '../components/Divider';
import { SearchField } from '../components/Field';


/** With its tooltip: the name, and the key as it is bound now. */
function Labelled({ name, action, children }: { name: string; action: string; children: React.ReactElement }) {
  const key = useActionLabel(action);
  return <Tooltip content={key ? `${name} (${key})` : name}>{children}</Tooltip>;
}

/**
 * The icon that opens a panel's find. Icon only: no box, no fill. It takes the
 * colour of the header controls beside it, not the faint grey that reads as
 * disabled, and the 44px tap area on a phone.
 */
export function FindButton({ panel, label }: { panel: FindPanel; label: string }) {
  return (
    <Labelled name={label} action="search.panel">
      <IconButton variant="ghost" size="compact" tooltip={false} label={label} aria-expanded={panel.find.open} onClick={panel.open}>
        <Search size={ICON.inline} strokeWidth={1.5} />
      </IconButton>
    </Labelled>
  );
}

/**
 * The inline bar pinned above a panel's scroller: field, `3 / 17`, previous,
 * next, close. Not a modal and never over the composer. It sits outside the
 * element find searches, and carries `data-find-skip` regardless.
 */
export function FindBar({ panel, label, note }: { panel: FindPanel; label: string; note?: ReactNode }) {
  const { find, inputRef, barRef } = panel;
  const { mounted, phase, instant, ref } = usePresence(find.open, true);

  useEffect(() => {
    if (!find.open || !mounted) return;
    inputRef.current?.focus();
    inputRef.current?.select();
  }, [find.open, mounted, inputRef]);

  if (!mounted) return null;
  const typed = find.query.length >= MIN_QUERY;
  const counter = !typed ? '' : find.count === 0 ? 'no matches' : `${find.index + 1} / ${find.count}`;
  return (
    <div
      ref={(node) => { barRef.current = node; ref(node); }}
      role="search"
      aria-label={label}
      {...{ [SKIP_ATTR]: '' }}
      className={`shrink-0 ${ROW_RULE.below} bg-raised px-lg py-2xs ${phaseClass('fade', phase, instant)}`}
    >
      <div className="flex items-center gap-md">
        <SearchField
          embedded
          ref={inputRef}
          value={find.query}
          onChange={(e) => find.setQuery(e.target.value)}
          aria-label={label}
          placeholder={label}
          spellCheck={false}
          autoComplete="off"
          className="flex-1 font-mono text-body"
        />
        <span aria-live="polite" className="shrink-0 font-mono text-body tabular-nums text-fg-muted">{counter}</span>
        <Labelled name="previous match" action="search.prev">
          <IconButton variant="ghost" size="compact" tooltip={false} label="previous match" disabled={find.count === 0} onClick={find.prev}>
            <ChevronUp size={ICON.inline} strokeWidth={1.5} />
          </IconButton>
        </Labelled>
        <Labelled name="next match" action="search.next">
          <IconButton variant="ghost" size="compact" tooltip={false} label="next match" disabled={find.count === 0} onClick={find.next}>
            <ChevronDown size={ICON.inline} strokeWidth={1.5} />
          </IconButton>
        </Labelled>
        <Labelled name="close find" action="search.close">
          <IconButton variant="ghost" size="compact" tooltip={false} label="close find" onClick={panel.close}>
            <X size={ICON.inline} strokeWidth={1.5} />
          </IconButton>
        </Labelled>
      </div>
      {note && <div className="pb-3xs font-mono text-body text-fg-muted">{note}</div>}
    </div>
  );
}
