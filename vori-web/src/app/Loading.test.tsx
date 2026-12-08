/** Loading.tsx (onboarding design §4.4): the minimum hold, and the
 *  dismissal at 'warming' rather than at 'models_ready'. Most of this file
 *  runs with no `__TAURI__`, so `useBoot()` never returns 'gate' there —
 *  the shell-gate describe block below is the one place that stands up a
 *  fake `__TAURI__` to exercise it. */
import { useEffect } from 'react';
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';
import { Loading } from './Loading';

const BASE_SESSION = useSession.getState().data;

function setModelsReady(ready: boolean) {
  useSession.getState().apply({ ...useSession.getState().data, models_ready: ready }, 1);
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  useLive.getState().setConn('connecting');
  useSession.getState().apply(BASE_SESSION, -1);
});

describe('Loading', () => {
  test('holds the loader for the minimum arrive duration even once ready', async () => {
    useLive.getState().setConn('live');
    setModelsReady(true);
    render(<Loading><div>the app</div></Loading>);

    expect(screen.queryByText('the app')).not.toBeInTheDocument();

    await act(async () => { await vi.advanceTimersByTimeAsync(399); });
    expect(screen.queryByText('the app')).not.toBeInTheDocument();

    await act(async () => { await vi.advanceTimersByTimeAsync(50); });
    expect(screen.getByText('the app')).toBeInTheDocument();
  });

  test('dismisses at warming — never waits for models_ready', async () => {
    useLive.getState().setConn('live');
    setModelsReady(false);
    render(<Loading><div>the app</div></Loading>);

    await act(async () => { await vi.advanceTimersByTimeAsync(400); });
    expect(screen.getByText('the app')).toBeInTheDocument();
  });

  test('stays on the loader while the socket is not live', async () => {
    useLive.getState().setConn('connecting');
    setModelsReady(false);
    render(<Loading><div>the app</div></Loading>);

    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.queryByText('the app')).not.toBeInTheDocument();
    expect(screen.getByText('starting Ginu')).toBeInTheDocument();
  });

  test('a drop after the app is live does not unmount it', async () => {
    let mounts = 0;
    function MountCounter() {
      useEffect(() => { mounts += 1; }, []);
      return <div>the app</div>;
    }

    useLive.getState().setConn('live');
    setModelsReady(true);
    render(<Loading><MountCounter /></Loading>);
    await act(async () => { await vi.advanceTimersByTimeAsync(400); });
    expect(screen.getByText('the app')).toBeInTheDocument();
    expect(mounts).toBe(1);

    // The whole reconnect cycle a real drop walks through — none of it
    // may unmount the child a second time.
    for (const next of ['reconnecting', 'connecting', 'syncing', 'live'] as const) {
      useLive.getState().setConn(next);
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(screen.getByText('the app')).toBeInTheDocument();
      expect(mounts).toBe(1);
    }
  });
});

test('unreachable connections expose the app recovery controls instead of holding the loader forever', async () => {
  useLive.getState().setConn('unreachable');
  render(<Loading><button>Stay on this machine</button></Loading>);
  await act(async () => { await vi.advanceTimersByTimeAsync(400); });
  expect(screen.getByRole('button', { name: 'Stay on this machine' })).toBeVisible();
  expect(useLive.getState().conn).toBe('unreachable');
});

