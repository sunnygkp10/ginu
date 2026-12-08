import { PendingButton } from '../../components/PendingButton';
import { pendingAct } from '../../components/pendingAction';
/**
 * Home (home brief 10r): two states, one motion.
 *
 * STATE 1, landing — the session has not started; the page is centred
 * and silent, the written greeting painted from disk, three doors into
 * one session (Start, a typed send, the wake word). STATE 2, the living
 * session — the conversation on the left, the living mark on the right:
 * the orbital instrument fed by the same slice the task board reads, or
 * the rack behind a flag. The one expressive motion sits between them:
 * on the first door the mark travels centre → right over --dur-arrive
 * (a named exception, once per session) and the conversation opens into
 * the vacated space on the same beat. It never re-centres. Panels open
 * OVER the mark side — the scratchpad's shell replaces the instrument
 * entirely and it returns on close with changes applied — never by
 * moving the conversation.
 *
 * The scratchpad's shell (the raised column, the phone sheet, the
 * presence and animate rules) lives in scratchpad/panel.tsx and is the
 * SAME shell the Work pages host — one shell, but each screen hands it
 * its own occupant store: Home's is the global one (useGlobalScratchpadOwner),
 * so it's the only screen where content persists across navigation.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useAction } from '../../keys/useAction';
import type { ReactNode, RefObject } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useIsDesktop } from '../../app/useBreakpoint';
import { CrossFade, transitionMs } from '../../app/motion';
import { inDesktopShell, tauriCore, useAttachedExternal } from '../../app/desktop';
import { useEngineHealth } from '../../app/health';
import { NoticeBanner } from '../../attention/NoticeBanner';
import { Button } from '../../components/Button';
import { PaneHeader } from '../../components/Header';
import { Sheet } from '../../components/Sheet';
import { Divider } from '../../components/Divider';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useResizableBoundary } from '../../components/ResizableBoundary';
import { FindBar, FindButton } from '../../find/FindBar';
import { useFindPanel } from '../../find/useFindPanel';
import { FirstRunOffer } from '../../tours/EntryPoints';
import { useSearchLanding } from '../../search/landing';
import { Conversation } from './Conversation';
import { MachineFeed } from './MachineFeed';
import type { MachineFeedData, MachineLine } from './MachineFeed';
import { DetailPopup } from '../tasks/TasksScreen';
import { Landing } from './Landing';
import { OwnerNotice } from '../settings/OwnerDetection';
import { InputRow } from '../../components/InputRow';
import { PermissionCard } from '../../components/AttentionCard';
import { NotWired } from '../../components/NotWired';
import { Orbital, Rack } from '../../components/Orbital';
import { IncognitoBanner, IncognitoMark } from '../../components/Incognito';
import { PaneSwipe } from '../../components/PaneSwipe';
import { Vitals } from '../../components/Vitals';
import { ReviewChipRow, ScratchpadSheet, useScratchpadPanel } from '../../scratchpad/panel';
import { Scratchpad } from '../../scratchpad/Scratchpad';
import type { HeaderSlot } from '../../scratchpad/headerSlot';
import { useGlobalScratchpadOwner } from '../../scratchpad/occupant';
import { useAgents, useAgentsLive, useConversation, useIde, useMachineChannel, usePermissions, useSession, useProjects, useReceived, useStreams } from '../../store/slices';
import { useFocusedRecord } from '../../store/focused';
import { useAgentRecord } from '../../store/useAgentRecord';
import { TaskFetchStatus, useCloseUnknownTask } from '../../components/TaskFetchStatus';
import type { AgentRecord } from 'vori-types';
import { useOverlay } from '../../store/overlays';
import { useView } from '../../store/view';
import { useWired } from '../../store/wired';

/** The owned-work register above the orbital/rack (register task): one row
 *  per OWNED stream, showing done/remaining counts for projects. Parked is
 *  backlog — one quiet "N parked" line opens it. Done rows never render
 *  here at all; rows sort by name.
 *
 *  A closed stream keeps its file and its slug on purpose (0035) — a
 *  judgement call that turns out wrong has to stay visible and reversible
 *  in `work stream own`. That is a reason to keep the record, never a
 *  reason to keep SHOWING it here: this block's job is live focus, not
 *  history, and a `done` row printed forever would take over the overview. */

/** Bounded so however many streams exist, the dot grid below keeps its
 *  space — 12rem is about
 *  five rows plus the fold header, enough to see a normal day's owned work
 *  at a glance without it ever reading as the dominant surface. */
const REGISTER_MAX_HEIGHT = '12rem';

