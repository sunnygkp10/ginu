/**
 * The loading screen (onboarding design §4.4, app-owns steps 7-8): covers
 * every start and every restart so the window never goes blank. Rendered
 * by `main.tsx` around `<App/>` for the local branch only — the remote
 * branch has its own `PairGate`, which is the same idea for a different
 * transport.
 *
 * `useBoot()` is the one thing other surfaces should read (the landing's
 * Start button takes it too, §4.5/D10): `'gate'` before an accepted
 * agreement exists (the shell's own `first_run_state`, ahead of any
 * session); `'starting'` while the socket is not yet live; `'warming'`
 * once it is live but `models_ready` has not flipped; `'ready'` once it
 * has. The loader **dismisses at `'warming'`** — D7, the socket gates the
 * app, not the models — so "warming up" is only ever seen for whatever is
 * left of the minimum hold once the socket comes up fast.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { inDesktopShell, tauriCore, tauriEvent } from './desktop';
import { Button } from '../components/Button';
import { Face, Plinth } from '../components/Face';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';
import { Gate } from '../screens/onboarding/Gate';

export type BootStage = 'gate' | 'starting' | 'warming' | 'ready';

export interface ShellFailure {
  reason: string;
  log_tail: string[];
}

export interface ShellStatus {
  stage: 'gate' | 'starting' | 'ready' | 'failed';
  failure: ShellFailure | null;
}

/** The shell's own view, fetched once and kept live off `vori://supervisor`
 *  (§3.4). `null` in a browser tab, where there is no shell to ask — the
 *  page then behaves exactly as it did before onboarding existed.
 *
 *  Exported: `UnreachableOverlay` (`components/VoiceBar.tsx`) reads
 *  `failure?.reason` too, so a crash that happens well past the loader —
 *  deep in onboarding, or anywhere else the overlay covers — still names
 *  itself instead of just going quiet. */
export function useShellStatus(): ShellStatus | null {
  const [status, setStatus] = useState<ShellStatus | null>(null);
  useEffect(() => {
    if (!inDesktopShell()) return;
    let live = true;
    const apply = (raw: unknown) => {
      const s = raw as Partial<ShellStatus> | undefined;
      if (live && s?.stage) setStatus({ stage: s.stage, failure: s.failure ?? null });
    };
    tauriCore()?.invoke('first_run_state').then(apply).catch(() => { /* older shell */ });
    tauriEvent()?.listen('vori://supervisor', (event) => apply(event.payload));
    return () => { live = false; };
  }, []);
  return status;
}

/** `'gate' | 'starting' | 'warming' | 'ready'` — see the module doc. */
export function useBoot(): BootStage {
  const shell = useShellStatus();
  const conn = useLive((s) => s.conn);
  const modelsReady = useSession((s) => s.data.models_ready);
  if (shell?.stage === 'gate') return 'gate';
  if (conn !== 'live') return 'starting';
  if (modelsReady !== true) return 'warming';
  return 'ready';
}

const FALLBACK_ARRIVE_MS = 400;
const FALLBACK_EXIT_MS = 150;

function durationMs(varName: string, fallback: number): number {
  if (typeof document === 'undefined') return fallback;
  const raw = getComputedStyle(document.documentElement).getPropertyValue(varName).trim();
  const ms = raw.endsWith('ms') ? parseFloat(raw) : raw.endsWith('s') ? parseFloat(raw) * 1000 : NaN;
  return Number.isFinite(ms) ? ms : fallback;
}

const SESSION_LOG_LINES = 200;

/**
 * graceful-failure audit §1 #10: this used to keep the animated
 * `thinking` face and "starting Ginu"/"warming up" on screen even once the
 * shell reported `failed` — a session that will never come back on its own
 * read exactly like one still booting. `failed` gets its own face (the same
 * `✕‿✕` muted glyph `UnreachableOverlay` already uses for "this machine is
 * gone"), its own label, and the two commands the shell already exposes for
 * this moment: **Retry** (`restart_session`) and **Open log**
 * (`session_log_tail` — there is no live socket to ask `session.log`
 * through yet, so this goes straight to the shell's own copy).
 */