describe('the loader shows failure as failure (graceful-failure audit §1 #10)', () => {
  function fakeFailedShell(reason: string, log_tail: string[],
    extra?: (cmd: string, args?: unknown) => unknown) {
    const invoke = vi.fn((cmd: string, args?: unknown) => {
      if (cmd === 'first_run_state') return Promise.resolve({ stage: 'failed', failure: { reason, log_tail } });
      const r = extra?.(cmd, args);
      return Promise.resolve(r);
    });
    (window as unknown as { __TAURI__?: unknown }).__TAURI__ = {
      core: { invoke },
      event: { listen: vi.fn(), emit: vi.fn() },
    };
    return { invoke };
  }

  afterEach(() => {
    delete (window as unknown as { __TAURI__?: unknown }).__TAURI__;
  });

  test('a failed shell gets a failed face and reason, not the thinking face', async () => {
    fakeFailedShell('claude CLI not found', ['line one', 'line two']);
    render(<Loading><div>the app</div></Loading>);
    await act(async () => { await Promise.resolve(); });
    // RED PROOF: revert `LoadingFace` to always use `activity="thinking"`
    // and the label back to `stage === 'warming' ? … : 'starting Ginu'`
    // unconditionally, and this line (and the next) go missing — the
    // screen keeps pulsing "starting Ginu" over a session that already
    // gave up.
    expect(screen.getByText('Ginu could not start')).toBeInTheDocument();
    expect(screen.queryByText('starting Ginu')).not.toBeInTheDocument();
    expect(screen.getByText('claude CLI not found')).toBeInTheDocument();
    expect(screen.getByText('line one')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open log' })).toBeInTheDocument();
  });

  test('Retry calls the shell’s own restart_session command', async () => {
    const { invoke } = fakeFailedShell('claude CLI not found', []);
    render(<Loading><div>the app</div></Loading>);
    await act(async () => { await Promise.resolve(); });
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(invoke).toHaveBeenCalledWith('restart_session');
  });

  test('Open log fetches the fuller tail from session_log_tail and shows it', async () => {
    const { invoke } = fakeFailedShell('claude CLI not found', ['short line'], (cmd) => {
      if (cmd === 'session_log_tail') return ['full line 1', 'full line 2'];
      return undefined;
    });
    render(<Loading><div>the app</div></Loading>);
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByText('short line')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Open log' }));
    await act(async () => { await Promise.resolve(); });
    expect(invoke).toHaveBeenCalledWith('session_log_tail', { lines: 200 });
    expect(screen.getByText('full line 1')).toBeInTheDocument();
    expect(screen.queryByText('short line')).not.toBeInTheDocument();
  });
});

describe('the desktop shell gate never latches "booted" during the pre-accept wait', () => {
  function fakeTauriShell(initialStage: 'gate' | 'starting' | 'ready') {
    // `useBoot()` and `Loading` each call `useShellStatus()` themselves — two
    // independent hook instances, each registering its own listener — so a
    // single captured callback would only ever notify whichever registered
    // last. Every 'vori://supervisor' listener gets the event, same as Tauri.
    const supervisors: Array<(event: { payload?: unknown }) => void> = [];
    const invoke = vi.fn(() => Promise.resolve({ stage: initialStage, failure: null }));
    (window as unknown as { __TAURI__?: unknown }).__TAURI__ = {
      core: { invoke },
      event: {
        listen: vi.fn((name: string, cb: (event: { payload?: unknown }) => void) => {
          if (name === 'vori://supervisor') supervisors.push(cb);
        }),
        emit: vi.fn(),
      },
    };
    return { fireSupervisor: (payload: unknown) => supervisors.forEach((cb) => cb({ payload })) };
  }

  afterEach(() => {
    delete (window as unknown as { __TAURI__?: unknown }).__TAURI__;
  });

  test('accepting never flashes the main app while the freshly spawned session is still connecting', async () => {
    const shell = fakeTauriShell('gate');
    render(<Loading><div>the app</div></Loading>);

    // The pre-accept gate: no socket exists yet, so this must be the
    // agreement screen, never the child Loading was handed.
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByRole('heading', { name: /before Ginu starts/i })).toBeInTheDocument();
    expect(screen.queryByText('the app')).not.toBeInTheDocument();

    // Let the minimum arrive hold lapse WHILE STILL ON THE GATE. This is
    // what exposes the regression: with the old, wider condition
    // (`stage !== 'starting'`), 'gate' itself satisfied it, so `booted`
    // latched true right here, well before any session existed. Once
    // `holding` also clears, only `booted` is left standing between the
    // socket and `children` — a bug this assertion can't see yet because
    // `stage === 'gate'` still short-circuits to the Gate screen directly,
    // regardless of `booted`.
    await act(async () => { await vi.advanceTimersByTimeAsync(400); });
    expect(screen.queryByText('the app')).not.toBeInTheDocument();

    // Accept resolves, the shell spawns a fresh session, and its supervisor
    // reports 'starting' — the new socket has not connected yet, so `conn`
    // is still whatever it was before (never 'live' here). `holding` is
    // already clear (above) and `stage` is no longer 'gate', so this is the
    // exact moment a wrongly-latched `booted` would hand `children` (the
    // main app) a session with no data in it yet.
    await act(async () => { shell.fireSupervisor({ stage: 'starting', failure: null }); });
    expect(screen.queryByText('the app')).not.toBeInTheDocument();

    // Only once the new session's socket actually comes up may the main
    // app appear.
    useLive.getState().setConn('live');
    setModelsReady(true);
    await act(async () => { shell.fireSupervisor({ stage: 'ready', failure: null }); });
    await act(async () => { await vi.advanceTimersByTimeAsync(400); });
    expect(screen.getByText('the app')).toBeInTheDocument();
  });
});