function StreamsRegisterPane({ streams, collapsed, onToggle }: {
  streams: any[];
  collapsed: boolean;
  onToggle: () => void;
}) {
  const removeWired = useWired({ acts: ['stream_done'] }).wired;
  const byName = (x: any, y: any) => String(x.name ?? '').localeCompare(String(y.name ?? ''));
  const owned = (streams ?? []).filter((x) => x.state === 'owned').sort(byName);
  const parked = (streams ?? []).filter((x) => x.state === 'parked').sort(byName);
  // Parked is backlog, not live work: it stays out of the headline count and
  // the row list, behind one quiet line that opens on click.
  const [parkedOpen, setParkedOpen] = useState(false);

  const renderRow = (stream: any) => {
    const href = stream.kind === 'project' && stream.project
      ? `/work/projects/${stream.project}`
      : `/tasks?stream=${stream.slug}`;
    const isParked = stream.state === 'parked';

    return (
      <div key={stream.slug} className="flex min-w-0 items-center gap-2xs">
        <a
          href={href}
          className={`flex min-w-0 flex-1 items-center gap-md rounded-sm px-sm py-xs text-body transition hover:bg-raised ${isParked ? 'opacity-55' : ''}`}
        >
          <span className="min-w-0 flex-1 truncate font-mono text-fg">
            {stream.name}
          </span>
          {stream.kind === 'project' && stream.done !== null && stream.remaining !== null && (
            <span className="shrink-0 whitespace-nowrap font-mono text-label text-fg-muted">
              {stream.done}/{stream.done + stream.remaining}
            </span>
          )}
          <span className="shrink-0 whitespace-nowrap font-mono text-label text-fg-faint">
            {isParked ? 'parked' : 'owned'}
          </span>
        </a>
        {removeWired && (
          <PendingButton
            type="button"
            aria-label={`remove ${stream.name} from the register`}
            onClick={() => pendingAct('stream_done', { name: stream.slug })}
            className="shrink-0 rounded-sm px-sm py-xs font-mono text-label text-fg-faint transition hover:bg-raised hover:text-fg"
          >
            ×
          </PendingButton>
        )}
      </div>
    );
  };

  const paneRef = useRef<HTMLDivElement>(null);
  // `'auto'` in both states: the content decides, bounded by the pane's
  // own max-height. Collapsed that is the fold header alone; open it is
  // the rows, up to 12rem. The collapsed state used to clamp max-height
  // to 2.25rem, which never once bound — the header is 26px and the
  // clamp was 36px, measured — so nothing is lost by dropping it, and
  // `usePaneFold` gets one honest height source instead of two.
  const { capture: captureFold, folding } = usePaneFold(paneRef, collapsed, 'auto');
  const handleToggle = () => {
    captureFold();
    onToggle();
  };
  const showList = !collapsed || folding;

  if (owned.length === 0 && parked.length === 0) return null;

  return (
    <div
      ref={paneRef}
      className="flex min-h-0 shrink-0 flex-col overflow-hidden"
      style={{ maxHeight: REGISTER_MAX_HEIGHT }}
    >
      <button
        type="button"
        onClick={handleToggle}
        aria-expanded={!collapsed}
        className="w-full shrink-0 py-2xs text-center font-mono text-label text-fg-faint"
      >
        {collapsed ? `▾ streams · ${owned.length}` : '▴ streams'}
      </button>
      <Divider placement="row" />
      {showList && (
        <div className="vori-bounce min-h-0 flex-1 overflow-y-auto px-2xl py-sm">
          <div className="flex min-w-0 flex-col gap-2xs">
            {owned.map(renderRow)}
            {parked.length > 0 && (
              <>
                <button
                  type="button"
                  onClick={() => setParkedOpen((o) => !o)}
                  aria-expanded={parkedOpen}
                  className="self-start rounded-sm px-sm py-2xs font-mono text-label text-fg-faint transition hover:bg-raised hover:text-fg"
                >
                  {parkedOpen ? '▴' : '▾'} {parked.length} parked
                </button>
                {parkedOpen && parked.map(renderRow)}
              </>
            )}
          </div>
        </div>
      )}
      <Divider placement="row" />
    </div>
  );
}

/** §2.3's "Turn on voice": shown only when this shell owns a headless
 *  child (`inDesktopShell()`, and not `attached_external` — a terminal
 *  session's `VORI_LOCAL_AUDIO=0` is someone's own declaration) and
 *  `/health` reports `local_audio === false` *strictly* — `undefined` (an
 *  old engine with no `/health`, or one still on its first poll) and `true`
 *  both render nothing, matching the "frontend tolerates an old backend"
 *  rule. Since T35 the confirm starts audio inside the running engine, so
 *  nothing is interrupted and it no longer counts lanes; it still asks,
 *  because it opens the microphone. The engine's reason shows on refusal. */
function VoiceOffBanner() {
  const desktop = inDesktopShell();
  const attachedExternal = useAttachedExternal();
  const { local_audio } = useEngineHealth();
  const [confirming, setConfirming] = useState(false);
  const [turning, setTurning] = useState(false);
  const [started, setStarted] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  // `started` covers the gap until the next /health poll reads true.
  if (!desktop || attachedExternal || local_audio !== false || started) return null;

  const turnOn = () => {
    setNote(null);
    setTurning(true);
    tauriCore()!.invoke('turn_on_voice')
      .then(() => setStarted(true))
      .catch((err) => setNote(err instanceof Error ? err.message : String(err)))
      .finally(() => { setTurning(false); setConfirming(false); });
  };

  return (
    <div role="status" className="flex shrink-0 flex-wrap items-center gap-md border-b border-edge bg-raised px-lg py-sm text-body text-fg">
      <span>Voice is off. Ginu was started for VS Code.</span>
      {confirming ? (
        <span className="ml-auto flex flex-wrap items-center gap-md">
          <span className="text-fg-muted">This opens the microphone. Nothing running stops.</span>
          <Button pending={turning} variant="primary" size="compact" disabled={turning} onClick={turnOn}>
            {turning ? 'turning on…' : 'confirm'}
          </Button>
          <Button variant="ghost" size="compact" disabled={turning} onClick={() => setConfirming(false)}>cancel</Button>
        </span>
      ) : (
        <Button variant="secondary" size="compact" className="ml-auto" onClick={() => setConfirming(true)}>
          Turn on voice
        </Button>
      )}
      {note && <span role="alert" className="w-full text-error">{note}</span>}
    </div>
  );
}

