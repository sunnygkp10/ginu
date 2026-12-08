/**
 * The scratchpad's shell, for any page that hosts it (Home, and the Work
 * detail pages — work brief part 4: "the SAME scratchpad, as a right
 * panel on this page"). One occupant (occupant.ts), the 10m surface
 * (`Sheet level="sheet"`), the rule-10 motion (enter with movement,
 * content crossfades on replace), the phone sheet. The hook owns the
 * presence and the animate decision; the two components render it. The
 * Scratchpad component itself is reused, never forked.
 *
 * This used to also collapse to a 28px strip whenever the attention
 * panel opened, to free up grid space for that panel's old 60/40 split.
 * The attention panel is an overlay now (attention/AttentionPanel.tsx,
 * built on the shared InfoPanel) — it paints over whatever's underneath
 * rather than asking for room, so the scratchpad no longer needs to
 * make way for it.
 */

import { ChevronDown, X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { ReactNode } from 'react';
import type { ReviewPendingItem } from 'vori-types';
import { CrossFade, phaseClass, usePresence } from '../app/motion';
import { connection } from '../connection/connection';
import { useReview } from '../store/slices';
import { useWired } from '../store/wired';
import {
  closeScratchpad, markUserGesture, recentUserGesture, useScratchpadOccupant,
  type Occupant, type ScratchpadOwner,
} from './occupant';
import { Scratchpad } from './Scratchpad';
import { usePadSession } from './padSession';
import { ICON } from '../components/icons'
import { Sheet } from '../components/Sheet';
import { Divider } from '../components/Divider';
import { IconButton } from '../components/IconButton';
import { PaneHeader } from '../components/Header';
import type { HeaderSlot } from './headerSlot';

const desktopQuery = matchMedia('(min-width: 768px)');
export function useIsDesktop(): boolean {
  return useSyncExternalStore(
    (cb) => {
      desktopQuery.addEventListener('change', cb);
      return () => desktopQuery.removeEventListener('change', cb);
    },
    () => desktopQuery.matches,
  );
}

export function useScratchpadPanel(owner: ScratchpadOwner) {
  const reviewActive = useReview((s) => s.data.active);
  const isDesktop = useIsDesktop();
  const occupant = useScratchpadOccupant(owner);
  const open = occupant !== null;
  const [sheetCollapsed, setSheetCollapsed] = useState(false);

  const occupantId = occupant === null ? '' :
    occupant.kind === 'agent' ? `agent:${occupant.label}` :
    occupant.kind === 'review' ? `review:${String(reviewActive?.id ?? '')}` :
    occupant.kind === 'pairing' ? `pairing:${occupant.url}` :
    `component:${occupant.at}`;
  useEffect(() => { setSheetCollapsed(false); }, [occupantId]);
  // full screen ends with the pad, not with a push: whatever closes it (the ×,
  // a voice hide, the idle close) takes the occupant away, and this is the one
  // place that sees all of them
  useEffect(() => { if (!open) usePadSession.getState().reset(); }, [open]);

  // motion rule 4: a browser gesture animates, a push or a spoken command
  // lands instantly — decided during render so the presence hook reads it
  // in the same commit (see HomeScreen for the reasoning)
  const sheetOpen = open && !sheetCollapsed && !isDesktop;
  const key = `${open}|${sheetOpen}`;
  const prevKey = useRef(key);
  const animRef = useRef(false);
  if (key !== prevKey.current) {
    animRef.current = recentUserGesture();
    prevKey.current = key;
  }
  const animate = animRef.current;
  const panel = usePresence(open && isDesktop, animate);
  const sheet = usePresence(sheetOpen, animate);
  const lastOccupant = useRef<Occupant>(occupant);
  if (occupant !== null) lastOccupant.current = occupant;
  const lastId = useRef(occupantId);
  if (occupantId) lastId.current = occupantId;

  /** the grid's second column for the host's shell row */
  const columns = !isDesktop || !panel.mounted
    ? 'minmax(0, 1fr) 0fr'
    : panel.phase === 'exit' ? 'minmax(0, 1fr) 0fr'
    : 'minmax(0, 4fr) minmax(0, 6fr)';
  const transition = animate && !panel.instant
    ? `grid-template-columns var(${open ? '--dur-enter' : '--dur-exit'}) var(--ease-enter)`
    : undefined;

  return {
    open, isDesktop, animate, panel, sheet,
    sheetCollapsed, setSheetCollapsed,
    occupant: lastOccupant.current, occupantId: lastId.current,
    columns, transition,
    close: () => closeScratchpad(owner),
  };
}

type Shell = ReturnType<typeof useScratchpadPanel>;

/** reopen exactly the review this chip names — the same two doors the
 *  ordinary UI already uses (TasksScreen's `review_open`, WorkScreen's
 *  `stage_review`), never a third reopen path of its own. */
export function reopenParkedReview(item: ReviewPendingItem): void {
  markUserGesture();
  const t = item.target;
  if (t.type === 'task') connection.act('review_open', { agent: t.label });
  else if (t.type === 'work') connection.act('stage_review', { project: t.project, stage: t.stage });
  // 'work_file' (the vault note, not a stage): no browser act opens it
  // today — the chip stays parked until reopened the way it first was.
}

/** Bin ONE parked review by hand (reviewstuck) — the chip the user is
 *  looking at and has decided against, without reopening it and without
 *  waiting out the day-long TTL. Fire-and-forget: the server owns the
 *  parked list, so the chip goes when the next `review_pending_changed`
 *  lands rather than on an optimistic write. A refused or unanswered remove
 *  then leaves the chip exactly where it was, which is the honest reading of
 *  "it is still parked" — never a chip that vanished and came back. */
export function forgetParkedReview(item: ReviewPendingItem): void {
  markUserGesture();
  connection.act('review_forget', { key: item.key });
}

/** One parked review, taskbar-style — reviewdefer §3/§4. Entrance only
 *  (`--dur-enter`, the fade token every chip in the app already uses);
 *  removal is immediate; the asymmetry the house rule asks for costs
 *  nothing to keep since there's no exit choreography here to slow down.
 *
 *  reviewstuck: the chip carries its own × as well as its reopen, so the
 *  pill is a span holding two buttons rather than one — a button inside a
 *  button is invalid, and the two do different things. The × is absent, not
 *  inert, on a backend that predates `review_forget`: a control that does
 *  nothing when pressed is worse than no control. */
function ReviewChip({ item }: { item: ReviewPendingItem }) {
  const presence = usePresence(true, true);
  const forgetWired = useWired({ acts: ['review_forget'] });
  if (!presence.mounted) return null;
  return (
    <span
      ref={presence.ref}
      className={`flex shrink-0 items-center whitespace-nowrap rounded-sm bg-raised font-mono text-body text-fg-muted ${phaseClass('fade', presence.phase, presence.instant)}`}
    >
      <button
        onClick={() => reopenParkedReview(item)}
        // a `work_file` chip has no reopen door (see reopenParkedReview) and
        // must not promise one on hover — its × is the whole of its use
        title={item.target.type === 'work_file'
          ? 'parked — nothing reopens this one, use its × to remove it'
          : `reopen — ${item.display}`}
        className="flex items-center gap-xs py-2xs pl-sm pr-xs transition hover:text-fg"
      >
        <span className="h-[5px] w-[5px] shrink-0 rounded-pill" style={{ background: 'var(--speaking)' }} />
        {item.display}
      </button>
      {forgetWired.wired && (
        <button
          type="button"
          aria-label={`remove ${item.display} from the scratchpad`}
          title="remove — it won't be parked any more"
          onClick={() => forgetParkedReview(item)}
          className="vori-tap-min shrink-0 py-2xs pl-2xs pr-sm text-fg-faint transition hover:text-fg"
        >
          <X size={ICON.micro} strokeWidth={1.5} />
        </button>
      )}
    </span>
  );
}

/** The chip row itself — reviews only, nothing else the attention queue
 *  carries, ever (reviewdefer §3). Reads the `review` slice's own
 *  `pending` field directly, never `attention.queue`/`stage.ts`. Exported
 *  for Home's shared overview/scratchpad header (HomeScreen.tsx); Work's
 *  `ScratchpadColumn` below has no such header to put it in — the user's
 *  correction scoped the chip row to Home, where the overview is what's
 *  usually on screen and a review-only column would otherwise never show. */
export function ReviewChipRow() {
  const pending = useReview((s) => s.data.pending) ?? [];
  if (pending.length === 0) return null;
  return (
    <>
      <div className="flex shrink-0 flex-wrap items-center gap-sm px-md py-sm">
        <span className="font-mono text-label uppercase text-fg-faint">not now</span>
        {pending.map((item) => <ReviewChip key={item.key} item={item} />)}
      </div>
      <Divider placement="row" />
    </>
  );
}

/** Desktop: a sheet (`Sheet`: its own surface, edge and elevation); the inner wrapper moves. */
export function ScratchpadColumn({ shell }: { shell: Shell }) {
  if (!shell.panel.mounted || !shell.isDesktop) return null;
  return (
    <Sheet level="sheet" className="relative min-h-0 min-w-0 overflow-hidden">
      <div
        ref={shell.panel.ref}
        className={phaseClass('panel', shell.panel.phase, shell.panel.instant)}
      >
        <div className="vori-panel-content">
          <CrossFade id={shell.occupantId} className="h-full" fadeIn={shell.animate}>
            <Scratchpad key={shell.occupantId} occupant={shell.occupant} onClose={shell.close} />
          </CrossFade>
        </div>
      </div>
    </Sheet>
  );
}

/** Home's phone pad, inline: ONE header — the collapse control, then whatever
 *  the occupant pushes (its title, ⓘ and controls) — and the pad under it. The
 *  owner-keyed slot is the desktop mark side's (HomeScreen's HomeMarkSide). */
function InlinePadBody({ shell }: { shell: Shell }) {
  const [header, setHeader] = useState<{ owner: string; node: ReactNode } | null>(null);
  const headerSlot = useCallback<HeaderSlot>((owner, node) => {
    setHeader((cur) => {
      if (node === null) return cur && cur.owner === owner ? null : cur;
      return { owner, node };
    });
  }, []);
  return (
    <>
      <PaneHeader>
        <IconButton variant="ghost" size="compact" label="collapse scratchpad"
                    onClick={() => { markUserGesture(); shell.setSheetCollapsed(true); }}>
          <ChevronDown aria-hidden size={ICON.control} strokeWidth={1.5} />
        </IconButton>
        {header?.node ?? null}
      </PaneHeader>
      <div className="vori-panel-content min-h-0 flex-1">
        <CrossFade id={shell.occupantId} className="h-full" fadeIn={shell.animate}>
          <Scratchpad key={shell.occupantId} occupant={shell.occupant} onClose={shell.close} headerSlot={headerSlot} />
        </CrossFade>
      </div>
    </>
  );
}

/** Phone: a sheet — 70% on Home, full height on a Work page (part 4).
 *  `inline` (mobile-view R2, Home's phone column only): the same handle
 *  and the same Scratchpad, in normal document flow — a section of the
 *  page the person scrolls to, not a layer over it. Work's full-height
 *  sheet is untouched by it. */
export function ScratchpadSheet({ shell, full, inline, label = 'conversation' }: {
  shell: Shell; full?: boolean; inline?: boolean; label?: string;
}) {
  if (shell.isDesktop) return null;
  if (inline) {
    return (
      <>
        {shell.sheet.mounted && (
          // the whole pane it is mounted in (mobile-view task 12: Home's
          // second swipe pane), the pad's content scrolling inside it; in
          // flow it fades rather than slides — the sheet's translate is a
          // layer's move, and this isn't a layer
          <div
            ref={shell.sheet.ref}
            className={`${phaseClass('fade', shell.sheet.phase, shell.sheet.instant)} flex h-full min-h-0 flex-col overflow-hidden`}
          >
            <InlinePadBody shell={shell} />
          </div>
        )}
        {shell.open && shell.sheetCollapsed && (
          <>
            <Divider placement="row" />
            <button
              onClick={() => { markUserGesture(); shell.setSheetCollapsed(false); }}
              className="w-full shrink-0 py-sm text-center font-mono text-label text-fg-muted"
            >
              ▴ scratchpad
            </button>
          </>
        )}
      </>
    );
  }
  return (
    <>
      {shell.sheet.mounted && (
        <div
          ref={shell.sheet.ref}
          className={`${phaseClass('sheet', shell.sheet.phase, shell.sheet.instant)} fixed inset-x-0 bottom-14 z-20 overflow-hidden rounded-t-md border-t border-edge bg-raised shadow-elev-overlay ${full ? '' : 'h-[70%]'}`}
          // `top-12` assumed a 48px top bar; the phone bar is 56px now,
          // taller still with a remote session's second row (TopBar.tsx
          // publishes the real number rather than a second hardcoded one)
          style={full ? { top: 'var(--phone-topbar-h, 56px)' } : undefined}
        >
          <button
            onClick={() => { markUserGesture(); shell.setSheetCollapsed(true); }}
            className="w-full py-2xs text-center font-mono text-label text-fg-faint"
          >
            ▾ {label}
          </button>
          <Divider placement="row" />
          <div className="vori-panel-content h-full pb-3xl">
            <CrossFade id={shell.occupantId} className="h-full" fadeIn={shell.animate}>
              <Scratchpad key={shell.occupantId} occupant={shell.occupant} onClose={shell.close} />
            </CrossFade>
          </div>
        </div>
      )}
      {shell.open && shell.sheetCollapsed && (
        <button
          onClick={() => { markUserGesture(); shell.setSheetCollapsed(false); }}
          className="fixed bottom-16 right-4 z-20 rounded-pill bg-raised px-md py-xs font-mono text-label text-fg-muted shadow-elev-overlay"
        >
          ▴ scratchpad
        </button>
      )}
    </>
  );
}