function LoadingFace({ label, failure }: { label: string; failure: ShellFailure | null }) {
  const failed = failure !== null;
  const [restarting, setRestarting] = useState(false);
  const [loadingLog, setLoadingLog] = useState(false);
  const [fullLog, setFullLog] = useState<string[] | null>(null);

  const retry = () => {
    setRestarting(true);
    tauriCore()!.invoke('restart_session')
      .catch(() => { /* the failure screen itself is the report */ })
      .finally(() => setRestarting(false));
  };

  const openLog = () => {
    setLoadingLog(true);
    tauriCore()!.invoke('session_log_tail', { lines: SESSION_LOG_LINES })
      .then((lines) => { if (Array.isArray(lines)) setFullLog(lines as string[]); })
      .catch(() => { /* nothing more to show than the reason already on screen */ })
      .finally(() => setLoadingLog(false));
  };

  const activity = failed ? 'muted' : 'thinking';
  return (
    <div className="flex h-full flex-col items-center justify-center gap-md bg-bg px-2xl text-center">
      <Face activity={activity} role="title" />
      <Plinth activity={activity} />
      <span className="font-mono text-body text-fg-muted">{failed ? 'Ginu could not start' : label}</span>
      {failure && (
        <div className="flex max-w-md flex-col items-center gap-sm">
          <span className="text-body" style={{ color: 'var(--error)' }}>{failure.reason}</span>
          <div className="flex flex-col gap-2xs">
            {(fullLog ?? failure.log_tail.slice(-6)).map((line, i) => (
              <span key={i} className="font-mono text-body text-fg-faint">{line}</span>
            ))}
          </div>
          <div className="flex gap-sm pt-2xs">
            <Button pending={restarting} variant="primary" disabled={restarting} onClick={retry}>
              {restarting ? 'restarting…' : 'Retry'}
            </Button>
            <Button pending={loadingLog} variant="secondary" disabled={loadingLog || fullLog !== null} onClick={openLog}>
              {loadingLog ? 'opening…' : fullLog !== null ? 'log opened' : 'Open log'}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

export function Loading({ children }: { children: ReactNode }) {
  const stage = useBoot();
  const unreachable = useLive((state) => state.conn === 'unreachable');
  const shell = useShellStatus();
  const [holding, setHolding] = useState(true);
  const startedAt = useRef(performance.now());
  // This component's only job is the FIRST boot. Once the socket has been
  // live once, a later drop is the reconnect ladder's problem, not the
  // loader's — latched, not re-derived from `stage`, so a reconnect after
  // that point can never again satisfy `stage === 'starting'` and blank the
  // app behind the boot face (the fault found: it replaced the whole app for
  // every post-boot reconnect).
  //
  // Only 'warming'/'ready' latch this — NOT "anything but starting". `stage`
  // reads 'gate' for the whole pre-accept window (no socket exists yet at
  // all, so `conn` is never checked), and `stage !== 'starting'` is true
  // there too: the old condition flipped `booted` true the instant the Gate
  // screen first mounted, long before any session existed. Accepting then
  // spawns a fresh session and `stage` drops back to 'starting' while it
  // connects — the socket layer's job, so `useBoot()` is right to report it
  // — but with `booted` already (wrongly) latched, `dismissed` below ignored
  // that and handed `children` a session with no data yet, which is what
  // showed the main app (with nothing in it) for however long the new
  // session took to come up, before onboarding's own step patch arrived and
  // corrected the route.
  const [booted, setBooted] = useState(false);
  useEffect(() => {
    if (!booted && (stage === 'warming' || stage === 'ready')) setBooted(true);
  }, [stage, booted]);

  useEffect(() => {
    const remaining = Math.max(0, durationMs('--dur-arrive', FALLBACK_ARRIVE_MS) - (performance.now() - startedAt.current));
    const t = setTimeout(() => setHolding(false), remaining);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, at mount
  }, []);

  if (stage === 'gate') return <Gate />;

  // Dismissed at 'warming' or 'ready' (D7) — never held for models_ready —
  // but never before the minimum hold either, so a boot that happens to
  // finish in a handful of milliseconds does not flash the loader. Once
  // `booted`, stays dismissed regardless of `stage` — a reconnect's own
  // status (ConnBadge) is the surface for that, not this one.
  // Let the existing unreachable overlay offer its explicit recovery
  // action, including a refused saved-machine binding. Never mark it live.
  const dismissed = (booted || stage !== 'starting' || unreachable) && !holding;
  if (dismissed) return <>{children}</>;

  return (
    <div className="h-full transition-opacity" style={{ transitionDuration: `${durationMs('--dur-exit', FALLBACK_EXIT_MS)}ms` }}>
      <LoadingFace
        label={stage === 'warming' ? 'warming up' : 'starting Ginu'}
        failure={shell?.stage === 'failed' ? shell.failure : null}
      />
    </div>
  );
}
