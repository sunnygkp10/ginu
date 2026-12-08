/**
 * ALLOWLISTED fixtures (frontend-arch §7). Each entry exists for exactly one
 * reason: a state that cannot be produced on demand against a live server.
 * Anything not in ALLOWED fails scripts/lint-fixtures.mjs. Production builds
 * compile this away (`__FIXTURES_ENABLED__` is false and main.tsx never
 * calls installFixtures).
 */

import { fixtureState, voiceFixture } from './states';
import { FILM_REMOTE } from './film';
import { applyPatch } from '../store/slices';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';
import { connection, initConnection, QueryError } from '../connection/connection';
import { useStage } from '../attention/stage';

export const ALLOWED = [
  // the four voice states, for VoiceBar and the face
  'voice-idle',
  'voice-listening',
  'voice-thinking',
  'voice-speaking',
  // error cases that a healthy live server cannot show
  'agent_crashed',
  'whisper_load_failed',
  'model_downloading',
  'server_unreachable',
  // remote connections (Settings › Connections): a live server only shows
  // these with an actual phone in hand — task/remotesettings
  'remote-waiting',
  'remote-connected',
  // relay design §5.5: a live server only shows these when the relay
  // itself is actually unwell or a real burn actually happened
  'remote-degraded',
  'remote-burned',
  // onboarding design §12.1: a live server whose first run is over never
  // shows these again
  'onboarding-gate',
  'onboarding-prereqs-missing',
  'onboarding-import',
  // device picker (Settings › Voice › Devices): a chosen device that is
  // unplugged — a healthy live server only shows it with real hardware moving
  'audio-choice-fallback',
  // the launch film's screen captures (film.ts): a live server only shows
  // these with a particular day's work behind it — and none may show real
  // work, so they are one invented project, fed to the real components
  'film-tasks-running',
  'film-tasks-done',
  'film-attention',
  'film-tasks-new-card',
  'film-home-thinking',
  'film-home-speaking',
  'film-home-listening',
  'film-home-speaking-again',
  'film-memory',
  'film-settings-engine',
  'film-phone-remote',
  'film-remote-open',
  'film-remote-scanner',
  'film-remote-passcode',
] as const;

export type FixtureName = (typeof ALLOWED)[number];

export function installFixtures(name: string): void {
  if (!(ALLOWED as readonly string[]).includes(name)) {
    useLive.getState().toast(`unknown fixture ${r_guard(name)}`, true);
    return;
  }
  const fx = fixtureState(name as FixtureName);
  for (const [slice, data] of Object.entries(fx.slices)) {
    applyPatch(slice, data, 1);
  }
  useWiredStore.getState().setFromHello(
    Object.fromEntries(Object.keys(fx.slices).map((s) => [s, 1])),
    fx.acts,
    ['level'],
    undefined,
    fx.queries ? Object.keys(fx.queries) : undefined,
  );
  if (name.startsWith('film-')) stubConnection(fx.queries ?? {});
  useLive.getState().setConn(fx.conn ?? 'live');
  if (name.startsWith('voice-') || name.startsWith('film-home-')) voiceFixture(name as FixtureName);
  if (fx.openAttention) useStage.getState().openPanel(false);
  if (name === 'film-remote-open') {
    useLive.getState().setPairing({ url: FILM_REMOTE.url, passcode: FILM_REMOTE.passcode });
  }
  if (name === 'remote-waiting') {
    useLive.getState().setPairing({ url: 'https://mac.local/r/tok123', passcode: '041732' });
  }
}

/** A fixture page has no socket, but screens still reach for `connection`
 *  (a category list on mount, a note's detail). The film fixtures stand up
 *  a connection that never opens and answers locally: queries come from the
 *  fixture's table (an unknown name or a thrown QueryError rejects exactly as
 *  the server would), and acts and commands are accepted and ignored — a
 *  capture never changes the example data. */
function stubConnection(table: Record<string, (params: Record<string, unknown>) => unknown>): void {
  initConnection(undefined, { start: false });
  const query = (name: string, params: Record<string, unknown> = {}) => {
    const handler = table[name];
    if (!handler) return Promise.reject(new QueryError('not_found', `no fixture for ${name}`));
    try {
      return Promise.resolve(handler(params));
    } catch (err) {
      return Promise.reject(err);
    }
  };
  Object.assign(connection, { query, act: () => 'fixture', command: () => 'fixture' });
}

// tiny helper so the toast above cannot interpolate an unchecked string oddly
function r_guard(s: string): string {
  return JSON.stringify(String(s).slice(0, 40));
}
