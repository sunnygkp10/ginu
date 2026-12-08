import { pendingAct } from '../components/pendingAction';
import { PendingButton } from '../components/PendingButton';
/**
 * The scratchpad: one occupant at a time (scratchpad addendum §2). Tonight's
 * occupants, in priority order: an open review (review.active — Monaco over
 * the file payloads), else the agent panel `taskctl show` put up
 * (agents.scratchpad → summary + tail), matching vori/web/app.js.
 */

import { Check, Copy, Maximize2, Minimize2, Minus, Plus } from 'lucide-react';
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { connection } from '../connection/connection';
import { useIsDesktop } from '../app/useBreakpoint';
import { Button } from '../components/Button';
import { IconButton, GHOST, GHOST_COMPACT } from '../components/IconButton';
import { CloseButton, MOBILE_TAP_TARGET } from '../components/CloseButton';
import { NotWired } from '../components/NotWired';
import { Tooltip } from '../components/Tooltip';
import type { ScratchpadSlot } from 'vori-types';
import { AgentPanel } from '../screens/agents/AgentPanel';
import { InfoIcon } from '../infopanel/InfoIcon';
import { ValidationRefusal } from '../extensions/shared/ValidationRefusal';
import { useViewFacet } from '../app/viewReport';
import { phaseClass, useLeaving, usePresence } from '../app/motion';
import { openNearestDiagram, useDiagramStage } from './diagramStage';
import { FullScreenOverlay } from './FullScreenOverlay';
import { PadEngageContext, PadScope, PadThemeContext, usePadScopeSource } from './padEngage';
import { usePadSession } from './padSession';
import { type HeaderSlot, useHeaderSlot } from './headerSlot';
import { LightModeButton } from './LightModeButton';
import { markUserGesture, type Occupant } from './occupant';
import { ComponentRenderer, RenderSkeleton, rawSource } from './renderers';
import { useAgents, useReview, useSettings } from '../store/slices';
import { useView } from '../store/view';
import { useWired } from '../store/wired';
import { useDisplayActivity } from '../components/useDisplayActivity';
import { PaneHeader } from '../components/Header';
import { Divider } from '../components/Divider';
import { ICON } from '../components/icons'

const MonacoPane = lazy(() => import('../editor/MonacoPane'));
const MarkdownView = lazy(() => import('./MarkdownView'));

interface FileText {
  kind: string;
  text: string;
}

interface RewrittenSpan {
  path: string;
  start_line: number;
  end_line: number;
  at?: number;
  shownAt?: number;
}

/** Only a full document (not a diff blob) is ever real markdown source —
 *  a `diff` payload is unified-diff syntax with its own +/- grammar, and
 *  running that through a prose renderer would parse hunk headers as
 *  headings. So the toggle only ever appears for `kind === 'document'`. */
function isMarkdownPath(path: string): boolean {
  return /\.(md|markdown)$/i.test(path);
}

/** The Rendered/Raw toggle, factored out so the fullscreen door (padread,
 *  reused rather than forked below) can offer the same control instead of
 *  going quiet on mode-switching once the pane fills the window. */
function ModeToggle({ mode, hasAnchor, onSelect }: {
  mode: 'rendered' | 'raw'; hasAnchor: boolean; onSelect: (raw: boolean) => void;
}) {
  return (
    <span className="flex items-center gap-3xs rounded-sm bg-sunken p-3xs font-mono text-label">
      <button
        onClick={() => onSelect(false)}
        disabled={hasAnchor}
        aria-pressed={mode === 'rendered'}
        title={hasAnchor ? "a pointed-at span only shows in raw — it has no rendered line numbers" : undefined}
        className="rounded-sm px-sm py-3xs transition disabled:cursor-not-allowed disabled:opacity-50"
        style={{
          color: mode === 'rendered' ? 'var(--fg)' : 'var(--fg-faint)',
          background: mode === 'rendered' ? 'var(--accent-bg)' : 'transparent',
          boxShadow: mode === 'rendered' ? 'inset 0 -2px var(--accent)' : undefined,
        }}
      >
        Rendered
      </button>
      <button
        onClick={() => onSelect(true)}
        aria-pressed={mode === 'raw'}
        className="rounded-sm px-sm py-3xs transition"
        style={{
          color: mode === 'raw' ? 'var(--fg)' : 'var(--fg-faint)',
          background: mode === 'raw' ? 'var(--accent-bg)' : 'transparent',
          boxShadow: mode === 'raw' ? 'inset 0 -2px var(--accent)' : undefined,
        }}
      >
        Raw
      </button>
    </span>
  );
}

