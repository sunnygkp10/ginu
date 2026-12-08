import { lazy, Suspense, useEffect, useRef } from 'react';
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { OPEN_HELP, OPEN_SETTINGS, tauriEvent } from './desktop';
import { openHelpTarget } from '../help/menu';
import { CrossFade } from './motion';
import { ChildNav, ChildRail, NavRail, PhoneBottomChrome, useDeclareView, useDeclareWants, useNavigateReport } from './nav';
import { childKeyFor, childSectionFor, recentKeyboardNav } from './sections';
import { TopBar } from './TopBar';
import { EdgeSwipe } from './EdgeSwipe';
import { goBack } from './phoneNav';
import { GlobalOverlays } from './overlays';
import { SearchDialog } from '../search/SearchDialog';
import { AttentionPanel } from '../attention/AttentionPanel';
import { UnreachableOverlay, VoiceBar } from '../components/VoiceBar';
import { ErrorBoundary } from '../components/ErrorBoundary';
import { NavSplit } from '../components/NavSplit';
import { EchoRecheckNotice } from '../components/EchoRecheckNotice';
import { Toasts } from '../components/Toasts';
import { TooltipProvider } from '../components/Tooltip';
import { isRemoteClient } from '../remote/connect';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';
import { HomeScreen } from '../screens/home/HomeScreen';
import { OnboardingScreen } from '../screens/onboarding/OnboardingScreen';
import { AgentsScreen } from '../screens/agents/AgentsScreen';
import { TasksScreen } from '../screens/tasks/TasksScreen';
import { WorkScreen } from '../screens/work/WorkScreen';
import { MemoryScreen } from '../screens/memory/MemoryScreen';
import { ExtensionsScreen } from '../screens/extensions/ExtensionsScreen';
import { ExtensionsOverview } from '../screens/extensions/ExtensionsOverview';
import { ExtensionsSettingsScreen } from '../screens/extensions/ExtensionsSettingsScreen';
import { VocabularyScreen } from '../screens/extensions/VocabularyScreen';
import { TriggerRunsScreen } from '../extensions/triggers/TriggerRunsScreen';
import { AREAS } from '../extensions/areas';
import { ShellScreen } from '../screens/shell/ShellScreen';
import { ShellNav } from '../screens/shell/ShellNav';
import { LiveScreen } from '../screens/live/LiveScreen';
import { LibraryScreen } from '../screens/library/LibraryScreen';
import { MoreScreen } from '../screens/more/MoreScreen';
import { AttentionScreen } from '../screens/attention/AttentionScreen';
import { SettingsScreen } from '../screens/settings/SettingsScreen';
import { GateScreen } from '../screens/gate/GateScreen';
import { FeedbackModule } from '../feedback/FeedbackModule';
import { TourOverlay } from '../tours/TourOverlay';
import { SurfaceSkeleton } from '../components/SurfaceSkeleton';

// Help carries the whole synced guide (~100 KB of JSON): its own chunk,
// loaded the first time someone opens it, so the main bundle carries none.
const HelpScreen = lazy(() => import('../screens/help/HelpScreen'));
const helpPage = (
  <Suspense fallback={<div className="p-lg md:px-2xl md:py-xl"><SurfaceSkeleton label="help" /></div>}>
    <HelpScreen />
  </Suspense>
);

/** `/backlog` is now the Backlog tab on `/tasks` (§3.1) — this keeps
 *  every old link (a bookmark, a T5.4 href some other build still sends)
 *  working, query string and all, rather than landing on a 404-shaped
 *  Board with no `tab=backlog`. */
function BacklogRedirect() {
  const { search } = useLocation();
  const params = new URLSearchParams(search);
  params.set('tab', 'backlog');
  return <Navigate replace to={`/tasks?${params.toString()}`} />;
}

declare global {
  interface Window {
    /** the phone's back, for the native shells; true when the page went back */
    __ginuBack?: () => boolean;
  }
}

