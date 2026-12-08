/**
 * Global search (search design §4.4): one dialog over whatever screen is up on
 * a desktop, a full-height sheet on a phone. Opened by the top-bar icon or the
 * `search.global` action (Mod+K by default; pressed again, it closes).
 *
 * Keys inside it are the widget's own, not bindable commands: ↑/↓ walk the
 * rows, Enter goes, Esc closes through `overlay.close`. The input is a
 * combobox over a listbox (`aria-activedescendant`), so focus never leaves it.
 */
import { InlineAlert } from '../components/InlineAlert';
import { Search } from 'lucide-react';
import { EmptyLine } from '../components/EmptyState';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { phaseClass, usePresence } from '../app/motion';
import { useIsDesktop } from '../app/useBreakpoint';
import { CloseButton } from '../components/CloseButton';
import { PaneHeader } from '../components/Header';
import { Sheet } from '../components/Sheet';
import { SurfaceSkeleton } from '../components/SurfaceSkeleton';
import { useAction } from '../keys/useAction';
import { useLive } from '../store/live';
import { useConversation, useMachineChannel, useProjects, useReceived } from '../store/slices';
import { useLiveAgents, useScoped } from '../store/projections';
import { CatchingUp, Spinner } from '../components/Loaders';
import { searchBrowser } from './browserSources';
import { flatRows, mergeSections, whenLabel, type Row, type Section } from './results';
import { GONE, jumpExists, openJump } from './jump';
import { useSearchUi } from './searchUi';
import { MIN_SEARCH_CHARS, OLD_SERVER_NOTICE, type SearchHit, type SearchJump, type SearchScope } from './types';
import { useGlobalSearch } from './useGlobalSearch';
import { ICON } from '../components/icons'
import { ROW_RULE } from '../components/Divider';
import { SearchField } from '../components/Field';

const SERVER_SCOPES: SearchScope[] = ['conversation_history', 'stage_files', 'task_history', 'memory'];
const LISTBOX = 'search-listbox';

/** The snippet with each matched run bold. Spans are trusted but clamped. */
function Snippet({ hit }: { hit: SearchHit }) {
  const parts: React.ReactNode[] = [];
  let at = 0;
  const spans = [...hit.spans].sort((a, b) => a[0] - b[0]);
  spans.forEach(([s, e], i) => {
    if (s < at || e > hit.snippet.length) return;
    if (s > at) parts.push(hit.snippet.slice(at, s));
    parts.push(<strong key={i} className="font-semibold text-fg">{hit.snippet.slice(s, e)}</strong>);
    at = e;
  });
  if (at < hit.snippet.length) parts.push(hit.snippet.slice(at));
  return <>{parts}</>;
}

function ResultRow({ row, active, onGo, onHover }: { row: Row; active: boolean; onGo: () => void; onHover: () => void }) {
  const cls = `cursor-pointer px-lg py-sm md:py-xs ${active ? 'bg-hover-raised' : ''}`;
  if (row.type === 'all') {
    return (
      <div id={row.id} role="option" aria-selected={active} onClick={onGo} onMouseMove={onHover}
           className={`${cls} text-body text-fg-muted`}>
        {row.label}
      </div>
    );
  }
  const { hit } = row;
  const meta = [hit.detail, whenLabel(hit.at)].filter(Boolean).join(' · ');
  return (
    <div id={row.id} role="option" aria-selected={active} onClick={onGo} onMouseMove={onHover}
         className={`${cls} flex items-baseline gap-md`}>
      <div className="min-w-0 flex-1">
        <div className="truncate text-body text-fg">{hit.title}</div>
        {hit.snippet && <div className="line-clamp-2 break-words text-body text-fg-muted"><Snippet hit={hit} /></div>}
      </div>
      {meta && <div className="shrink-0 text-label text-fg-faint">{meta}</div>}
    </div>
  );
}