export function HomeScreen() {
  const permissions = usePermissions((s) => s.data);
  const session = useSession((s) => s.data);
  const agents = useAgents((s) => s.data.agents);
  // Home draws from two small projections (phone Home payload, option 1):
  // `agents_live` for the instrument and `streams` for the register, so a
  // relay paints them in about a second instead of waiting out the whole
  // registry and the whole Work tree. An older backend serves neither —
  // `useWired` says so — and Home reads the full slices, as it always did.
  const agentsLive = useAgentsLive((s) => s.data.agents);
  const liveWired = useWired({ slices: ['agents_live'] }).wired;
  // absent from an engine that predates the VS Code worker: no dock
  const ide = useIde((s) => s.data.tabs);
  const projectStreams = useProjects((s) => s.data.streams);
  const ownStreams = useStreams((s) => s.data.streams);
  const ownStreamsWired = useWired({ slices: ['streams'] }).wired;
  const livingMark = useView((s) => s.livingMark);
  const convoWired = useWired({ slices: ['conversation', 'session'] });
  const attnWired = useWired({ slices: ['attention', 'permissions'] });
  const streamsWired = useWired({ slices: ownStreamsWired ? ['streams'] : ['projects', 'agents'] });
  const streams = ownStreamsWired ? ownStreams : projectStreams;
  // D3 (machine-channel.md §5): the feed below the instrument. Gated on
  // its own slice, independent of `convoWired` — an old backend that
  // never claims `machine_channel` just never shows the pane, per the
  // "frontend tolerates an old backend" rule, rather than the whole
  // screen refusing to render.
  const machineWired = useWired({ slices: ['machine_channel'] });
  const machineChannel = useMachineChannel((s) => s.data);
  const turnCount = useConversation((s) => s.data.turn_count);
  const feedCollapsed = useView((s) => s.machineFeedCollapsed);
  const registerCollapsed = useView((s) => s.streamsRegisterCollapsed);
  const setViewState = useView((s) => s.set);
  const shell = useScratchpadPanel(useGlobalScratchpadOwner());
  const isDesktop = useIsDesktop();
  // mobile-view task 12: which of the phone's two panes is showing. A
  // push to the scratchpad (`shell.open` going false→true, that edge and
  // no other) switches to pane 2; nothing switches back — folding the
  // pad by hand doesn't touch `shell.open`, and a close leaves the user where
  // they are.
  const [phonePane, setPhonePane] = useState(0);
  const wasOpen = useRef(shell.open);
  useEffect(() => {
    if (shell.open && !wasOpen.current) setPhonePane(1);
    wasOpen.current = shell.open;
  }, [shell.open]);
  const openLog = useOverlay((s) => s.openLog);
  const landing = !!session.landing;
  // a node on the mark opens the board's task popup HERE (`/?task=`),
  // linkable and Esc/back-closable like the board's — never a page change
  const [searchParams, setSearchParams] = useSearchParams();
  const openLabel = searchParams.get('task') ?? '';
  // The full registry follows Home at tier 3, so a task tapped before it has
  // landed is read from the live projection (same record), or — for one
  // that is not live — from the part that carries it: the Mac leads that
  // part with the entity this view declares (`useDeclareView`, build L6).
  const pulled = useFocusedRecord<AgentRecord>('agents', openLabel);
  // A scoped phone holds neither slice (Home wants only the always-on set),
  // so a task that none of them carries is one `agent.record`, not the
  // registry (on-demand remote design §3.3). Nothing is asked while a local
  // copy exists.
  const heldTask = openLabel ? agents[openLabel] ?? agentsLive[openLabel] ?? pulled ?? null : null;
  // (not before the live projection has had its say: a task it holds needs no fetch)
  const liveReceived = useReceived('agents_live');
  const fetchedTask = useAgentRecord(openLabel, !!openLabel && !heldTask && (!liveWired || liveReceived));
  const openTask = heldTask ?? fetchedTask.rec;
  const setTask = (label: string | null) => {
    const next = new URLSearchParams(searchParams);
    if (label === null) next.delete('task'); else next.set('task', label);
    setSearchParams(next);
  };
  useAction('overlay.close', () => setTask(null), { enabled: !!searchParams.get('task') });
  // a label the server has never heard of is not a dead end: say so, close it
  useCloseUnknownTask(fetchedTask, !!heldTask, openLabel, () => setTask(null));

  // A global-search jump lands here as `/?view=conversation|feed&text=…`:
  // make the target visible, light the row, and clear the params.
  useSearchLanding(searchParams.get('view'), searchParams.get('text'), {
    ensureVisible: (view) => {
      if (view === 'feed') setViewState({ machineFeedCollapsed: false });
      setPhonePane(view === 'feed' ? 1 : 0);
    },
    done: () => {
      const next = new URLSearchParams(searchParams);
      next.delete('view');
      next.delete('text');
      setSearchParams(next, { replace: true });
    },
  });

  // The travel (part 3): a FLIP. While landing, remember where the mark
  // sits; the first session render places the instrument in the right
  // column, starts it translated back to where the landing mark was, and
  // lets --dur-arrive carry it home. Reduced motion: the class swaps the
  // transform for a fade at the final position (index.css).
  const landingMark = useRef<HTMLSpanElement>(null);
  const sessionMark = useRef<HTMLDivElement>(null);
  const fromRect = useRef<DOMRect | null>(null);
  const wasLanding = useRef(landing);
  const [arriving, setArriving] = useState(false);
  useLayoutEffect(() => {
    if (landing) fromRect.current = landingMark.current?.getBoundingClientRect() ?? null;
  });
  useLayoutEffect(() => {
    if (wasLanding.current && !landing) {
      const el = sessionMark.current;
      const from = fromRect.current;
      if (el && from) {
        const to = el.getBoundingClientRect();
        const dx = from.left + from.width / 2 - (to.left + to.width / 2);
        const dy = from.top + from.height / 2 - (to.top + to.height / 2);
        el.style.transition = 'none';
        el.style.transform = `translate(${dx}px, ${dy}px)`;
        el.style.opacity = '0.6';
        setArriving(true);
        requestAnimationFrame(() => {
          el.style.transition = '';
          el.classList.add('vori-mark-travel');
          el.style.transform = '';
          el.style.opacity = '';
        });
        const done = () => setArriving(false);
        el.addEventListener('transitionend', done, { once: true });
        setTimeout(done, 700);
      }
    }
    wasLanding.current = landing;
  }, [landing]);

  // the conversation opens into the vacated space on the same beat
  const [convoIn, setConvoIn] = useState(!landing);
  useEffect(() => {
    if (landing) { setConvoIn(false); return; }
    const f = requestAnimationFrame(() => setConvoIn(true));
    return () => cancelAnimationFrame(f);
  }, [landing]);

  // `wired` is false for two different reasons that must not look alike:
  // no hello has arrived yet (`!ready` — just booted, or a remote client
  // whose first hello is still crossing the relay), or a hello arrived and
  // this server genuinely does not serve `conversation`/`session` (a real
  // NotWired case). Showing the "not wired to a backend yet" message for
  // the first case told a phone opening cold that the feature was missing,
  // when the truth was just "give it a moment" — it self-corrected once
  // the hello landed, but not before reading as a broken first screen.
  if (!convoWired.ready) return null;
  if (!convoWired.wired) {
    return (
      <div className="flex h-full p-2xl">
        <NotWired what="conversation" />
      </div>
    );
  }

  if (landing) {
    return (
      <div className="flex h-full flex-col">
        <VoiceOffBanner />
        <NoticeBanner />
        <div className="relative min-h-0 flex-1">
          <Landing markRef={landingMark} />
        </div>
      </div>
    );
  }

  const records = Object.values(liveWired ? agentsLive : agents);

  // the conversation: --bg, untouched by whatever the mark side is
  // showing — the eye lives here (surface brief §1)
  const conversation = (
    <>
      <div className="shrink-0 px-2xl pt-md empty:hidden"><OwnerNotice /></div>
      <Conversation />
    </>
  );
  const shownAsks = permissions.pending.filter((ask) => !ask.dismissed);
  const dismissedAsks = permissions.pending.filter((ask) => ask.dismissed);
  const asks = attnWired.wired && permissions.pending.length > 0 && (
    <div className="flex min-w-0 max-h-[45%] shrink-0 flex-col gap-md overflow-y-auto px-2xl pb-sm">
      {shownAsks.map((ask, i) => (
        <PermissionCard key={`${ask.agent}-${ask.request_id ?? i}`} ask={ask} />
      ))}
      {dismissedAsks.length > 0 && (
        <button
          type="button"
          className="self-start rounded-sm text-body text-fg-faint transition hover:text-fg-muted"
          onClick={() => {
            for (const ask of dismissedAsks) {
              void pendingAct('permission_reopen', { request_id: ask.request_id, agent: ask.agent });
            }
          }}
        >
          {dismissedAsks.length} dismissed · bring back
        </button>
      )}
    </div>
  );
  // the overview's own bit of the shared header (design correction): a name
  // for the side, Home's ⓘ — replaced by the scratchpad occupant's own
  // title/controls the instant one is pushed, in the SAME header row (see the
  // desktop return below).
  const overviewHeader = (
    <>
      <span className="font-mono text-label uppercase text-fg-faint">streams</span>
      <IncognitoMark />
      <span className="ml-auto font-mono text-label text-fg-faint">
        {livingMark === 'rack' ? 'rack' : 'orbits'} · live tasks
      </span>
      <InfoIcon surface="home" />
    </>
  );
  // the owned-work register, the dot grid, the instrument, the vitals, and
  // — D3 — the machine feed below them: the register collapses to a strip
  // at its own TOP (register task), the feed to one at the BOTTOM
  // (amendment) — mirror images bracketing the instrument,
  // which is a plain `flex-1` that fills whatever either leaves, every
  // frame. Only each pane's own height is ever transitioned, never the
  // instrument's, so growing and shrinking read as ONE motion, not two
  // tweens fired together (the amendment's specific warning).
  //
  // That sentence used to be written here while the code did the
  // opposite — a FLIP on a transform cannot carry the instrument's
  // height with it, so the instrument snapped and the pane slid in
  // afterwards. `usePaneFold` makes the claim true in both directions:
  // the instrument's height is a DERIVED quantity and nothing may ever
  // animate it directly. If a third pane is ever added to this column,
  // it folds the same way for the same reason.
  const overviewBody = (
    <div className="flex min-h-0 flex-1 flex-col">
      {streamsWired.wired && (
        <StreamsRegisterPane
          streams={streams ?? []}
          collapsed={registerCollapsed}
          onToggle={() => setViewState({ streamsRegisterCollapsed: !registerCollapsed })}
        />
      )}
      <IncognitoBanner />
      <div ref={sessionMark} className="vori-home-glow relative min-h-0 w-full flex-1 p-2xl"
           style={{ pointerEvents: arriving ? 'none' : 'auto' }}>
        {livingMark === 'rack'
          ? <div className="flex h-full items-center justify-center"><Rack records={records} onOpen={setTask} ide={ide} /></div>
          : <Orbital records={records} onOpen={setTask} ide={ide} />}
        <div className="absolute bottom-4 right-4"><Vitals /></div>
      </div>
      {machineWired.wired && (
        <MachineFeedPane
          machine={machineChannel}
          turnCount={turnCount}
          collapsed={feedCollapsed}
          onToggle={() => setViewState({ machineFeedCollapsed: !feedCollapsed })}
        />
      )}
    </div>
  );

  if (!isDesktop) {
    // mobile-view R2 (task 12): two fixed-height panes, one at a time —
    // the conversation with its composer, then the overview, or the
    // scratchpad in its place once something is pushed to it (the
    // desktop's own replace-not-split rule, as a second pane rather than
    // a lower scroll section). Pane 1 is the desktop column's exact
    // shape, so the transcript scrolls inside it and the page never
    // does. The desktop grid below is not touched by any of this.
    //
    // reviewdefer: the chips are their own row at the top of pane 2,
    // outside the padHere swap below, so they stay put — same content,
    // no remount — whichever of overview/scratchpad that pane is
    // currently showing. Desktop gets a single persistent header
    // (HomeMarkSide) that both modes push their own title into; the
    // phone doesn't have that pane-2 header yet (mobile-view project),
    // so each mode still renders its own inline, same as before.
    // The state word and the mic/speaker/pause controls used to pin below
    // the swipe here (mobile-view task 15), because Home was the one route
    // the floating island always skipped. The island doesn't exist at all
    // below md any more (onebar) — every route, Home included,
    // reaches those controls the same way now: the status tab in the phone
    // nav bar. A pinned copy here would just be the same row twice, so
    // InputRow keeps only the transcript's own composer (`compact`) and
    // this pane gives the reclaimed row's height back to the content.
    const padHere = shell.open || shell.sheet.mounted;
    return (
      <>
        <div
          className="flex h-full min-h-0 flex-col"
          // no bottom padding of its own: `<main>` already pads by
          // --phone-tabbar-h, the live height of the phone's bottom chrome
          // (voice strip + tab bar, safe-area inset included), so the pinned
          // status bar's bottom edge lands at the strip's real top edge
        >
          <VoiceOffBanner />
          <NoticeBanner />
          <PaneSwipe
            className="min-h-0 flex-1"
            sheet
            active={phonePane}
            onActiveChange={setPhonePane}
            panes={[
              {
                key: 'conversation', label: 'conversation',
                content: (
                  <div data-home-convo data-tour="home" className="flex h-full min-h-0 min-w-0 flex-col"
                       style={{ opacity: convoIn ? 1 : 0, transition: 'opacity var(--dur-arrive) var(--ease-enter)' }}>
                    {conversation}
                    {asks}
                    <FirstRunOffer />
                    <InputRow compact />
                  </div>
                ),
              },
              {
                key: 'overview', label: padHere ? 'scratchpad' : 'system overview',
                content: (
                  <div className="flex h-full min-h-0 flex-col">
                    <ReviewChipRow />
                    {padHere ? <ScratchpadSheet shell={shell} inline /> : (
                      <>
                        <PaneHeader>{overviewHeader}</PaneHeader>
                        {overviewBody}
                      </>
                    )}
                  </div>
                ),
              },
            ]}
          />
        </div>
        <DetailPopup r={openTask} onClose={() => setTask(null)} onOpenLog={openLog} />
        <TaskFetchStatus fetch={fetchedTask} show={!!openLabel && !openTask} />
      </>
    );
  }

  return (
    <div className="flex h-full flex-col">
      <VoiceOffBanner />
      <NoticeBanner />
      <div className="min-h-0 flex-1">
        <HomeSplit
          conversation={
            <div data-home-convo data-tour="home" className="flex h-full min-h-0 min-w-0 flex-col"
                 style={{ opacity: convoIn ? 1 : 0, transition: 'opacity var(--dur-arrive) var(--ease-enter)' }}>
              {conversation}
              {asks}
              <FirstRunOffer />
              <InputRow />
            </div>
          }
          // the mark side: ONE persistent surface, header and all (design
          // correction) — the overview and the scratchpad occupy
          // the same slot, replace-not-split, so this never unmounts on
          // desktop. The header carries the parked-review chips (always) plus
          // whichever mode's own title/controls (overview's live count and ⓘ,
          // or the active occupant's — pushed up via `headerSlot` so IT never
          // remounts when the occupant changes underneath). Only the content
          // below the header swaps, via CrossFade's in-place replacement
          // (rule 10) rather than the old "panel slides in" motion — there is
          // no "closed" state to slide out of any more, the slot always shows
          // something.
          markSide={<HomeMarkSide shell={shell} overviewHeader={overviewHeader} overviewBody={overviewBody} />}
        >
          <ScratchpadSheet shell={shell} />
          <DetailPopup r={openTask} onClose={() => setTask(null)} onOpenLog={openLog} />
          <TaskFetchStatus fetch={fetchedTask} show={!!openLabel && !openTask} />
        </HomeSplit>
      </div>
    </div>
  );
}

