/**
 * Row 11.3's testable half: with `auto_update` off, nothing downloads until
 * a yes; with it on, the fetch starts on its own. `main.tsx:100-113` is the
 * ONLY place `update_fetch` is ever called without a person pressing
 * anything — this test exercises that exact subscription, not a stand-in
 * for it. `./app/App` and `./connection/connection` are mocked so the real
 * assertion (was `update_fetch` dispatched?) isn't drowned in the full app
 * tree or a real socket.
 */
import { act } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

// React 18 has no hook to silence its own internal logging of an error an
// ErrorBoundary catches (that's React 19's `onCaughtError`) — it calls
// `console.error` itself, twice, entirely separately from whatever the
// boundary's own `componentDidCatch` does. Mocked once, for the file, and
// never restored: restoring mid-file re-arms Vitest's own console→RPC
// forwarding right as this file's worker is about to tear down, which is
// what actually produced "Closing rpc while onUserConsoleLog was pending"
// below — a real call that outlives the file, not a stray log worth seeing.
vi.spyOn(console, 'error').mockImplementation(() => {});

const actSpy = vi.fn();

vi.mock('./app/App', () => ({ App: () => null }));
vi.mock('./connection/connection', () => ({
  connection: { act: (...args: unknown[]) => actSpy(...args) },
  initConnection: vi.fn(),
}));

function fakeTauriEvent() {
  return { listen: vi.fn(), emit: vi.fn() };
}

async function boot() {
  const tauri = fakeTauriEvent();
  (window as unknown as { __TAURI__?: unknown }).__TAURI__ = { event: tauri };
  document.body.innerHTML = '<div id="root"></div>';
  await import('./main');
  return { ...(await import('./store/slices')), tauri };
}

beforeEach(() => {
  vi.resetModules();
  actSpy.mockClear();
});

afterEach(() => {
  delete (window as unknown as { __TAURI__?: unknown }).__TAURI__;
  document.body.innerHTML = '';
});

describe('the root error boundary (graceful-failure audit §1 #11)', () => {
  test('a crash anywhere below it shows a fallback instead of white-screening the page', async () => {
    // `Loading` is swapped for a passthrough here on purpose: its own gate/
    // warming logic is Loading.test.tsx's job, and dragging it into this
    // test would only obscure what's actually being proven — that a throw
    // reaching main.tsx's root renders something instead of nothing.
    vi.doMock('./app/App', () => ({ App: () => { throw new Error('boom'); } }));
    vi.doMock('./app/Loading', () => ({ Loading: ({ children }: { children: unknown }) => children }));
    document.body.innerHTML = '<div id="root"></div>';
    await act(async () => { await import('./main'); });
    // RED PROOF: drop the <ErrorBoundary> wrapper `main.tsx`'s `Root` adds
    // around the Suspense tree and this becomes '' — React unmounts the
    // whole tree on an uncaught render error, leaving the page blank with
    // nothing in it to assert on.
    expect(document.body.textContent).toContain('hit an error and could not render');
    expect(document.body.textContent).toContain('boom');
  });
});

describe('the automatic update fetch (§4.5, §5.2) — the only place it starts', () => {
  test('auto_update off: an available newer version is never fetched', async () => {
    const { useUpdates } = await boot();
    const base = useUpdates.getState().data;
    useUpdates.getState().apply(
      { ...base, auto_update: false, available: true, latest: '0.2.0', current: '0.1.0', stage: 'idle' },
      1,
    );
    expect(actSpy).not.toHaveBeenCalled();
  });

  test('auto_update on: the version on offer is fetched, unprompted', async () => {
    const { useUpdates } = await boot();
    const base = useUpdates.getState().data;
    useUpdates.getState().apply(
      { ...base, auto_update: true, available: true, latest: '0.2.0', current: '0.1.0', stage: 'idle' },
      1,
    );
    expect(actSpy).toHaveBeenCalledTimes(1);
    expect(actSpy).toHaveBeenCalledWith('update_fetch', { version: '0.2.0' }, expect.any(Function));
  });

  test('auto_update on but nothing available: still nothing fetched', async () => {
    const { useUpdates } = await boot();
    const base = useUpdates.getState().data;
    useUpdates.getState().apply(
      { ...base, auto_update: true, available: false, latest: '', current: '0.1.0', stage: 'idle' },
      1,
    );
    expect(actSpy).not.toHaveBeenCalled();
  });

  test('the same version is not fetched twice on repeated slice updates', async () => {
    const { useUpdates } = await boot();
    const base = useUpdates.getState().data;
    useUpdates.getState().apply(
      { ...base, auto_update: true, available: true, latest: '0.2.0', current: '0.1.0', stage: 'idle' },
      1,
    );
    useUpdates.getState().apply(
      { ...base, auto_update: true, available: true, latest: '0.2.0', current: '0.1.0', stage: 'idle' },
      2,
    );
    expect(actSpy).toHaveBeenCalledTimes(1);
  });
});

describe('the session version reaches the shell (§11.3, ON-39) — row 6.4', () => {
  test('emits vori://session-version once the hello frame names one', async () => {
    const { tauri } = await boot();
    const { useWiredStore } = await import('./store/wired');
    useWiredStore.getState().setFromHello({}, [], [], { version: '0.2.0', commit: 'abc', machine: 'test' });
    expect(tauri.emit).toHaveBeenCalledWith('vori://session-version', '0.2.0');
  });

  test('never re-emits a version it already told the shell', async () => {
    const { tauri } = await boot();
    const { useWiredStore } = await import('./store/wired');
    useWiredStore.getState().setFromHello({}, [], [], { version: '0.2.0', commit: 'abc', machine: 'test' });
    useWiredStore.getState().setFromHello({ home: 1 }, [], [], { version: '0.2.0', commit: 'abc', machine: 'test' });
    expect(tauri.emit).toHaveBeenCalledTimes(1);
  });

  test('a version change after a restart is told again', async () => {
    const { tauri } = await boot();
    const { useWiredStore } = await import('./store/wired');
    useWiredStore.getState().setFromHello({}, [], [], { version: '0.2.0', commit: 'abc', machine: 'test' });
    useWiredStore.getState().setFromHello({}, [], [], { version: '0.3.0', commit: 'def', machine: 'test' });
    expect(tauri.emit).toHaveBeenCalledWith('vori://session-version', '0.3.0');
  });
});
