/**
 * Memory, per the export frame: tree (330px, mono, ▸/▾ glyph rows, selected
 * row raised) · entry as a flush document panel (border-left, half-sunken
 * bg, metadata header) · the dreamer band along the bottom (description +
 * schedule on the left, PASS HISTORY on the right). Tree and counts come
 * from memory_meta.files; search/read are the two memory acts this screen
 * uses — it is read-only, memory changes only by asking Ginu. The dreamer
 * controls and pass history have no backing slice yet (audit B/C) —
 * NotWired.
 */

import { Divider, ROW_RULE } from '../../components/Divider';
import { IconButton } from '../../components/IconButton';
import { Page } from '../../components/Page';
import { CatchingUp } from '../../components/Loaders';
import { EmptyLine } from '../../components/EmptyState';
import { Search } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { Breadcrumb } from '../../app/crumbs';
import { connection } from '../../connection/connection';
import { NotWired, NotWiredButton } from '../../components/NotWired';
import { SurfaceSkeleton } from '../../components/SurfaceSkeleton';
import { useMemoryMeta, useReceived } from '../../store/slices';
import { useWired } from '../../store/wired';
import { VaultMemory } from './VaultMemory';
import { ICON } from '../../components/icons'
import { SearchField } from '../../components/Field';

interface SearchHit {
  name: string;
  line: number;
  text: string;
}