/** While collapsed, how many rows have arrived since the strip last had
 *  something new to say — reset the moment it's expanded (opening always
 *  reads as caught up) and re-baselined the instant it collapses (a strip
 *  that already says "3 new" on the click that made it a strip would be
 *  counting rows the user was just looking at). Same technique `MachineFeed`
 *  itself uses for its structural rows: mutate the ref mid-render, read it
 *  back in the same pass, so the boundary is right on the render that
 *  crossed it rather than a frame later. */
function useCollapsedNewCount(lines: MachineLine[], collapsed: boolean): number {
  const baseline = useRef(lines.length);
  const wasCollapsed = useRef(collapsed);
  if (!collapsed || (collapsed && !wasCollapsed.current)) {
    baseline.current = lines.length;
  }
  wasCollapsed.current = collapsed;
  return collapsed ? Math.max(0, lines.length - baseline.current) : 0;
}

/** D3's own pane (`machine-channel.md` §5, collapse
 *  amendment): a fixed 45%-height strip under the instrument when shown,
 *  a one-row strip at the bottom of the column when not. The instrument
 *  above it is a plain `flex-1` (see `overviewBody`) that just fills
 *  whatever this leaves, every frame, so the two read as one motion
 *  rather than the "two tweens on the same frame" the amendment calls
 *  out by name.
 *
 *  `usePaneFold` below takes no feed-specific state (a ref, a bool and a
 *  height string), so `StreamsRegisterPane` above uses it verbatim rather
 *  than forking the technique — same class, same tokens, same discipline,
 *  a mirror-image pane at the top of the column instead of the bottom.
 *
 *  THE PANE'S REAL HEIGHT IS THE ONE ANIMATED QUANTITY, and that is the
 *  whole design. The instrument is not animated at all and must never
 *  be: it is a `flex-1` deriving its height from whatever the pane
 *  leaves, so interpolating the pane's height IS interpolating the
 *  instrument's, on the same frames, over the same duration, under the
 *  same easing — not two tweens fired together and hoped to agree.
 *  This replaced a FLIP (height switched instantly, a `translateY`
 *  inverted the jump). The FLIP was compositor-only and it was wrong. A
 *  transform can say the pane MOVED; it cannot say the instrument got
 *  SHORTER, so the instrument snapped to its final size on frame one and
 *  the pane slid in behind it — the two separate pops that sent this
 *  task. For the register it was wrong twice over: a translate by the
 *  height delta inverts a BOTTOM-anchored pane (the feed), and the
 *  register is top-anchored, so the same code shoved the strip down into
 *  the instrument and flew it back up. Measured before and after on
 *  5173; the numbers are in `index.css` beside `.vori-pane-fold`.
 *
 *  Only a pointer toggle is animated. `capture()` is called from the
 *  click handler, and the effect below does nothing without a captured
 *  start height — so `collapsed` changing from anywhere else (a restore
 *  from the persisted view store on first paint, a test) applies
 *  instantly, which is motion rule 4 rather than an oversight.
 *
 *  Durations follow the standard asymmetry: collapsing is an exit
 *  (`--dur-exit`, faster), expanding is an entry (`--dur-enter`).
 *
 *  `restHeight` is what the pane's height should be at rest in the state
 *  it is now in — `'auto'` where the content decides (the register,
 *  bounded by its own `max-height`), a literal where the layout does
 *  (the feed's `45%`). The hook owns `style.height` outright rather than
 *  sharing it with a React `style` prop, because handing one property to
 *  two writers is how a released transition ends up stuck at its last
 *  animated pixel.
 *
 *  The scroller only needs to exist for the reveal to have something to
 *  reveal — at rest, collapsed, the strip is header-only. `folding`
 *  covers exactly the animating window: true the instant a collapse is
 *  requested (so the outgoing content is still there to be clipped away)
 *  and cleared only once the height settles, one render ahead of paint
 *  so the scroller is never actually seen popping away mid-collapse.
 *  Expanding doesn't need it — `!collapsed` alone already keeps the
 *  scroller mounted from the first frame. */