function ReviewPane({ headerSlot }: { headerSlot?: HeaderSlot }) {
  const review = useReview((s) => s.data);
  const theme = useView((s) => s.resolvedTheme);
  const wired = useWired({ acts: ['review_file', 'review_accept', 'review_abandon'] });
  const selectWired = useWired({ acts: ['review_select'] });
  // its own gate, not folded into `wired`: an older backend without
  // review_defer must not hide Accept/Abandon along with it.
  const deferWired = useWired({ acts: ['review_defer'] });
  const [texts, setTexts] = useState<Record<string, FileText>>({});
  const [tab, setTab] = useState<string>('');
  const [abandonArm, setAbandonArm] = useState(false);
  // agentedit/B4: a rejected accept (the edit fails the area's own
  // validation) must leave the review open with the reason visible and
  // the file untouched, never retype-it-from-scratch — the server side of
  // that is `ReviewManager.accept()` no longer clearing state on a
  // refusal; this is the surface for the reason it hands back. Cleared on
  // the next accept attempt and whenever a different review takes this
  // pane over (a fresh `id` — reopening the SAME agent after a fix is
  // still a fresh id, so a stale reason from the last attempt never
  // survives into it).
  const [acceptReason, setAcceptReason] = useState('');
  const [freshMarks, setFreshMarks] = useState<RewrittenSpan[]>([]);
  const seenRewrites = useRef(0);
  // rendered vs raw, per file within THIS review — a fresh review (new
  // occupant key, Scratchpad.tsx) always starts every markdown file
  // rendered again; nothing here survives a close/reopen on purpose, so
  // one raw excursion doesn't quietly become the default forever.
  const [rawByPath, setRawByPath] = useState<Record<string, boolean>>({});
  // the same reading controls ComponentPane's occupants already have
  // (padread) — zoom is local to this pane, reset by a fresh review the same
  // way rawByPath is; light is the pad's remembered mode.
  // expanded is the pad's, not this review's: a push remounts the pane
  // (padSession.ts) and must not throw the user out of full screen
  const expanded = usePadSession((s) => s.expanded);
  const setExpanded = usePadSession((s) => s.setExpanded);
  // the pane fading out during a swap is a ghost: no second overlay for it
  const leaving = useLeaving();
  const scope = usePadScopeSource();
  const light = scope !== undefined;
  const setLight = (fn: (v: boolean) => boolean) => useView.getState().set({ padLight: fn(useView.getState().padLight) });
  const [zoom, setZoom] = useState(1);
  // the phone sheet is the narrow case; the desktop pane never is — same
  // guard ComponentPane uses, so a mermaid fence inside a reviewed markdown
  // file gets the same phone treatment a pushed `diagram` gets
  const narrow = !matchMedia('(min-width: 768px)').matches;

  const files = (review.active.files ?? []) as Array<{ path: string; kind?: string } | string>;
  const paths = files.map((f) => (typeof f === 'string' ? f : f.path));
  const current = tab && paths.includes(tab) ? tab : paths[0] ?? '';
  const reviewId = String(review.active.id ?? '');

  // a fresh review taking over this pane starts with no stale reason from
  // whatever the last one ended with
  useEffect(() => {
    setAcceptReason('');
  }, [reviewId]);

  const fetchFile = (path: string) => {
    connection.act('review_file', { path }, (ok, _why, data) => {
      if (ok && data && typeof data === 'object') {
        const d = data as { path?: string; kind?: string; text?: string };
        setTexts((prev) => ({
          ...prev,
          [d.path ?? path]: { kind: d.kind ?? 'diff', text: d.text ?? '' },
        }));
      }
    });
  };

  useEffect(() => {
    if (!wired.wired) return;
    for (const path of paths) {
      if (!texts[path]) fetchFile(path);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paths.join('\n'), wired.wired]);

  // the rewritten-cue: vori rewrote an anchored span — refetch the file and
  // hold a fading mark on those lines (export: "rewritten · mark fades").
  // Marks are stamped on arrival and pruned by age, so no timer identity
  // games survive re-renders or replaced slice data.
  const rewritten = (review.active.rewritten ?? []) as RewrittenSpan[];
  useEffect(() => {
    if (rewritten.length <= seenRewrites.current) {
      seenRewrites.current = rewritten.length;
      return;
    }
    const fresh = rewritten.slice(seenRewrites.current);
    seenRewrites.current = rewritten.length;
    for (const span of new Set(fresh.map((f) => f.path))) fetchFile(span);
    const stamped = fresh.map((m) => ({ ...m, shownAt: Date.now() }));
    setFreshMarks((prev) => [...prev, ...stamped]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rewritten.length]);

  useEffect(() => {
    if (freshMarks.length === 0) return;
    const t = setInterval(() => {
      const cutoff = Date.now() - 4000;
      setFreshMarks((prev) => prev.filter((m) => (m.shownAt ?? 0) > cutoff));
    }, 500);
    return () => clearInterval(t);
  }, [freshMarks.length]);

  const file = texts[current];
  const selection = review.active.selection as
    | { path?: string; start_line?: number; end_line?: number }
    | undefined;
  const reveal =
    selection?.path === current && selection.start_line
      ? { start: selection.start_line, end: selection.end_line ?? selection.start_line }
      : null;
  const marks = freshMarks
    .filter((m) => m.path === current)
    .map((m) => ({ start: m.start_line, end: m.end_line }));
  useViewFacet('scratchpad', `review open: ${current || 'no file'}`);

  // Line-span selection only exists in the raw (Monaco) view — rendered
  // markdown has no line numbers to anchor to. So an active anchor (a
  // point the user's already made, or a fresh rewrite landing) always forces
  // raw, overriding whatever the toggle says. This used to also flip to
  // raw the instant a plain drag-selection landed inside the rendered
  // pane, on the theory that the drag was an attempt to point at a span —
  // but reading and highlighting prose IS the rendered view's whole job,
  // and it happens far more often than pointing at a line. Selecting text
  // to read it must never swap the document out from under the user; pointing
  // at a specific line for `review_select` is still one click away via
  // the Raw toggle itself.
  const canRender = isMarkdownPath(current) && file?.kind === 'document';
  const hasAnchor = Boolean(reveal) || marks.length > 0;
  const mode: 'rendered' | 'raw' = !canRender || hasAnchor || rawByPath[current]
    ? 'raw' : 'rendered';

  // The pane's content, built once so the fullscreen door below can reuse
  // it verbatim rather than re-describing it — the same approach
  // ComponentPane takes, with a second live copy mounted while expanded
  // rather than one node moved between two parents.
  // padread, review: the same scoping ComponentPane's content uses (PadScope,
  // padEngage.tsx) — on the actual scrolling box in the rendered branch, and
  // on Monaco's host in the raw branch, so its token-derived colours and
  // decoration classes sit inside the right `data-theme` scope.
  const body = file ? mode === 'rendered' ? (
    <Suspense fallback={<RenderSkeleton kind="markdown" />}>
      <PadScope className="h-full overflow-y-auto p-lg">
        {/* .vori-pad-zoom, not .doc-prose: this is the app's one prose
            renderer at the app's one body size (frontend-arch §5.5.1) — a
            bigger long-form base here would be exactly the per-surface
            override the type system forbids. Zoom rides the same
            --pad-zoom trick ComponentPane's markdown already uses, scoped
            to this subtree. */}
        <div className="vori-pad-zoom pad-doc" style={{ '--pad-zoom': zoom } as CSSProperties}>
          <div className="doc-measure">
            <MarkdownView text={file.text} narrow={narrow} reading />
          </div>
        </div>
      </PadScope>
    </Suspense>
  ) : (
    <Suspense fallback={<RenderSkeleton kind="code" />}>
      <PadScope className="h-full p-lg">
        <MonacoPane
          key={theme}
          text={file.text}
          language={file.kind === 'document' ? 'markdown' : 'diff'}
          reveal={reveal}
          marks={marks}
          zoom={zoom}
          onSelect={
            selectWired.wired
              ? (start, end) => connection.act('review_select', { path: current, start, end })
              : undefined
          }
        />
      </PadScope>
    </Suspense>
  ) : (
    <PadScope className="p-lg">
      <RenderSkeleton kind="code" />
    </PadScope>
  );

  // The header's CONTENT, not its own row: when a shared, persistently-
  // mounted header owns this (Home's overview/scratchpad slot via
  // `headerSlot`), these items become siblings of that header's own
  // flex row (alongside the review chips) — so the trailing `ml-auto`
  // group pushes against the FULL shared row, not just this fragment.
  // Wrapping this in its own bordered/padded div (as the standalone
  // case below still needs) would give it no free space of its own to
  // distribute, and the controls would bunch up on the left instead.
  const headerContent = (
    <>
      <span className="font-mono text-label uppercase text-fg-faint">review</span>
      <InfoIcon surface="scratchpad" />
      <span className="font-mono text-body text-fg">{current}</span>
      <span className="text-body text-fg-muted">
        diff vs {String(review.active.base_version ?? '')} · by{' '}
        <b>{String(review.active.agent ?? '')}</b>
      </span>
      {review.lease_paths.length > 0 && (
        <span className="font-mono text-body" style={{ color: 'var(--speaking)' }}>
          ◆ lease: review
        </span>
      )}
      {marks.length > 0 && (
        <span className="font-mono text-body" style={{ color: 'var(--speaking)' }}>
          rewritten · mark fades
        </span>
      )}
      {canRender && (
        <ModeToggle
          mode={mode}
          hasAnchor={hasAnchor}
          onSelect={(raw) => setRawByPath((prev) => ({ ...prev, [current]: raw }))}
        />
      )}
      <span className="ml-auto flex items-center gap-sm">
        <ZoomControls zoom={zoom} onZoom={setZoom} />
        <LightModeButton light={light} onToggle={() => setLight((v) => !v)} />
        <PadExpandButton expanded={expanded} isDiagram={false} onToggle={() => setExpanded((v) => !v)} />
        <Button
          variant="primary"
          size="compact"
          disabled={!wired.wired}
          onClick={() => pendingAct('review_accept', {}, (ok, why) => {
            setAcceptReason(ok ? '' : why);
          })}
        >
          Accept
        </Button>
        <Button
          variant="ghost"
          size="compact"
          disabled={!wired.wired}
          onClick={() => {
            if (!abandonArm) {
              setAbandonArm(true);
              setTimeout(() => setAbandonArm(false), 3000);
              return;
            }
            setAcceptReason('');
            return pendingAct('review_abandon', {});
          }}
          style={{ color: 'var(--error)', ...(abandonArm ? { background: 'color-mix(in srgb, var(--error) 12%, var(--bg))' } : null) }}
        >
          {abandonArm ? 'sure? Abandon' : 'Abandon'}
        </Button>
        <Button
          variant="ghost"
          size="compact"
          disabled={!deferWired.wired}
          onClick={() => pendingAct('review_defer', {})}
        >
          Not now
        </Button>
      </span>
    </>
  );
  const headerRow = (
    <PaneHeader>{headerContent}</PaneHeader>
  );

  // reviewdefer/homeheader: when a shared, persistently-mounted header
  // owns this row (Home's overview/scratchpad slot), push it up instead
  // of rendering it here — the header must never remount when the
  // occupant swaps underneath it.
  useHeaderSlot(headerSlot, wired.wired ? headerContent : null, [
    wired.wired, current, review.active.base_version, review.active.agent,
    review.lease_paths.length, marks.length, canRender, mode, hasAnchor, zoom, light, expanded,
    abandonArm, deferWired.wired,
  ]);

  if (!wired.wired) {
    return (
      <div className="flex h-full flex-col p-lg">
        <NotWired what="review (file payloads)" />
      </div>
    );
  }

  return (
    <PadThemeContext.Provider value={scope}>
    <div className="flex h-full flex-col">
      {!headerSlot && headerRow}
      {paths.length > 1 && (
        <div className="flex shrink-0 gap-2xs px-lg py-2xs">
          {paths.map((p) => (
            <button
              key={p}
              onClick={() => setTab(p)}
              className="rounded-sm px-sm py-3xs font-mono text-body transition"
              style={{
                color: p === current ? 'var(--fg)' : 'var(--fg-faint)',
                background: p === current ? 'var(--bg-raised)' : 'transparent',
              }}
            >
              {p.split('/').pop()}
            </button>
          ))}
        </div>
      )}
      {paths.length > 1 && <Divider placement="row" />}
      {acceptReason && (
        <div className="shrink-0 px-lg pt-sm">
          <ValidationRefusal message={acceptReason} />
        </div>
      )}
      <div className="min-h-0 flex-1">{body}</div>
      {expanded && !leaving && (
        <FullScreenOverlay
          title={current || 'review'}
          onClose={() => setExpanded(false)}
          controls={
            <>
              {canRender && (
                <ModeToggle
                  mode={mode}
                  hasAnchor={hasAnchor}
                  onSelect={(raw) => setRawByPath((prev) => ({ ...prev, [current]: raw }))}
                />
              )}
              <ZoomControls zoom={zoom} onZoom={setZoom} />
              <LightModeButton light={light} onToggle={() => setLight((v) => !v)} />
              <CloseButton
                onClose={() => setExpanded(false)}
                ariaLabel="exit full screen"
                size={ICON.inline}
                className="ml-2xs"
                desktopClassName={`${GHOST} rounded-sm p-xs`}
              />
            </>
          }
        >
          {body}
        </FullScreenOverlay>
      )}
    </div>
    </PadThemeContext.Provider>
  );
}

function AgentPane({ label, onClose, headerSlot }: {
  label: string; onClose: () => void; headerSlot?: HeaderSlot;
}) {
  const agents = useAgents((s) => s.data.agents);
  useViewFacet('scratchpad', `scratchpad: agent ${label}`);
  const ag = agents[label];
  // see ReviewPane's headerContent comment: the shared header (Home) needs
  // these as bare siblings of its own row, not wrapped in another one, or
  // `ml-auto` below has no free space of its own to push into.
  const headerContent = ag ? (
    <>
      <span className="font-mono text-label uppercase text-fg-faint">scratchpad</span>
      <InfoIcon surface="scratchpad" />
      {/* one line, the name only: the worktree path and base branch are the
          tooltip's, not a second wrapping line of the header */}
      <Tooltip content={`${ag.worktree_path} · base ${ag.base_branch}`}>
        <span className="min-w-0 truncate font-mono text-body text-fg">agent · {label}</span>
      </Tooltip>
      {/* shrink-0: a long worktree path used to squeeze this out of the
          sheet's overflow-hidden edge on a phone */}
      <span className="ml-auto shrink-0"><CloseScratchpadButton onClose={onClose} /></span>
    </>
  ) : null;
  const headerRow = headerContent && (
    <PaneHeader>{headerContent}</PaneHeader>
  );
  useHeaderSlot(headerSlot, headerContent,
    [label, ag?.worktree_path, ag?.base_branch, Boolean(ag)]);
  if (!ag) return null;
  return (
    <div className="flex h-full flex-col">
      {!headerSlot && headerRow}
      {/* the same panel the agents screen's card renders (AgentPanel) */}
      <AgentPanel rec={ag} />
    </div>
  );
}

/** Copy the RAW source (decided: never the rendered text — raw markdown,
 *  raw mermaid, code verbatim; one button, one behaviour). Confirmation
 *  is a brief state change on the button itself, never a toast. Lives in
 *  the pane's fixed header, never over the content.
 *  Icon-only on a phone (scratchpad close-button audit): the
 *  word "copy" was eating header width a phone doesn't have, and a copy
 *  icon needs no label to be understood. The mobile box reuses
 *  `CloseButton`'s own 44×44 tap-target sizing verbatim (`MOBILE_TAP_TARGET`)
 *  rather than a second hand-rolled touch size — one standard for every
 *  icon-only control at this width. Desktop keeps its text label
 *  unchanged; the `Tooltip` only carries content on the icon-only (mobile)
 *  render, since a visible label needs no tooltip repeating it. */
function CopyRawButton({ obj }: { obj: NonNullable<ScratchpadSlot['component']> }) {
  const [copied, setCopied] = useState(false);
  const isDesktop = useIsDesktop();
  const label = copied ? 'copied' : 'copy the raw source';
  const doCopy = async () => {
    try {
      await navigator.clipboard.writeText(rawSource(obj));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard refused (permissions) — the button just stays put */
    }
  };
  return (
    <Tooltip content={isDesktop ? undefined : label}>
      <PendingButton
        aria-label={label}
        onClick={doCopy}
        className={
          isDesktop
            ? `${GHOST} ${GHOST_COMPACT} flex items-center gap-xs rounded-sm px-xs font-mono text-label`
            : MOBILE_TAP_TARGET
        }
        data-ok={copied ? '' : undefined}
        style={copied && !isDesktop ? { color: 'var(--ok)' } : undefined}
      >
        {copied ? <Check size={isDesktop ? 13 : 18} strokeWidth={1.5} /> : <Copy size={isDesktop ? 13 : 18} strokeWidth={1.5} />}
        {isDesktop && (copied ? 'copied' : 'copy')}
      </PendingButton>
    </Tooltip>
  );
}

function CloseScratchpadButton({ onClose }: { onClose: () => void }) {
  return <CloseButton onClose={onClose} ariaLabel="close the scratchpad" desktopClassName={`${GHOST} ${GHOST_COMPACT} flex items-center justify-center rounded-sm px-xs`} />;
}

/** The stale-content countdown (padclose §2): idle since the last time
 *  anyone touched THIS panel — talking to vori doesn't count, conversation
 *  is continuous and would otherwise mean it never closes — shows this
 *  next to the × instead of closing outright. Ordinary interaction with
 *  the pad (scrolling, zooming, the reading controls) cancels it back to
 *  idle the same as always, but `keep open` is not that: it's a latch, not
 *  a snooze — press it once and auto-close is done for this pushed content
 *  for good, no more banner until the next push. Its own mount/unmount
 *  rides the app's fade tokens (`--dur-enter` in, `--dur-exit` out) so it
 *  never just pops — same rule the panel's own close uses, one level down. */
function CloseCountdown({ open, seconds, onKeepOpen }: {
  open: boolean; seconds: number; onKeepOpen: () => void;
}) {
  const presence = usePresence(open, true);
  if (!presence.mounted) return null;
  return (
    <span
      ref={presence.ref}
      role="status"
      aria-live="polite"
      className={`${phaseClass('fade', presence.phase, presence.instant)} flex items-center gap-xs rounded-sm px-sm py-2xs font-mono text-label`}
      style={{ color: 'var(--speaking)', background: 'color-mix(in srgb, var(--speaking) 12%, transparent)' }}
    >
      closing in {seconds}s
      <button
        aria-label="keep the scratchpad open — stops it asking again for this content"
        onClick={onKeepOpen}
        className="rounded-sm px-xs py-3xs font-mono text-label transition hover:bg-hover"
        style={{ color: 'var(--speaking)' }}
      >
        keep open
      </button>
    </span>
  );
}

/** How long the pad sits idle before that countdown appears: a floor, plus
 *  an increment for how much there is to read (the raw source's length —
 *  the same measure `copy` already uses, so a diagram's size counts too,
 *  not just prose), capped so nothing defers forever. Constants come from
 *  the server (vori/config.py's SCRATCHPAD_IDLE_* — the settings slice's
 *  seed) so the balance is tunable without a rebuild. */
function scratchpadIdleMs(chars: number, t: {
  idle_floor_s: number; idle_per_chars: number; idle_per_chars_s: number; idle_ceiling_s: number;
}): number {
  const bonus = Math.floor(chars / Math.max(1, t.idle_per_chars)) * t.idle_per_chars_s;
  return Math.min(t.idle_ceiling_s, t.idle_floor_s + bonus) * 1000;
}

/** The idle → countdown → close state machine itself — armed only when
 *  `timing.autoclose` is on (SCRATCHPAD_AUTOCLOSE, off by default). An old
 *  backend
 *  that predates the flag won't send it at all, and a missing flag must
 *  read as off, never as a crash — hence `?? false` rather than a bare
 *  `timing.autoclose` read. When it's off, no timer is ever armed and
 *  `countdown` just stays null, so the banner never appears; explicit
 *  close and a fresh push (which remounts `ComponentPane` under a new
 *  key already, the panel's own CrossFade) both still work exactly as
 *  before, neither one runs through this hook.
 *
 *  One arm per mount. `interact` (every panel interaction: scroll, zoom,
 *  the reading controls, selecting text, the pointer merely moving over
 *  the pad) cancels whatever's running and starts the idle clock over —
 *  unless `keepOpen` (the countdown's own button) has already latched
 *  this mount closed for good, in which case `interact` is a no-op. The
 *  latch lives in a ref, not a store: it is per-occupant by construction,
 *  because a new push is a new mount. */
function useScratchpadAutoClose(
  chars: number,
  timing: { idle_floor_s: number; idle_per_chars: number; idle_per_chars_s: number;
            idle_ceiling_s: number; countdown_s: number; autoclose?: boolean },
  onClose: () => void,
) {
  const [countdown, setCountdown] = useState<number | null>(null);
  const idleTimer = useRef<number | undefined>(undefined);
  const tickTimer = useRef<number | undefined>(undefined);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const timingRef = useRef(timing);
  timingRef.current = timing;
  const charsRef = useRef(chars);
  charsRef.current = chars;
  const latchedRef = useRef(false);
  const lastPointerResetRef = useRef(0);
  const activity = useDisplayActivity();
  const isSpeaking = activity === 'speaking';

  const armIdleTimer = useCallback(() => {
    if (!(timingRef.current.autoclose ?? false) || latchedRef.current) return;
    idleTimer.current = window.setTimeout(() => {
      let left = timingRef.current.countdown_s;
      setCountdown(left);
      tickTimer.current = window.setInterval(() => {
        left -= 1;
        if (left <= 0) {
          window.clearInterval(tickTimer.current);
          // the standing-down close still earns the panel's own exit
          // motion (motion rule 4) — nothing about it should read as abrupt
          markUserGesture();
          onCloseRef.current();
          return;
        }
        setCountdown(left);
      }, 1000);
    }, scratchpadIdleMs(charsRef.current, timingRef.current));
  }, []);

  // deliberate engagement (full screen, zoom, scroll, selecting): unlike
  // `interact` this is a pin — it cancels the running timers AND latches,
  // so nothing re-arms for this render. Same latch as keepOpen, reached by
  // reading rather than by pressing the banner's button.
  const engage = useCallback(() => {
    latchedRef.current = true;
    window.clearTimeout(idleTimer.current);
    window.clearInterval(tickTimer.current);
    idleTimer.current = undefined;
    tickTimer.current = undefined;
    setCountdown(null);
  }, []);

  const interact = useCallback(() => {
    if (latchedRef.current) return;
    window.clearTimeout(idleTimer.current);
    window.clearInterval(tickTimer.current);
    setCountdown(null);
    if (isSpeaking) return;
    armIdleTimer();
  }, [isSpeaking, armIdleTimer]);

  // the countdown's own control: a latch, not a snooze. Press it once and
  // this mount never arms the idle clock again — no delayed countdown, no
  // second banner — until a new push remounts under a new key.
  const keepOpen = useCallback(() => {
    latchedRef.current = true;
    window.clearTimeout(idleTimer.current);
    window.clearInterval(tickTimer.current);
    setCountdown(null);
  }, []);

  // moving the pointer across the pad while reading it is interaction too
  // (padclose) — but a raw pointermove fires on every pixel, so this is a
  // leading-edge throttle: one `interact()` call per second at most,
  // tracked in a ref rather than state so the throttle itself never
  // triggers a render.
  const onPointerMove = useCallback(() => {
    const now = Date.now();
    if (now - lastPointerResetRef.current < 1000) return;
    lastPointerResetRef.current = now;
    interact();
  }, [interact]);

  useEffect(() => {
    interact();
    return () => {
      window.clearTimeout(idleTimer.current);
      window.clearInterval(tickTimer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // when speech stops, start the idle timer if not already running
  useEffect(() => {
    if (isSpeaking) {
      window.clearTimeout(idleTimer.current);
      window.clearInterval(tickTimer.current);
      setCountdown(null);
    } else if (!latchedRef.current && !idleTimer.current && !tickTimer.current && (timingRef.current.autoclose ?? false)) {
      armIdleTimer();
    }
  }, [isSpeaking, armIdleTimer]);

  return { countdown, interact, engage, keepOpen, onPointerMove };
}

/** Expand the WHOLE pad to fill the window, not just a staged diagram —
 *  same door as `FullScreenButton` above, reused rather than duplicated
 *  (FullScreenOverlay.tsx). Plain component state, unlike the diagram's
 *  store: there is exactly one of these per pane and the button lives in
 *  the same component as the content it expands, so there is no
 *  cross-component ownership problem to arbitrate. */
function PadExpandButton({ expanded, isDiagram, onToggle, onOpenDiagram }: { expanded: boolean; isDiagram: boolean; onToggle: () => void; onOpenDiagram?: () => void }) {
  const staged = useDiagramStage((s) => s.svg !== null);
  const setOpen = useDiagramStage((s) => s.setOpen);
  // A pushed diagram has no document to expand: this one door opens the
  // zoom/pan diagram viewer instead (the old separate "diagram" button and
  // the card's "expand" chip are gone). Any other content expands the pad.
  const toDiagram = isDiagram && staged && !expanded;
  return (
    <IconButton
      size="compact"
      variant="ghost"
      tooltip={false}
      label={toDiagram ? 'open the diagram full screen' : expanded ? 'exit full screen' : 'expand the scratchpad full screen'}
      aria-pressed={toDiagram ? undefined : expanded}
      onClick={toDiagram ? () => { onOpenDiagram?.(); if (!openNearestDiagram()) setOpen(true); } : onToggle}
    >
      {expanded ? <Minimize2 size={ICON.inline} strokeWidth={1.5} /> : <Maximize2 size={ICON.inline} strokeWidth={1.5} />}
    </IconButton>
  );
}

const PAD_ZOOM_STEP = 1.125; // the type ramp's own ratio — a zoom step is one rung of the scale
const PAD_ZOOM_MIN = 0.75;
const PAD_ZOOM_MAX = 1.75;
const clampPadZoom = (n: number) => Math.min(PAD_ZOOM_MAX, Math.max(PAD_ZOOM_MIN, n));

/** Resizes the pad's own text via `--pad-zoom` (index.css's `.vori-pad-zoom`
 *  re-derives the six `--fs-*` roles off it, the same trick `.doc-prose`
 *  uses for its larger base) — never a hardcoded font size, and never the
 *  global `--type-scale` a future app-wide zoom preference will own. Same
 *  minus / percentage / plus shape as the diagram viewer's own zoom row. */
/** Hairline between header button groups: half the header tall, centred,
 *  never touching the borders. Desktop only; the phone sheet wraps. */
function PadSep() {
  return <Divider placement="bar" className="!hidden md:!block" />;
}

function ZoomControls({ zoom, onZoom }: { zoom: number; onZoom: (zoom: number) => void }) {
  return (
    <span className="flex items-center gap-3xs">
      <IconButton
        size="compact"
        variant="ghost"
        tooltip={false}
        label="zoom out"
        onClick={() => onZoom(clampPadZoom(zoom / PAD_ZOOM_STEP))}
        disabled={zoom <= PAD_ZOOM_MIN}
      >
        <Minus size={ICON.inline} strokeWidth={1.5} />
      </IconButton>
      <IconButton
        size="compact"
        variant="ghost"
        tooltip={false}
        label="reset zoom"
        onClick={() => onZoom(1)}
        className="w-11 font-mono !text-label"
      >
        {Math.round(zoom * 100)}%
      </IconButton>
      <IconButton
        size="compact"
        variant="ghost"
        tooltip={false}
        label="zoom in"
        onClick={() => onZoom(clampPadZoom(zoom * PAD_ZOOM_STEP))}
        disabled={zoom >= PAD_ZOOM_MAX}
      >
        <Plus size={ICON.inline} strokeWidth={1.5} />
      </IconButton>
    </span>
  );
}

function ComponentPane({ obj, onClose, headerSlot, live }: {
  obj: NonNullable<ScratchpadSlot['component']>; onClose: () => void;
  live?: boolean;
  headerSlot?: HeaderSlot;
}) {
  // the phone sheet is the narrow case; the desktop pane never is
  const narrow = !matchMedia('(min-width: 768px)').matches;
  // what the pad is showing, named the way the user would say it out loud
  useViewFacet('scratchpad', `scratchpad: ${String(obj.type)}${obj.title ? ` "${String(obj.title)}"` : ''}`);

  // the three reading controls (padread): zoom is local to this pane and
  // resets on the next push like the diagram viewer's own zoom does; light is
  // the user's choice of reading mode and outlives a push (a push remounts
  // this pane) and a reload, so it lives in the view store; expanded outlives
  // a push too but not a close or a reload, so it lives in padSession.ts
  const expanded = usePadSession((s) => s.expanded);
  const setExpanded = usePadSession((s) => s.setExpanded);
  const leaving = useLeaving();
  const scope = usePadScopeSource();
  const light = scope !== undefined;
  const setLight = (fn: (v: boolean) => boolean) => useView.getState().set({ padLight: fn(useView.getState().padLight) });
  const [zoom, setZoom] = useState(1);

  // padclose §2: idle-close, sized to how much there is here — `rawSource`
  // is stable for the life of this mount (a new push remounts under a new
  // key), so this only ever computes once per occupant.
  const chars = useMemo(() => rawSource(obj).length, [obj]);
  const timing = useSettings((s) => s.data.scratchpad);
  const { countdown, engage, keepOpen, onPointerMove } = useScratchpadAutoClose(chars, timing, onClose);

  // every mounted copy of `content` below registers itself here (there can
  // be two live at once — the inline pane and the full-screen overlay both
  // render it while `expanded`) so a selection anywhere inside either one
  // counts as reading it, not just scrolling or the buttons
  const contentNodes = useRef<HTMLElement[]>([]);
  const trackContent = useCallback((node: HTMLElement | null) => {
    if (node) contentNodes.current.push(node);
  }, []);
  useEffect(() => {
    const onSelectionChange = () => {
      const sel = document.getSelection();
      const anchor = sel && !sel.isCollapsed ? sel.anchorNode : null;
      if (anchor && contentNodes.current.some((n) => n.isConnected && n.contains(anchor))) {
        engage();
      }
    };
    document.addEventListener('selectionchange', onSelectionChange);
    return () => document.removeEventListener('selectionchange', onSelectionChange);
  }, [engage]);

  // the light theme scope lives on the actual scrolling box below (the
  // inline pane's overflow-y-auto div, or FullScreenOverlay's own scroller
  // when expanded) — never here. A box only paints its background across
  // its own scrollport, not past its height, so putting the scope on this
  // plain h-full div left everything past one screenful of content
  // unpainted: token-correct dark ink over whatever sat behind it, and any
  // descendant with its own bg-raised/bg-sunken sitting alone as a lit
  // patch on that unpainted ground. The scrolling box's background instead
  // repaints its full scrollport at every scroll offset, so light mode
  // covers the whole document (padlight).
  const content = (
    <div ref={trackContent} className="h-full p-lg">
      <div className="vori-pad-zoom" style={{ '--pad-zoom': zoom } as CSSProperties}>
        <ComponentRenderer obj={obj} narrow={narrow} live={live} />
      </div>
    </div>
  );

  // see ReviewPane's headerContent comment: the shared header (Home) needs
  // these as bare siblings of its own row, not wrapped in another one, or
  // `ml-auto` below has no free space of its own to push into.
  const headerContent = (
    <>
      {/* The type and the title used to sit here and both were noise. The
          type is an implementation detail — the render already shows what
          it is, and nobody reading a table needs to be told it is a table.
          The title is the content's own job: a markdown push carries its
          heading, a code push prints its filename. Repeating either in the
          chrome made the header the loudest thing on a panel whose whole
          point is the content. */}
      <span className="font-mono text-label uppercase text-fg-faint">scratchpad</span>
      <InfoIcon surface="scratchpad" />
      {/* flex-wrap + justify-end (scratchpad close-button audit): a narrow
      {/  phone sheet can't fit this whole cluster on
          one line next to the label, and the row it sits in is inside an
          `overflow-hidden` sheet — anything that spilled past the edge
          used to be silently clipped rather than scrolled to, which is how
          the close button ended up permanently off-screen on a portrait
          phone. Wrapping drops the cluster to its own right-aligned line
          instead of past the viewport edge. */}
      <span className="ml-auto flex flex-wrap items-center justify-end gap-sm">
        <ZoomControls zoom={zoom} onZoom={(z) => { engage(); setZoom(z); }} />
        <PadSep />
        <LightModeButton light={light} onToggle={() => { engage(); setLight((v) => !v); }} />
        <PadSep />
        <PadExpandButton expanded={expanded} isDiagram={obj.type === 'diagram'} onOpenDiagram={engage} onToggle={() => { engage(); setExpanded((v) => !v); }} />
        <PadSep />
        <CopyRawButton obj={obj} />
        <PadSep />
        <CloseCountdown open={countdown !== null} seconds={countdown ?? 0} onKeepOpen={keepOpen} />
        <CloseScratchpadButton onClose={onClose} />
      </span>
    </>
  );
  const headerRow = (
    <PaneHeader>{headerContent}</PaneHeader>
  );
  useHeaderSlot(headerSlot, headerContent, [obj, light, expanded, zoom, countdown]);

  return (
    <PadEngageContext.Provider value={engage}>
    <PadThemeContext.Provider value={scope}>
    <div className="flex h-full flex-col">
      {!headerSlot && headerRow}
      <PadScope className="min-h-0 flex-1 overflow-y-auto" onScroll={engage} onPointerMove={onPointerMove}>
        {content}
      </PadScope>
      {expanded && !leaving && (
        <FullScreenOverlay
          title="scratchpad"
          onScroll={engage}
          onPointerMove={onPointerMove}
          onClose={() => { engage(); setExpanded(false); }}
          controls={
            <>
              <ZoomControls zoom={zoom} onZoom={(z) => { engage(); setZoom(z); }} />
              <LightModeButton light={light} onToggle={() => { engage(); setLight((v) => !v); }} />
              <CopyRawButton obj={obj} />
              <CloseCountdown open={countdown !== null} seconds={countdown ?? 0} onKeepOpen={keepOpen} />
              <CloseButton
                onClose={() => { engage(); setExpanded(false); }}
                ariaLabel="exit full screen"
                size={ICON.inline}
                className="ml-2xs"
                desktopClassName={`${GHOST} rounded-sm p-xs`}
              />
            </>
          }
        >
          {content}
        </FullScreenOverlay>
      )}
    </div>
    </PadThemeContext.Provider>
    </PadEngageContext.Provider>
  );
}

/** The remote pairing card (voice `remote open <duration>` going WAITING):
 *  the same QR + passcode Connections.tsx shows, pushed here too because
 *  that's where the user's actually looking when the user asks for it out loud. The
 *  card's own data comes straight from `useLive`'s `pairing` (occupant.ts)
 *  — a STREAM value the session re-sends every tick and never persists —
 *  so there is nothing to close: it is already gone, on its own, the tick
 *  after the phone connects or the unclaimed window times out (decision
 *  0026, ruling 3 — pairing is live-only, and this matches that vanish
 *  exactly rather than adding a dismiss that could outlive it). */
function PairingPane({ url, passcode, headerSlot }: {
  url: string; passcode: string; headerSlot?: HeaderSlot;
}) {
  // the phone sheet is the narrow case; the desktop pane never is — same
  // guard ComponentPane uses below, and the reason the qr grid itself
  // never lands on a phone-width client (mobile-component-fit.md: a
  // cropped grid is unscannable, and the phone IS the other end of the
  // pairing anyway, so there's nothing here for it to scan). `narrow`
  // skips the renderer call entirely rather than passing it a `narrow`
  // flag: `ComponentRenderer`'s own fallback for an unfit `qr` is a raw
  // JSON dump (the pairing URL as plain text), which is a fine
  // degradation for an ordinary component but pointless and untidy for
  // a credential nobody at this width has any use for.
  const narrow = !matchMedia('(min-width: 768px)').matches;
  useViewFacet('scratchpad', 'scratchpad: remote pairing');
  // see ReviewPane's headerContent comment: the shared header (Home) needs
  // these as bare siblings of its own row, not wrapped in another one.
  const headerContent = (
    <>
      <span className="font-mono text-label uppercase text-fg-faint">scratchpad</span>
      <InfoIcon surface="scratchpad" />
      <span className="font-mono text-body text-fg">pair a phone</span>
    </>
  );
  const headerRow = (
    <PaneHeader>{headerContent}</PaneHeader>
  );
  useHeaderSlot(headerSlot, headerContent, []);
  return (
    <div className="flex h-full flex-col">
      {!headerSlot && headerRow}
      <PadScope className="flex min-h-0 flex-1 flex-col items-start gap-sm overflow-y-auto p-lg">
        {narrow ? (
          <span className="text-body text-fg-muted">
            open this on a wider screen to see the QR — a phone is already the other end of the pairing.
          </span>
        ) : (
          <ComponentRenderer obj={{ type: 'qr', url }} />
        )}
        <span className="font-mono text-body" style={{ color: 'var(--listening)' }}>
          passcode {passcode}
        </span>
        <span className="text-label text-fg-faint">
          scan with the phone camera — vanishes on connect or timeout
        </span>
      </PadScope>
    </div>
  );
}

export function Scratchpad({ occupant, onClose, headerSlot }: {
  occupant: Occupant; onClose: () => void;
  /** homeheader: when given, each pane pushes its title/controls here
   *  instead of rendering its own header row — Home's persistent,
   *  mounted-once header for the overview/scratchpad slot. Omitted by
   *  every other caller (Work), which keeps each pane's own inline
   *  header exactly as before. */
  headerSlot?: HeaderSlot;
}) {
  // one occupant at a time, in priority order: a review still wins; then
  // whatever component is current (server push or stub re-push, newest
  // wins); then the agent panel `show` put up (occupant.ts). The shell
  // hands both the occupant AND the close handler in — this component
  // reaches for no store of its own, so it renders identically for
  // Home's global pad and Work's local one (occupant.ts's ScratchpadOwner
  // split).
  if (occupant?.kind === 'review') return <ReviewPane headerSlot={headerSlot} />;
  if (occupant?.kind === 'pairing') {
    return <PairingPane url={occupant.url} passcode={occupant.passcode} headerSlot={headerSlot} />;
  }
  if (occupant?.kind === 'component') {
    return <ComponentPane obj={occupant.obj} onClose={onClose} headerSlot={headerSlot} live={occupant.live} />;
  }
  if (occupant?.kind === 'agent') {
    return <AgentPane label={occupant.label} onClose={onClose} headerSlot={headerSlot} />;
  }
  return null;
}