function ago(ts: number): string {
  if (!ts) return '';
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/** Frontmatter and --- fences faint, markdown headings bright, body muted. */
function lineColor(text: string, inFrontmatter: boolean): string {
  if (inFrontmatter || text.trim() === '---') return 'var(--fg-faint)';
  if (text.startsWith('#')) return 'var(--fg)';
  return 'var(--fg-muted)';
}

function FileEntry({ name, onBack }: { name: string; onBack: () => void }) {
  const readWired = useWired({ acts: ['memory_read'] });
  const files = useMemoryMeta((s) => s.data.files) ?? [];
  const meta = files.find((f) => f.name === name);
  const [lines, setLines] = useState<string[] | null>(null);

  const reread = () => {
    connection.act('memory_read', { name }, (ok, _why, data) => {
      if (ok && Array.isArray(data)) setLines(data.map(String));
    });
  };

  useEffect(() => {
    setLines(null);
    if (readWired.wired) reread();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name, readWired.wired]);

  if (!readWired.wired) return <NotWired what="memory file contents" />;

  // Track frontmatter fences so the block between leading --- lines reads faint.
  let fences = 0;

  return (
    <div
      className={`flex min-h-0 min-w-0 flex-1 flex-col ${ROW_RULE.start}`}
      style={{ background: 'color-mix(in srgb, var(--bg) 55%, var(--bg-raised))' }}
    >
      <div className="flex items-center gap-md px-xl py-md font-mono text-body text-fg-faint">
        <IconButton variant="ghost" size="compact" label="back to the tree" tooltip={false} onClick={onBack} className="md:hidden">←</IconButton>
        <span className="truncate text-body font-semibold text-fg">{name}</span>
        <span className="flex-1" />
        {meta && (
          <span className="whitespace-nowrap">
            {meta.kind} · {meta.lines} lines · {ago(meta.updated_at)} · {meta.provenance}
          </span>
        )}
      </div>
      <Divider placement="row" />
      {lines === null ? (
        <div className="px-xl py-lg font-mono text-body text-fg-faint">reading…</div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-xl py-lg">
          {lines.map((text, i) => {
            const inFm = fences === 1 && text.trim() !== '---';
            if (text.trim() === '---' && i < 12) fences += 1;
            return (
              <div key={`${i}-${text}`} className="flex items-start gap-md">
                <span
                  className="min-w-0 flex-1 whitespace-pre-wrap font-mono text-body"
                  style={{ color: lineColor(text, inFm) }}
                >
                  {text || ' '}
                </span>
              </div>
            );
          })}
          <div className="pt-md font-mono text-body text-fg-faint">
            read-only — say it to Ginu to change a note
          </div>
        </div>
      )}
    </div>
  );
}

function DreamerBand() {
  return (
    <div className="flex shrink-0 flex-col">
      <Divider placement="row" />
      <div className="flex flex-col md:flex-row">
      <div className="flex w-full flex-col gap-md py-lg pr-xl md:w-[330px] md:shrink-0">
        <span className="font-mono text-label font-semibold uppercase text-fg-faint">the dreamer</span>
        <span className="text-body text-fg-muted">
          An overnight pass that pulls upstream changes, reads and understands them alongside
          your own work, and builds the knowledge graph: new entries filed, existing knowledge
          updated and re-validated, challenged assumptions flagged. Every pass is a commit you
          can read and revert; it never edits invisibly.
        </span>
        <div className="flex flex-col gap-sm font-mono text-body text-fg-faint">
          <Divider placement="row" />
          <span>runs when idle, overnight, at most every 12h</span>
          <div className="flex items-center gap-md">
            <NotWiredButton label="run now" />
            <NotWiredButton label="pause" />
          </div>
        </div>
      </div>
      <div className={`flex min-w-0 flex-1 flex-col gap-sm py-lg md:pl-xl max-md:before:hidden ${ROW_RULE.start}`}>
        <div className="flex flex-col gap-sm">
          <span className="font-mono text-label font-semibold uppercase text-fg-faint">pass history</span>
          <Divider placement="row" />
        </div>
        <NotWired what="dreamer pass history" />
      </div>
      </div>
    </div>
  );
}

export function MemoryScreen() {
  // A server that lists the vault queries gets the reconciled-memory
  // experience (memory spec §9.6); older servers keep the flat-file view.
  const vaultMode = useWired({ queries: ['memory.tree', 'memory.note'] });
  if (vaultMode.wired) return <VaultMemory />;
  return <LegacyMemory />;
}

function LegacyMemory() {
  const memory = useMemoryMeta((s) => s.data);
  const wired = useWired({ slices: ['memory_meta'] });
  const received = useReceived('memory_meta');
  const searchWired = useWired({ acts: ['memory_search'] });
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [selected, setSelected] = useState<string>('');
  const [query, setQuery] = useState('');
  const [hits, setHits] = useState<SearchHit[] | null>(null);

  const byKind = useMemo(() => {
    const groups: Record<string, typeof memory.files> = {};
    for (const f of memory.files ?? []) {
      (groups[f.kind || 'other'] ??= []).push(f);
    }
    return groups;
  }, [memory.files]);

  useEffect(() => {
    if (!query.trim() || !searchWired.wired) {
      setHits(null);
      return;
    }
    const t = setTimeout(() => {
      connection.act('memory_search', { q: query.trim() }, (ok, _why, data) => {
        if (ok && Array.isArray(data)) setHits(data as SearchHit[]);
      });
    }, 250);
    return () => clearTimeout(t);
  }, [query, searchWired.wired]);

  return (
    <Page scroll className="vori-bounce min-h-0">
      <Breadcrumb />
      <p className="hidden max-w-xl text-body text-fg-faint md:block">
        What Ginu has learned about you and your work, kept as plain files in a git-backed
        vault. This screen reads them — to change one, say so.
      </p>

      <CatchingUp slices={['memory_meta']} />
      {!wired.wired ? (
        <NotWired what="memory index" />
      ) : !received ? (
        <SurfaceSkeleton label="memory" />
      ) : (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex min-h-0 flex-1 flex-col gap-md md:flex-row md:gap-0">
            <div className={`w-full shrink-0 flex-col gap-md md:flex md:w-[330px] md:pr-2xl ${selected ? 'hidden' : 'flex'}`}>
              <SearchField
                mono
                leading={<Search size={ICON.inline} strokeWidth={1.5} />}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="search memory"
                aria-label="search memory"
                disabled={!searchWired.wired}
              />
              {hits !== null ? (
                <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
                  {hits.length === 0 && (
                    <EmptyLine className="px-sm py-2xs">No matches</EmptyLine>
                  )}
                  {hits.map((hit, i) => (
                    <button
                      key={i}
                      onClick={() => {
                        setSelected(hit.name);
                        setQuery('');
                      }}
                      className="rounded-sm px-sm py-xs text-left transition hover:bg-hover"
                    >
                      <div className="font-mono text-body text-fg">{hit.name}:{hit.line}</div>
                      <div className="truncate text-body text-fg-muted">{hit.text}</div>
                    </button>
                  ))}
                </div>
              ) : (
                <div className="flex min-h-0 flex-1 flex-col overflow-y-auto font-mono text-body leading-loose">
                  {Object.entries(byKind).map(([kind, files]) => {
                    const isOpen = open[kind] ?? kind === 'decisions';
                    return (
                      <div key={kind}>
                        <button
                          onClick={() => setOpen((o) => ({ ...o, [kind]: !isOpen }))}
                          className="block w-full text-left transition hover:text-fg"
                          style={{ color: isOpen ? 'var(--fg)' : 'var(--fg-muted)' }}
                        >
                          {isOpen ? '▾' : '▸'} {kind}
                        </button>
                        {isOpen &&
                          files.map((f) => (
                            <button
                              key={f.name}
                              onClick={() => setSelected(f.name)}
                              className={`block w-full truncate rounded-sm pl-[22px] pr-sm text-left transition ${selected === f.name ? 'vori-selection' : 'hover:bg-hover'}`}
                              style={{ color: selected === f.name ? 'var(--fg)' : 'var(--fg-muted)' }}
                            >
                              {f.name.split('/').pop()}
                            </button>
                          ))}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {selected ? (
              <FileEntry name={selected} onBack={() => setSelected('')} />
            ) : (
              <div
                className={`hidden min-w-0 flex-1 items-center justify-center font-mono text-body text-fg-faint md:flex ${ROW_RULE.start}`}
                style={{ background: 'color-mix(in srgb, var(--bg) 55%, var(--bg-raised))' }}
              >
                pick a file — or search
              </div>
            )}
          </div>
          <DreamerBand />
        </div>
      )}
    </Page>
  );
}
