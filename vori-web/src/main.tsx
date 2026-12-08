import React, { Suspense } from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { CHECK_FOR_UPDATE, SESSION_VERSION, UPDATE_FETCH, UPDATE_STAGE, tauriEvent } from './app/desktop';
import { installExternalLinkFallback } from './app/externalLinks';
import { Loading } from './app/Loading';
import { connection, initConnection } from './connection/connection';
import { ErrorBoundary } from './components/ErrorBoundary';
import { installFixtures } from './fixtures';
import { FILM_REMOTE } from './fixtures/film';
import { installDispatcher } from './keys/dispatch';
import { startKeybindingSync } from './keys/sync';
import { startGlass } from './app/glass';
import { startThemeSync } from './store/themeSync';
import { isRemoteClient } from './remote/connect';
import { RemoteEndContext } from './remote/endContext';
import { PairGate } from './remote/PairGate';
import { useLive } from './store/live';
import { micIsMuted, useSession, useUpdates } from './store/slices';
import { useWiredStore } from './store/wired';
import './index.css';

// Lazy (remote-web-ui: unauthenticated payload): everything past the gate
// — every screen, every route string, attention, shell, the lot — sits
// behind this one dynamic import, so an unpaired visitor's entry chunk is
// the gate and nothing else. One Suspense boundary below covers BOTH the
// remote branch (App renders only once PairGate reaches `connected`) and
// the local/desktop branch (App renders immediately) — App is only ever
// referenced dynamically, so there is exactly one lazy chunk for it either
// way; a second, statically-imported reference for desktop would pull the
// whole app back into this entry chunk for remote visitors too.
// The VS Code panel's page: its own route outside the app's chrome, loaded
// lazily so nothing else pays for it (design T16, vori-vscode/PROTOCOL.md).
const IdeRoutes = React.lazy(() => import('./ide/IdeRoutes'));
const inIdeRoute = location.pathname.startsWith('/ide/');

const App = React.lazy(() => import('./app/App').then((m) => ({ default: m.App })));

// Fixtures exist only in dev builds and only via ?fixture= (frontend-arch §7).
const fixture = __FIXTURES_ENABLED__
  ? new URLSearchParams(location.search).get('fixture')
  : null;

// Remote (remote-web-ui R2): this bundle served by the remote server to a
// phone — off localhost, and either a pairing token in the URL or a
// credential from an earlier pairing on this origin. The pairing gate
// then owns the connection: it pairs, establishes the peer connection and
// binds the data channel; no socket is ever opened. On localhost (the
// desktop, R4) none of this runs and boot is exactly what it was.
// `isRemoteClient()` (remote/connect.ts) is the one place this is
// computed — App.tsx calls the same function, so the two can never drift.
const remote = !fixture && isRemoteClient();
// `remote-connected` previews what a remote-connected client's OWN screen
// looks like (RemoteSessionControls.tsx) without a real pairing — there is
// no PairGate to publish `RemoteEndContext` in fixture mode, so this
// fixture stands one up itself. No other fixture needs this.
const fixtureRemote = fixture === 'remote-connected' || fixture === 'film-phone-remote';

// The launch film's two pre-pairing phone frames render the REAL PairGate:
// bare `/r` (its entry screen, then the scanner) and `/r/<token>` (the
// passcode form). Dev-only, like every fixture.
const fixturePair = fixture === 'film-remote-scanner' || fixture === 'film-remote-passcode';

if (fixture) {
  installFixtures(fixture);
  if (fixture === 'film-remote-passcode') history.replaceState(null, '', `/r/${FILM_REMOTE.token}`);
} else if (remote) {
  initConnection(undefined, { start: false });
} else {
  initConnection();
}

// The one keydown listener (keybindings design §2.4). Handlers subscribe to
// action ids through useAction; none registers its own key listener.
installDispatcher();
startKeybindingSync();
startThemeSync();
startGlass();

// Desktop-shell integration, feature-detected — a browser tab has no
// __TAURI__ and skips this entirely. The global shortcut goes through the
// same act door as every other surface.
// WKWebView drops target=_blank; this catches any external link a component
// does not route itself. No-op outside the shell.
installExternalLinkFallback();

