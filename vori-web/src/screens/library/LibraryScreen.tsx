/**
 * Library tab (mobile nav v2, tasks.md §2.1, D2): two cards — Work and
 * Memory — each a link to the surface it summarises. On desktop the route is
 * not a page and replaces itself with /work/projects.
 *
 * Work reads the `projects` slice. Memory is built floor-first from the
 * pushed `memory_meta` slice (total notes, last write, the dreamer's phase),
 * then gains "added this week" and the two newest notes when the
 * `memory.topics` and `memory.recent` queries answer. Those are fetched on
 * open, not pushed; a server that does not serve them just leaves the card
 * at its floor.
 *
 * Nothing is guessed: a card whose slice has not arrived or is catching up
 * shows its loading state, and so does a query clause while it is fetching.
 */

import { Page } from '../../components/Page';
import { Briefcase, Database } from 'lucide-react';
import { Skeleton } from '../../components/SurfaceSkeleton';
import { Navigate } from 'react-router-dom';
import { useIsDesktop } from '../../app/useBreakpoint';
import { HubCard, HubEmpty, HubLine } from '../../components/HubCard';
import { useServerQuery } from '../../connection/query';
import { useMemoryMeta, useProjects, useSliceFresh } from '../../store/slices';
import { useLive } from '../../store/live';
import { useWired } from '../../store/wired';
import { projectStageLabel } from '../work/projectFocus';

/** Where a card stands: loading until the server has said what it serves and
 *  the slice has arrived and caught up; unavailable only when it does not
 *  serve the slice at all. */
function useCardState(slice: 'projects' | 'memory_meta'): 'loading' | 'unavailable' | 'ready' {
  const { ready, wired } = useWired({ slices: [slice] });
  const fresh = useSliceFresh(slice);
  if (!ready) return 'loading';
  if (!wired) return 'unavailable';
  return fresh ? 'ready' : 'loading';
}

const bar = (label: string, width: string) => (
  <Skeleton label={label} inline className={`h-3 ${width}`} />
);

/** `just now`, `5m`, `2h`, `3d` — how long ago, short enough for a line's tail */
export function shortAgo(stamp: string | undefined, now = Date.now()): string {
  const at = stamp ? Date.parse(stamp) : NaN;
  if (Number.isNaN(at)) return '';
  const minutes = Math.max(0, Math.floor((now - at) / 60_000));
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)}h`;
  return `${Math.floor(minutes / 1440)}d`;
}

function WorkCard() {
  const state = useCardState('projects');
  const { products = [], projects = [], active } = useProjects((s) => s.data);
  const current = active ? projects.find((p) => p.slug === active) : undefined;
  const activeCount = projects.filter((p) => p.status === 'active').length;
  const total = current ? current.tasks.open + current.tasks.done : 0;
  return (
    <HubCard to="/work/projects" icon={Briefcase} name="Work" loading={state === 'loading'}
             caption={state === 'unavailable' ? 'not available here' : undefined}>
      {state === 'ready' && (
        <>
          {current ? (
            <HubLine glyph={<span className="h-[7px] w-[7px] shrink-0 rounded-pill bg-accent" />}>
              <span className="block truncate">{current.name}</span>
              <span className="block truncate text-label text-fg-muted">
                active for voice · {projectStageLabel(current).toLowerCase()}
                {total > 0 && ` · ${current.tasks.done} of ${total} tasks`}
              </span>
            </HubLine>
          ) : (
            <HubEmpty>{active ? 'The active project is not in the list' : 'No project active for voice'}</HubEmpty>
          )}
          <HubLine>
            <span className="text-fg-muted">
              {products.length} {products.length === 1 ? 'product' : 'products'} · {activeCount} active {activeCount === 1 ? 'project' : 'projects'}
            </span>
          </HubLine>
        </>
      )}
    </HubCard>
  );
}

interface TopicsAnswer { added_this_week: number }
interface RecentAnswer { entries: Array<{ title: string; created?: string; last_confirmed?: string }> }

/** a query's answer, only while it is known to be current: not fetching, not
 *  failed, and the link is live (a cached answer from before a drop is old) */
function useFreshQuery<T>(name: string, params: Record<string, unknown>) {
  const live = useLive((s) => s.conn === 'live');
  const q = useServerQuery<T>(name, params);
  return {
    data: live && !q.isFetching && !q.isError ? q.data : undefined,
    loading: q.isFetching,
  };
}

function MemoryCard() {
  const state = useCardState('memory_meta');
  const meta = useMemoryMeta((s) => s.data);
  const topics = useFreshQuery<TopicsAnswer>('memory.topics', {});
  const recent = useFreshQuery<RecentAnswer>('memory.recent', { limit: 2 });

  const counts = meta.counts ?? {};
  const known = Object.keys(counts).length > 0;
  const total = (counts['about-me'] ?? 0) + (counts.products ?? 0) + (counts.conventions ?? 0)
    + (counts.decisions ?? 0)
    + Object.values(counts.projects ?? {}).reduce((a, n) => a + n, 0);
  const added = topics.data?.added_this_week;
  const notes = (recent.data?.entries ?? []).slice(0, 2);
  const wrote = shortAgo(meta.last_write?.at);
  const dreamer = meta.dreamer?.status;
  const footer = [
    wrote && `last updated ${wrote === 'just now' ? wrote : `${wrote} ago`}`,
    dreamer && `dreamer ${dreamer}`,
  ].filter(Boolean).join(' · ');

  return (
    <HubCard to="/memory" icon={Database} name="Memory" loading={state === 'loading'}
             number={state === 'ready' && known ? total : undefined}
             caption={state === 'unavailable' ? 'not available here' : (
               <>
                 {known ? 'notes' : 'memory'}
                 {topics.loading
                   ? <> · {bar('Loading added this week', 'w-16')}</>
                   : added !== undefined && ` · ${added} added this week`}
               </>
             )}>
      {state === 'ready' && (
        <>
          {recent.loading && bar('Loading recent notes', 'm-sm w-3/5')}
          {notes.map((n, i) => (
            <HubLine key={i} tail={shortAgo(n.last_confirmed || n.created)}>{n.title}</HubLine>
          ))}
          {footer && <HubLine><span className="text-fg-muted">{footer}</span></HubLine>}
        </>
      )}
    </HubCard>
  );
}

export function LibraryScreen() {
  const isDesktop = useIsDesktop();
  if (isDesktop) return <Navigate replace to="/work/projects" />;
  return (
    <Page scroll className="vori-bounce">
      <WorkCard />
      <MemoryCard />
    </Page>
  );
}