function usePaneFold(
  paneRef: RefObject<HTMLDivElement | null>,
  collapsed: boolean,
  restHeight: string,
) {
  const beforeHeight = useRef<number | null>(null);
  const [folding, setFolding] = useState(false);
  const capture = useCallback(() => {
    beforeHeight.current = paneRef.current?.getBoundingClientRect().height ?? null;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useLayoutEffect(() => {
    const el = paneRef.current;
    if (!el) return;
    const before = beforeHeight.current;
    beforeHeight.current = null;
    // no gesture behind this change (first paint, a restored preference,
    // a test): take the new height instantly and animate nothing
    if (before === null) { el.style.height = restHeight; return; }
    // let the pane settle at its new natural height, measure that, then
    // put it back where it was and interpolate the gap. Nothing here
    // paints — the reads are synchronous inside one layout effect.
    el.classList.remove('vori-pane-fold');
    el.style.height = restHeight;
    const after = el.getBoundingClientRect().height;
    if (after === before) return;
    el.style.setProperty('--pane-fold-dur', collapsed ? 'var(--dur-exit)' : 'var(--dur-enter)');
    el.style.height = `${before}px`;
    void el.offsetHeight;                 // commit the start height before the class lands
    el.classList.add('vori-pane-fold');
    el.style.height = `${after}px`;
    setFolding(true);
    // released back to `restHeight` on the way out, so an open register
    // keeps growing with its rows and the feed keeps tracking 45% of a
    // resized window instead of freezing at the pixel it landed on
    const done = () => {
      el.classList.remove('vori-pane-fold');
      el.style.height = restHeight;
      setFolding(false);
    };
    const onEnd = (e: TransitionEvent) => { if (e.target === el) done(); };
    el.addEventListener('transitionend', onEnd);
    const t = window.setTimeout(done, transitionMs(el) + 50);
    return () => { el.removeEventListener('transitionend', onEnd); window.clearTimeout(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [collapsed, restHeight]);
  return { capture, folding };
}

export function MachineFeedPane({ machine, turnCount, collapsed, onToggle }: {
  machine: MachineFeedData;
  turnCount: number;
  collapsed: boolean;
  onToggle: () => void;
}) {
  const newCount = useCollapsedNewCount(machine.lines, collapsed);
  const scroller = useRef<HTMLDivElement | null>(null);
  // find searches the scroller, which is not mounted while the feed is folded
  const [scrollerEl, setScrollerEl] = useState<HTMLDivElement | null>(null);
  const pinned = useRef(true);
  // Pinned-to-bottom, the same affordance the conversation gives its own
  // transcript (§5) — simpler here because rows append atomically rather
  // than growing character by character mid-turn, so a scroll-to-bottom
  // on every new row is enough; there is no partial-line case to chase.
  useEffect(() => {
    const el = scroller.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [machine.lines.length]);
  // The scroller mounts fresh every time `showScroller` below flips true
  // (collapsing keeps a lingering copy just for the flip, expanding starts
  // a new one) — a fresh node's `scrollTop` defaults to 0, which would
  // show the flip revealing/hiding the TOP of the log instead of the tail
  // that was actually on screen a moment ago. Pin it the instant it lands.
  const attachScroller = useCallback((node: HTMLDivElement | null) => {
    scroller.current = node;
    setScrollerEl(node);
    if (node && pinned.current) node.scrollTop = node.scrollHeight;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const paneRef = useRef<HTMLDivElement>(null);
  const { capture: captureFold, folding } = usePaneFold(
    paneRef, collapsed, collapsed ? '2.25rem' : '45%',
  );
  const handleToggle = () => {
    captureFold();
    onToggle();
  };
  const showScroller = !collapsed || folding;

  // Find in the feed (search design §4.2). You cannot find in rows you cannot
  // see, so opening it unfolds the feed; closing does not fold it again. A
  // match in the truncated tail of a phone-width row expands that row.
  const hasLines = machine.lines.length > 0;
  const findPanel = useFindPanel({
    root: scrollerEl,
    region: () => paneRef.current,
    available: hasLines,
    onOpen: () => { if (collapsed) handleToggle(); },
    onStep: (range) => {
      const row = range.startContainer.parentElement?.closest('button[aria-expanded="false"]') as HTMLElement | null;
      if (row && row.scrollWidth > row.clientWidth) row.click();
    },
  });
  // folding the feed away while find is open would leave the bar clipped over nothing
  const { find: feedFind, close: closeFind } = findPanel;
  useEffect(() => { if (collapsed && feedFind.open) closeFind(); }, [collapsed, feedFind.open, closeFind]);

  return (
    <div
      ref={paneRef}
      data-key-scope="feed"
      tabIndex={-1}
      className="flex min-h-0 shrink-0 flex-col overflow-hidden focus:outline-none"
    >
      <Divider placement="row" />
      {/* the fold control and the find icon are siblings: a button cannot
          hold a button. The spacer on the left mirrors the icon's slot so the
          label stays centred whether or not the icon is there. */}
      <div className="flex shrink-0 items-center">
        <span aria-hidden className="ml-lg w-[14px] shrink-0" />
        <button
          type="button"
          onClick={handleToggle}
          aria-expanded={!collapsed}
          className="min-w-0 flex-1 py-2xs text-center font-mono text-label text-fg-faint"
        >
          {collapsed
            ? `▴ machine feed${newCount > 0 ? ` · ${newCount} new` : ''}`
            : '▾ machine feed'}
        </button>
        <span className="mr-lg flex w-[14px] shrink-0 items-center">
          {hasLines && <FindButton panel={findPanel} label="find in machine feed" />}
        </span>
      </div>
      <Divider placement="row" />
      <FindBar panel={findPanel} label="find in machine feed" />
      {showScroller && (
        <div
          ref={attachScroller}
          data-search-root="feed"
          onScroll={() => {
            const el = scroller.current;
            if (!el) return;
            pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
          }}
          className="vori-bounce min-h-0 flex-1 overflow-y-auto overflow-x-hidden"
        >
          <MachineFeed machine={machine} turnCount={turnCount} />
        </div>
      )}
    </div>
  );
}

/** The conversation/overview boundary (home brief: draggable divider). A
 *  flex row reproduces the old `minmax(0,4fr) minmax(0,6fr)` grid exactly
 *  while untouched — 40% is that same ratio — and becomes a fixed pixel
 *  width for the conversation the first time it's dragged. `children` are
 *  overlay-only siblings (ScratchpadSheet renders nothing on desktop,
 *  DetailPopup is a fixed-positioned modal) that never took part in the
 *  old grid's layout either, so they ride along outside the split. */
function HomeSplit({ conversation, markSide, children }: {
  conversation: ReactNode;
  markSide: ReactNode;
  children: ReactNode;
}) {
  const { containerRef, leftBoxRef, dragging, displayWidth, onPointerDown, onKeyDown, onDoubleClick } =
    useResizableBoundary({ surface: 'home', minLeft: 380, minRight: 320, defaultFraction: 0.4 });
  return (
    <div ref={containerRef} className="flex h-full min-w-0">
      <Sheet ref={leftBoxRef} level="sheet" className="flex min-h-0 min-w-0 flex-col overflow-hidden">
        {conversation}
      </Sheet>
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="resize the conversation and overview panes"
        aria-valuenow={displayWidth}
        tabIndex={0}
        onPointerDown={onPointerDown}
        onKeyDown={onKeyDown}
        onDoubleClick={onDoubleClick}
        className="group relative z-10 flex h-full w-2 shrink-0 cursor-col-resize touch-none select-none items-center justify-center"
      >
        {/* the handle IS the 8px gutter between the two sheets (--space-sm):
            it takes its own width in the flex row, and the right sheet is
            flex-1, so the two sheets plus the gutter always fill the row.
            `w-2` and not `w-sm`: `spacing` is left alone in the tailwind
            config, so the named steps exist for padding, margin and gap
            only and `w-sm` paints nothing (the gutter collapsed to 1px). */}
        <span
          aria-hidden
          className={`h-full w-px transition-colors duration-micro ${dragging ? 'bg-focus' : 'bg-transparent group-hover:bg-line group-focus-visible:bg-focus'}`}
        />
      </div>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        {markSide}
      </div>
      {children}
    </div>
  );
}

/** The right-hand slot's one surface: mounted once, for the life of the
 *  desktop session — see the desktop return above for why. Split out of
 *  HomeScreen only so the `scratchpadHeader` state doesn't need to live
 *  (and re-render the whole screen) any higher than it has to. */
function HomeMarkSide({ shell, overviewHeader, overviewBody }: {
  shell: ReturnType<typeof useScratchpadPanel>;
  overviewHeader: ReactNode;
  overviewBody: ReactNode;
}) {
  // owner-keyed exactly like `useViewFacet`'s facet map (scratchpad/
  // headerSlot.ts): `CrossFade` remounts the outgoing pane into a leaving
  // layer, and without an owner check that fresh mount's cleanup would
  // clear whatever the incoming pane had just written.
  const [scratchpadHeader, setScratchpadHeader] =
    useState<{ owner: string; node: ReactNode } | null>(null);
  const headerSlot = useCallback<HeaderSlot>((owner, node) => {
    setScratchpadHeader((cur) => {
      if (node === null) {
        if (!cur || cur.owner !== owner) return cur;
        return null;
      }
      return { owner, node };
    });
  }, []);
  // `shell.occupant` is deliberately sticky (panel.tsx keeps the last
  // non-null occupant so CrossFade has content to fade out) — using it
  // here would mean this never goes back to the overview once anything
  // has ever been pushed. `shell.open` is the fresh, un-stickied signal.
  const showingScratchpad = shell.open;
  return (
    // `flex-1` is load-bearing, not tidying: without it this box takes its
    // height from its CONTENT, and the content bottoms out at the orbital's
    // SVG, which falls back to its own square viewBox aspect ratio. That
    // made the panel's height equal to the PANE'S WIDTH — a coincidence
    // that looks correct at the default 40/60 split (818px wide, 852px
    // tall) and breaks the moment the boundary is dragged: at 438px wide
    // the raised surface and its dot grid stopped 377px short of the
    // bottom, with bare --bg below.
    <Sheet level="sheet" className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      <PaneHeader>
        <ReviewChipRow />
        {showingScratchpad ? (scratchpadHeader?.node ?? null) : overviewHeader}
      </PaneHeader>
      <div className="min-h-0 flex-1">
        <CrossFade id={showingScratchpad ? shell.occupantId : 'overview'} className="h-full" fadeIn={shell.animate}>
          {showingScratchpad ? (
            <Scratchpad key={shell.occupantId} occupant={shell.occupant} onClose={shell.close}
                        headerSlot={headerSlot} />
          ) : overviewBody}
        </CrossFade>
      </div>
    </Sheet>
  );
}