const tauriEv = tauriEvent();
if (tauriEv && !fixture) {
  tauriEv.listen('vori://toggle-mute', () => {
    connection?.act('mic_mute', { on: !micIsMuted(useSession.getState().data) });
  });
  // updates-and-distribution §2.5 — THE onboarding seam, and the whole of
  // it. Onboarding's native "Check for Update…" menu item emits this; the
  // page turns it into the one act, and nothing else crosses the
  // boundary. The answer arrives on the `updates` slice like any other,
  // never back through the shell.
  tauriEv.listen(CHECK_FOR_UPDATE, () => {
    connection?.act('update_check', {});
  });
  // §5.1 steps 1-2, the other direction: the shell downloaded (or failed
  // to verify) and says so. The Tauri side has no socket to the session,
  // so this is how `stage` reaches the slice that renders it.
  tauriEv.listen(UPDATE_STAGE, (event) => {
    const p = (event?.payload ?? {}) as { stage?: string; error?: string };
    if (!p.stage) return;
    connection?.act('update_stage', { stage: p.stage, error: p.error });
  });
  // §5.2 / §4.5 — the automatic path, and the ONLY place it starts.
  //
  // `auto_update` on is the consent: the update is fetched in the background
  // and applied at the next restart, and the person is told afterwards rather
  // than asked. It still goes through `update_fetch`, because that act is the
  // one door that checks the version against what is actually on offer — the
  // switch decides whether to ask, not whether to check.
  //
  // `background: true` is what makes the shell wait for a session that has
  // been quiet for 30 s before opening a socket, so an automatic download
  // never begins in the middle of a sentence. A fetch somebody pressed for
  // carries no such flag and starts at once.
  //
  // Deliberately not gated on `dismissed`: waving the chip away silences the
  // indication (§4.4), and with the switch on there is no indication to act
  // on — the consent was given once, in Settings.
  let attempted = '';
  useUpdates.subscribe((state) => {
    const u = state.data;
    if (state.version < 0 || !u.auto_update || !u.available) return;
    if (!u.latest || u.stage !== 'idle' || attempted === u.latest) return;
    attempted = u.latest;
    connection?.act('update_fetch', { version: u.latest }, (ok, _why, data) => {
      const agreed = (data as { version?: string } | null)?.version;
      // A refusal here is not shown: nobody pressed anything, and FR-5's
      // silence covers the automatic path. It is recorded on the slice by
      // the act's own ack and visible in the settings group if anyone looks.
      if (ok && agreed) tauriEv.emit(UPDATE_FETCH, { version: agreed, background: true });
    });
  });

  // §11.3, ON-39 — the other half of the About seam. The shell has no
  // socket of its own, so the page that just saw `hello.server.version`
  // is the one that has to say so. Guarded so a version already told
  // never fires twice; a real change (a restart onto a different build)
  // does.
  let sentSessionVersion = '';
  useWiredStore.subscribe((state) => {
    const version = state.server?.version ?? '';
    if (!version || version === sentSessionVersion) return;
    sentSessionVersion = version;
    tauriEv.emit(SESSION_VERSION, version);
  });

  // voice state → tray icon
  let lastActivity = '';
  useSession.subscribe((state) => {
    // the tray's face knows four states; a paused session reads as the
    // deaf one there — nothing heard, nothing said
    const activity = state.data.activity === 'paused' ? 'muted' : state.data.activity;
    if (activity !== lastActivity) {
      lastActivity = activity;
      tauriEv.emit('vori://activity', activity);
    }
  });
}

/**
 * The one boundary above everything (graceful-failure audit §1 #11):
 * VoiceBar, TopBar, NavRail and onboarding all sit outside every route
 * boundary App.tsx declares, so a throw in any of them — or a lazy chunk
 * 404ing after an engine restart — used to white-screen the whole page
 * with nothing on it. `resetKey={resyncs}` is the same idiom every route
 * boundary already uses: a resync asks the server for fresh state, and
 * clearing the crash at the same moment gives that fresh state somewhere
 * to land instead of re-throwing into a boundary that never reset.
 */
function Root() {
  const resyncs = useLive((s) => s.resyncs);
  return (
    // The remote client lives under `/r` (connect.ts keeps the address bar
    // there so a reload re-enters the gate, not the server's static `/`).
    // Rooting the router there makes `/r` the app's `/`, and lets every
    // in-app navigation keep the bar under `/r`.
    <BrowserRouter basename={remote ? '/r' : undefined}>
      <ErrorBoundary surface="app" resetKey={resyncs}>
        {/* No fallback UI (frontend rule: no invented spinners) — body and
            #root already paint the themed background before any script
            runs (index.html's inline theme script + index.css), so a null
            fallback is visually identical to the blank pre-mount page that
            was already there, on desktop and on the gate alike. */}
        <Suspense fallback={null}>
          {inIdeRoute ? <IdeRoutes />
            : remote ? <PairGate><App /></PairGate>
            : fixturePair ? <PairGate><App /></PairGate>
            : fixtureRemote ? <RemoteEndContext.Provider value={() => {}}><App /></RemoteEndContext.Provider>
            // onboarding design §4.4 (app-owns steps 7-8): the loading screen
            // covers the gate, the start and every restart so the local
            // branch's window never goes blank; it dismisses into the app
            // itself once the socket is live.
            : <Loading><App /></Loading>}
        </Suspense>
      </ErrorBoundary>
    </BrowserRouter>
  );
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>,
);
