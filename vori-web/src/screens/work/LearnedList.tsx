/** Decisions and conventions recorded at one product or project, in place
 *  (design §6). A row is the kind, the title and the date it was confirmed;
 *  opening it reads the note body with `memory.note`. The same section serves
 *  project and product pages. Ten rows, then "Show all N". */
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { WorkLearnedNote } from 'vori-types';
import { Button } from '../../components/Button';
import { Tag } from '../../components/Tag';
import { useServerQuery } from '../../connection/query';
import MarkdownView from '../../scratchpad/MarkdownView';
import { ICON } from '../../components/icons';
import { Prose } from './Doc';
import { ROW_RULE } from '../../components/Divider';

const CAP = 10;
const KIND_LABEL = { decision: 'Decision', convention: 'Convention' } as const;

function NoteBody({ id }: { id: string }) {
  const note = useServerQuery<{ body?: string }>('memory.note', { id });
  const body = note.data?.body?.trim();
  if (body) return <Prose><MarkdownView text={body} /></Prose>;
  return <p className="text-body text-fg-muted">{note.error ? 'This note could not be read.' : note.isLoading ? 'Reading this note…' : 'This note has no written body.'}</p>;
}

function Row({ n }: { n: WorkLearnedNote }) {
  const [open, setOpen] = useState(false);
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <li className={`last:after:hidden ${ROW_RULE.below}`}>
      <Button variant="ghost" size="compact" aria-expanded={open} onClick={() => setOpen((v) => !v)}
              className="flex w-full items-center gap-md px-lg py-md text-left">
        <Chevron size={ICON.control} strokeWidth={1.5} aria-hidden className="shrink-0 text-fg-faint" />
        <Tag className="shrink-0">{KIND_LABEL[n.kind] ?? n.kind}</Tag>
        <span className="min-w-0 flex-1 truncate text-body text-fg">{n.title}</span>
        <span className="shrink-0 text-body text-fg-faint">{n.confirmed_at.slice(0, 10)}</span>
      </Button>
      {open && <div className="px-lg pb-lg"><NoteBody id={n.id} /></div>}
    </li>
  );
}

export function LearnedList({ scope }: { scope: string }) {
  const q = useServerQuery<WorkLearnedNote[]>('work.learned', { scope, limit: 100 });
  const [all, setAll] = useState(false);
  // an older backend does not serve work.learned: say nothing rather than "nothing recorded"
  if (!q.data && !q.error) return null;
  const rows = q.data ?? [];
  const shown = all ? rows : rows.slice(0, CAP);
  return (
    <section aria-label="Decisions and conventions">
      <div className="work-section-title">
        <h2>Decisions &amp; conventions</h2>
        <Link to="/memory" className="text-body text-fg-muted underline underline-offset-4">Open in Memory</Link>
      </div>
      {q.error ? <p role="alert" className="text-body text-error">Could not read what Ginu has recorded here.</p>
        : rows.length === 0 ? <p className="text-body text-fg-muted">Nothing recorded yet. Say “remember this decision” and Ginu files it here.</p>
        : <ul className="flex flex-col rounded-md border border-edge">{shown.map((n) => <Row key={n.id} n={n} />)}</ul>}
      {rows.length > CAP && !all && (
        <Button variant="ghost" size="compact" className="mt-sm" onClick={() => setAll(true)}>Show all {rows.length}</Button>
      )}
    </section>
  );
}