export function App() {
  useNavigateReport();
  useDeclareView();
  useDeclareWants();
  // The shell's Settings… menu item (§11.1): it shows/focuses the window
  // and emits this, having no route of its own to navigate to — the page
  // is the only party that knows what `/settings` means.
  const navigate = useNavigate();
  // The native shells' hook (Android's system back asks it before backgrounding
  // the app): did the page go back? Reads the live path, not a stale closure.
  const here = useLocation().pathname;
  const hereRef = useRef(here);
  hereRef.current = here;
  useEffect(() => {
    window.__ginuBack = () => goBack(navigate, hereRef.current);
    return () => { delete window.__ginuBack; };
  }, [navigate]);
  useEffect(() => {
    const tauriEv = tauriEvent();
    if (!tauriEv) return;
    tauriEv.listen(OPEN_SETTINGS, () => navigate('/settings'));
    tauriEv.listen(OPEN_HELP, (event) => openHelpTarget(event.payload, navigate));
  }, [navigate]);
  // Rule 10 for the page itself: switching SECTION replaces content, so
  // it crossfades at --dur-swap — the same beat as the rail's bar, which
  // is what makes the bar read as leading the page rather than racing
  // it. Keyed on the first path segment only: a task popup, an agent
  // detail or the archive tab inside a section has its own motion and
  // gets no second fade here.
  const { pathname } = useLocation();
  const section = pathname.split('/')[1] || 'home';
  // Inside a child-bearing section (10o) the child column is chrome on
  // the section's page — it rides the section crossfade above and never
  // enters on its own — and the CONTENT crossfades at --dur-swap when
  // the child changes; a keyboard-committed change is instant (§4.4).
  const childSection = childSectionFor(pathname);
  const child = childSection ? childKeyFor(pathname) : '';
  // Shell and every manifest child section (Settings, Work, Extensions)
  // share this one nav-beside-content composition point, so wiring the
  // resizable boundary in here is every one of them adopting it at once —
  // a section with no child nav (home, agents, tasks, memory, gate)
  // never reserves the width for one.
  const hasSplitNav = section === 'shell' || Boolean(childSection);
  // A boundary that caught once used to render its fallback forever — the
  // instance survives a section change (same type, same tree position), so
  // navigating away and back didn't clear it and only a page reload did.
  // Every route boundary takes the resync counter as its reset key, so
  // asking the session for its state again also un-sticks every crashed
  // section in one action (diagnosis §5).
  const resyncs = useLive((s) => s.resyncs);
  // Onboarding design §12.1: a non-empty step replaces the whole chrome
  // below — no rail, no top bar, no voice bar, because a first run is not
  // a session yet. Read after every other hook above so this early
  // return never changes which hooks this component calls.
  const onboardingStep = useSession((s) => s.data.onboarding?.step);
  // Onboarding is an install flow for THIS Mac — prerequisites, engine
  // choice, importing local folders. None of it is actionable from a
  // phone, so a remote client with a step outstanding gets told the truth
  // instead: the Mac isn't done, and finishing it is a Mac-side job.
  // `isRemoteClient()` (remote/connect.ts) is the same check main.tsx uses
  // to decide whether to mount PairGate at all.
  const remote = isRemoteClient();

  const routedContent = (
    <CrossFade id={child} className="h-full min-w-0 flex-1" fadeIn={false}
               animate={!recentKeyboardNav()}>
      <Routes>
        <Route path="/" element={<ErrorBoundary resetKey={resyncs} surface="home"><HomeScreen /></ErrorBoundary>} />
        <Route path="/live" element={<ErrorBoundary resetKey={resyncs} surface="live"><LiveScreen /></ErrorBoundary>} />
        <Route path="/library" element={<ErrorBoundary resetKey={resyncs} surface="library"><LibraryScreen /></ErrorBoundary>} />
        <Route path="/more" element={<ErrorBoundary resetKey={resyncs} surface="more"><MoreScreen /></ErrorBoundary>} />
        {/* the tab was called Profile at /profile previously */}
        <Route path="/profile" element={<Navigate replace to="/more" />} />
        <Route path="/attention" element={<ErrorBoundary resetKey={resyncs} surface="attention"><AttentionScreen /></ErrorBoundary>} />
        <Route path="/agents" element={<ErrorBoundary resetKey={resyncs} surface="agents"><AgentsScreen /></ErrorBoundary>} />
        <Route path="/agents/:label" element={<ErrorBoundary resetKey={resyncs} surface="agents"><AgentsScreen /></ErrorBoundary>} />
        <Route path="/tasks" element={<ErrorBoundary resetKey={resyncs} surface="tasks"><TasksScreen /></ErrorBoundary>} />
        <Route path="/backlog" element={<BacklogRedirect />} />
        <Route path="/projects" element={<Navigate replace to="/work/projects" />} />
        <Route path="/work" element={<Navigate replace to="/work/projects" />} />
        <Route path="/work/:child" element={<ErrorBoundary resetKey={resyncs} surface="work"><WorkScreen /></ErrorBoundary>} />
        <Route path="/work/projects/:slug/files/:stage" element={<ErrorBoundary resetKey={resyncs} surface="work"><WorkScreen /></ErrorBoundary>} />
        <Route path="/work/:child/:slug" element={<ErrorBoundary resetKey={resyncs} surface="work"><WorkScreen /></ErrorBoundary>} />
        <Route path="/memory" element={<ErrorBoundary resetKey={resyncs} surface="memory"><MemoryScreen /></ErrorBoundary>} />
        <Route path="/extensions" element={<ErrorBoundary resetKey={resyncs} surface="extensions"><ExtensionsOverview /></ErrorBoundary>} />
        <Route path="/extensions/settings" element={<ErrorBoundary resetKey={resyncs} surface="extensions"><ExtensionsSettingsScreen /></ErrorBoundary>} />
        <Route path="/extensions/vocabulary" element={<ErrorBoundary resetKey={resyncs} surface="extensions"><VocabularyScreen /></ErrorBoundary>} />
        <Route path="/extensions/triggers/:slug/runs" element={<ErrorBoundary resetKey={resyncs} surface="extensions"><TriggerRunsScreen /></ErrorBoundary>} />
        {AREAS.flatMap((area) => area.routes).map((r) => (
          <Route key={r.path} path={r.path} element={<ErrorBoundary resetKey={resyncs} surface="extensions">{r.element}</ErrorBoundary>} />
        ))}
        <Route path="/extensions/:tab" element={<ErrorBoundary resetKey={resyncs} surface="extensions"><ExtensionsScreen /></ErrorBoundary>} />
        <Route path="/shell" element={<ErrorBoundary resetKey={resyncs} surface="shell"><ShellScreen /></ErrorBoundary>} />
        <Route path="/shell/:ids" element={<ErrorBoundary resetKey={resyncs} surface="shell"><ShellScreen /></ErrorBoundary>} />
        <Route path="/settings" element={<ErrorBoundary resetKey={resyncs} surface="settings"><SettingsScreen /></ErrorBoundary>} />
        <Route path="/settings/:group" element={<ErrorBoundary resetKey={resyncs} surface="settings"><SettingsScreen /></ErrorBoundary>} />
        {/* About shipped as temporary presentation scaffolding and was
        {/  removed; the
            product website carries this now. A stale bookmark or paired
            link into /about lands home rather than a blank route. */}
        <Route path="/about/*" element={<Navigate replace to="/" />} />
        <Route path="/help" element={<ErrorBoundary resetKey={resyncs} surface="help">{helpPage}</ErrorBoundary>} />
        <Route path="/help/:slug" element={<ErrorBoundary resetKey={resyncs} surface="help">{helpPage}</ErrorBoundary>} />
        <Route path="/gate" element={<ErrorBoundary resetKey={resyncs} surface="gate"><GateScreen /></ErrorBoundary>} />
        {/* Any path nothing else claims lands on Home. This is what `/r` and
            `/r/<token>` — where a paired phone sits — resolve to; without it
            <Routes> rendered nothing until Home was tapped. */}
        <Route path="*" element={<Navigate replace to="/" />} />
      </Routes>
    </CrossFade>
  );

  // The attention panel used to be this grid's right column — a 60/40
  // split that shoved `main` sideways whenever it opened. It's an
  // overlay now (attention/AttentionPanel.tsx), rendered fixed and
  // painted above everything below, so `main` no longer shares its row
  // with anything and needs no grid at all.
  if (onboardingStep && remote) {
    return (
      <TooltipProvider>
        <div className="flex h-full flex-col items-center justify-center gap-sm p-2xl text-center">
          <span className="text-heading text-fg">Still setting up</span>
          <span className="max-w-sm text-body text-fg-muted">
            This computer hasn't finished its first-run setup yet. Finish setup there, then come back here.
          </span>
        </div>
      </TooltipProvider>
    );
  }
  if (onboardingStep) {
    // The onboarding chrome replaces everything below TopBar (§12.1), which
    // used to mean it replaced this overlay too — a session that crashed
    // mid-onboarding (Windows install test) left a pending button ("Continue"
    // stuck on "continuing…") with nothing on screen ever saying why, because
    // the one thing in this file that notices "unreachable" and offers Retry
    // was unreachable from here. Same overlay every other screen already has.
    return (
      <TooltipProvider>
        <OnboardingScreen />
        <UnreachableOverlay />
      </TooltipProvider>
    );
  }

  return (
    // one horizontal line, everything hangs beneath it (shell brief):
    // the bar spans the FULL width, the rail begins below it
    <TooltipProvider>
    <div className="flex h-full flex-col bg-bg text-fg">
      <TopBar />
      <div className="flex min-h-0 flex-1 gap-sm px-sm pt-sm md:px-md md:pb-md md:pt-md">
        <NavRail />
        <main className="min-h-0 min-w-0 flex-1 overflow-hidden mb-sm pb-[var(--phone-tabbar-h,112px)] md:mb-0 md:pb-0">
          <CrossFade id={section} className="h-full" fadeIn={false}>
          <div className="flex h-full min-w-0 flex-col md:flex-row">
            {hasSplitNav ? (
              // Shell's children are the user's own shells, made at
              // runtime, so its column is its own component rendered as
              // the same chrome (design assumption 20); every other
              // child-bearing section reads the manifest instead.
              <NavSplit surface={section} defaultWidth={section === 'shell' ? 280 : 220}
                        title={section === 'shell' ? undefined : childSection?.label}
                        nav={section === 'shell' ? <ShellNav /> : <ChildNav />}
                        rail={section === 'shell' ? undefined : <ChildRail />}>
                {routedContent}
              </NavSplit>
            ) : routedContent}
          </div>
          </CrossFade>
        </main>
      </div>
      <VoiceBar />
      <UnreachableOverlay />
      <PhoneBottomChrome />
      <EdgeSwipe />
      <Toasts />
      <EchoRecheckNotice />
      <AttentionPanel />
      <GlobalOverlays />
      <TourOverlay />
      <SearchDialog />
      <FeedbackModule />
    </div>
    </TooltipProvider>
  );
}
