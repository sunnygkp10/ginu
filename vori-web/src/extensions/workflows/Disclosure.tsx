/** A collapsed section with a one-line summary on its right: "▸ Data    none". */
import { ChevronRight } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { ICON } from '../../components/icons';

export function Disclosure({ title, summary, defaultOpen = false, children }: {
  title: ReactNode; summary?: string; defaultOpen?: boolean; children: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="flex flex-col gap-sm">
      <button
        type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-xs text-left"
      >
        <ChevronRight
          size={ICON.inline} strokeWidth={1.5}
          className={`shrink-0 transition-transform duration-micro ${open ? 'rotate-90' : ''}`}
        />
        <span className="min-w-0 flex-1 text-body font-medium text-fg">{title}</span>
        <span className="flex-1" />
        {summary && <span className="text-body text-fg-faint">{summary}</span>}
      </button>
      {open && <div className="flex flex-col gap-lg">{children}</div>}
    </section>
  );
}