function SectionBlock({ section, rows, activeId, onGo, onHover }: {
  section: Section; rows: Row[]; activeId: string | undefined; onGo: (j: SearchJump) => void; onHover: (id: string) => void;
}) {
  const { def, total, hits, truncated, errors, loading } = section;
  const count = total > hits.length ? `${hits.length} of ${total}` : String(total);
  return (
    <div role="group" aria-label={def.label}>
      <div className="flex items-baseline justify-between px-lg pb-2xs pt-md font-mono text-label uppercase text-fg-faint">
        <span>{def.label}</span>
        {hits.length > 0 && <span>{count}{truncated ? '+' : ''}</span>}
      </div>
      {rows.map((row) => (
        <ResultRow key={row.id} row={row} active={row.id === activeId}
                   onGo={() => onGo(row.type === 'hit' ? row.hit.jump : row.jump)} onHover={() => onHover(row.id)} />
      ))}
      {loading && <div className="px-lg"><SurfaceSkeleton label={def.label} rows={2} /></div>}
      {truncated && <div className="px-lg py-2xs text-body text-fg-muted">Stopped early to stay quick; there may be more.</div>}
      {errors.map((e) => <InlineAlert tone="error" bare className="px-lg py-2xs" key={e}>{e}</InlineAlert>)}
    </div>
  );
}

function SearchBody({ isDesktop }: { isDesktop: boolean }) {
  const seed = useSearchUi((s) => s.seed);
  const [text, setText] = useState(seed);
  const [chip, setChip] = useState('all');
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const navigate = useNavigate();

  useEffect(() => { setText(seed); }, [seed]);
  useEffect(() => { input.current?.focus(); input.current?.select(); }, []);

  const convo = useConversation((s) => s.data);
  const machine = useMachineChannel((s) => s.data);
  const projects = useProjects((s) => s.data);
  // Live tasks come from `agents_live` on a scoped phone (closed ones are the
  // server's `task_history`), and `projects` is asked for while this dialog
  // is open (`useDeclareWants`) — it is searched here, never by the server.
  const { agents } = useLiveAgents();
  const scoped = useScoped();
  const projectsHeld = useReceived('projects');
  // page-owned sources answer in the same frame as the keystroke
  const browser = useMemo(() => searchBrowser(text, {
    machine: machine.lines ?? [],
    conversation: { id: convo.conversation?.id, lines: convo.lines ?? [] },
    projects: projects.projects ?? [],
    agents,
  }), [text, machine.lines, convo.conversation?.id, convo.lines, projects.projects, agents]);
  const server = useGlobalSearch(text);

  const sections = useMemo(() => mergeSections({
    browser, server: server.groups, serverPending: server.pending, serverError: server.error,
    serverScopes: server.served ? SERVER_SCOPES : [],
  }), [browser, server.groups, server.pending, server.error, server.served]);
  const shown = chip === 'all' ? sections : sections.filter((s) => s.def.key === chip);
  const rows = useMemo(() => flatRows(shown), [shown]);
  const activeRow = rows[Math.min(active, rows.length - 1)];

  useEffect(() => { setActive(0); }, [text, chip]);
  useEffect(() => { if (chip !== 'all' && !sections.some((s) => s.def.key === chip)) setChip('all'); }, [sections, chip]);
  useEffect(() => {
    if (activeRow) (document.getElementById(activeRow.id) as (HTMLElement & { scrollIntoView?: (o: object) => void }) | null)?.scrollIntoView?.({ block: 'nearest' });
  }, [activeRow]);

  const go = (j: SearchJump) => {
    // a row that rolled off the page: say so and stay, on the same query
    if (!jumpExists(j)) { useLive.getState().toast(GONE); return; }
    // leave without handing focus back to the opener: the destination owns it now
    useSearchUi.setState({ open: false, opener: null });
    openJump(j, navigate);
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!rows.length) return;
      const step = e.key === 'ArrowDown' ? 1 : -1;
      setActive((a) => (Math.min(a, rows.length - 1) + step + rows.length) % rows.length);
    } else if (e.key === 'Enter' && activeRow) {
      e.preventDefault();
      go(activeRow.type === 'hit' ? activeRow.hit.jump : activeRow.jump);
    }
  };

  const typed = text.trim().length >= MIN_SEARCH_CHARS;
  const settled = !server.pending && !sections.some((s) => s.loading);
  const empty = typed && settled && sections.length === 0;

  return (
    <>
      <PaneHeader className={isDesktop ? undefined : 'bg-band transition focus-within:bg-hover-raised'}>
        <Search size={ICON.inline} strokeWidth={1.5} className="shrink-0 text-fg-muted" aria-hidden />
        <SearchField
          embedded
          ref={input}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-label="search everything"
          aria-expanded={rows.length > 0}
          aria-controls={LISTBOX}
          aria-activedescendant={activeRow?.id}
          aria-autocomplete="list"
          placeholder="search everything"
          spellCheck={false}
          autoComplete="off"
          className="flex-1 font-mono text-body"
        />
        {isDesktop && <span className="shrink-0 text-label text-fg-faint">Esc</span>}
        {!isDesktop && <CloseButton onClose={() => useSearchUi.getState().closeSearch()} size={ICON.control} />}
      </PaneHeader>
      {sections.length > 1 && (
        <div className={`flex shrink-0 gap-sm overflow-x-auto px-lg py-sm ${ROW_RULE.below}`}>
          {[{ key: 'all', label: 'all', n: sections.reduce((n, s) => n + s.total, 0) }, ...sections.map((s) => ({ key: s.def.key, label: s.def.label, n: s.total }))].map((c) => (
            <button
              key={c.key}
              type="button"
              aria-pressed={chip === c.key}
              onClick={() => setChip(c.key)}
              className={`shrink-0 rounded-pill border px-sm py-2xs font-mono text-label uppercase transition md:py-3xs ${
                chip === c.key ? 'border-line bg-hover-raised text-fg' : 'border-edge text-fg-muted hover:text-fg'}`}
            >
              {c.label} {c.n}
            </button>
          ))}
        </div>
      )}
      <CatchingUp slices={['projects']} label="Updating projects" />
      <div id={LISTBOX} role="listbox" aria-label="results" className="min-h-0 flex-1 overflow-y-auto pb-sm">
        {shown.map((s) => (
          <SectionBlock key={s.def.key} section={s} rows={rows.filter((r) => r.section === s.def.key)}
                        activeId={activeRow?.id} onGo={go} onHover={(id) => setActive(rows.findIndex((r) => r.id === id))} />
        ))}
        {scoped && typed && !projectsHeld && <Spinner label="Loading project list" />}
        {!typed && <div className="px-lg py-md text-body text-fg-muted">Search everything Ginu holds on this machine.</div>}
        {empty && <EmptyLine className="px-lg py-md">No matches in anything Ginu holds</EmptyLine>}
        {server.oldServer && typed && <div className="px-lg py-sm text-body text-fg-faint">{OLD_SERVER_NOTICE}</div>}
      </div>
    </>
  );
}

/** Mounted once, in App. Renders nothing while closed. */
export function SearchDialog() {
  const open = useSearchUi((s) => s.open);
  const isDesktop = useIsDesktop();
  const presence = usePresence(open, true);
  useAction('search.global', () => { useSearchUi.getState().toggleSearch(); });
  useAction('overlay.close', () => { useSearchUi.getState().closeSearch(); }, { enabled: open });
  if (!presence.mounted) return null;

  if (!isDesktop) {
    return (
      <div className="fixed inset-0 z-40">
        <Sheet level="overlay" phone="full" ref={presence.ref} role="dialog" aria-modal="true" aria-label="search everything"
               className={`absolute inset-0 flex flex-col ${phaseClass('sheet', presence.phase, presence.instant)}`}>
          <SearchBody isDesktop={false} />
        </Sheet>
      </div>
    );
  }
  return (
    <div className="fixed inset-0 z-40 flex items-start justify-center px-3xl pt-[15vh]" onClick={() => useSearchUi.getState().closeSearch()}>
      <div className={`vori-scrim absolute inset-0 ${phaseClass('modal-scrim', presence.phase, presence.instant)}`} />
      <Sheet level="overlay" ref={presence.ref} role="dialog" aria-modal="true" aria-label="search everything"
             onClick={(e) => e.stopPropagation()}
             className={`relative flex max-h-[70vh] w-full max-w-xl flex-col overflow-hidden ${phaseClass('modal-dialog', presence.phase, presence.instant)}`}>
        <SearchBody isDesktop />
      </Sheet>
    </div>
  );
}
