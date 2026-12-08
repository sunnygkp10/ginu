/**
 * ConnBadge's live-state text: "syncing" or nothing. Link lag and
 * staleness are measured but never printed (the strip height is fixed).
 */

import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useLive } from '../store/live';
import { connection } from '../connection/connection';
import { liveBadgeText, UnreachableOverlay } from './VoiceBar';

vi.mock('../connection/connection', () => ({ connection: { wake: vi.fn() } }));

describe('ConnBadge live-state text', () => {
  it('says nothing when nothing is syncing', () => {
    expect(liveBadgeText([])).toBeNull();
  });

  it('says "syncing" while slices catch up', () => {
    expect(liveBadgeText(['agents'])).toBe('syncing');
  });
});

/**
 * prereqflip: prerequisites unmet loops the app between the Prereqs screen
 * and "machine unreachable". Root cause — the session is briefly live (long
 * enough to publish `onboarding.step: 'prereqs'`), then the backend restarts
 * (crash-loop or a deliberate retry) and the socket watchdog eventually
 * gives up. `Stage::Starting`/`Stage::Gate` mean the backend was never
 * confirmed up on THIS span, so a watchdog timeout during that span is not
 * "a backend that was expected to be up and isn't" — it's the normal shape
 * of still-starting-up, and the overlay must stay off the whole time the
 * Prereqs/Gate screen owns the window. Only once the shell has reported
 * `ready` (or given up outright, `failed`) has a backend actually been
 * promised, so a later drop is real news.
 */
describe('UnreachableOverlay gates on the shell stage', () => {
  function fakeTauriShell(stage: 'gate' | 'starting' | 'ready' | 'failed') {
    (window as unknown as { __TAURI__?: unknown }).__TAURI__ = {
      core: { invoke: vi.fn(() => Promise.resolve({ stage, failure: null })) },
      event: { listen: vi.fn(), emit: vi.fn() },
    };
  }

  afterEach(() => {
    vi.restoreAllMocks();
    delete (window as unknown as { __TAURI__?: unknown }).__TAURI__;
    useLive.getState().setConn('connecting');
  });

  test('stays hidden while the shell is still starting (prereqs owns the window)', async () => {
    fakeTauriShell('starting');
    render(<UnreachableOverlay />);
    await act(async () => { await Promise.resolve(); });

    act(() => { useLive.getState().setConn('unreachable'); });
    expect(screen.queryByText(/unreachable/)).not.toBeInTheDocument();
  });

  test('stays hidden on the pre-accept gate too', async () => {
    fakeTauriShell('gate');
    render(<UnreachableOverlay />);
    await act(async () => { await Promise.resolve(); });

    act(() => { useLive.getState().setConn('unreachable'); });
    expect(screen.queryByText(/unreachable/)).not.toBeInTheDocument();
  });

  test('shows once the shell has reached ready and then drops', async () => {
    fakeTauriShell('ready');
    render(<UnreachableOverlay />);
    await act(async () => { await Promise.resolve(); });

    act(() => { useLive.getState().setConn('unreachable'); });
    expect(screen.getByText(/unreachable/)).toBeInTheDocument();
  });

  test('shows for a real crash-loop failure', async () => {
    fakeTauriShell('failed');
    render(<UnreachableOverlay />);
    await act(async () => { await Promise.resolve(); });

    act(() => { useLive.getState().setConn('unreachable'); });
    expect(screen.getByText(/unreachable/)).toBeInTheDocument();
  });

  test('shows in a plain browser tab, which has no shell to ask at all', async () => {
    render(<UnreachableOverlay />);
    await act(async () => { await Promise.resolve(); });

    act(() => { useLive.getState().setConn('unreachable'); });
    expect(screen.getByText(/unreachable/)).toBeInTheDocument();
  });

  test('keeps retry mounted and busy through connecting, then enables it on failure', () => {
    useLive.getState().setConn('unreachable');
    vi.spyOn(connection, 'wake').mockImplementation(() => useLive.getState().setConn('connecting'));
    render(<UnreachableOverlay />);
    const retry = screen.getByRole('button', { name: 'Retry' });
    fireEvent.click(retry);
    expect(screen.getByRole('button', { name: 'Retry' })).toBe(retry);
    expect(retry).toHaveAttribute('aria-busy', 'true');
    expect(retry).toBeDisabled();
    act(() => { useLive.getState().setConn('syncing'); });
    expect(retry).toHaveAttribute('aria-busy', 'true');
    act(() => { useLive.getState().setConn('unreachable'); });
    expect(retry).toBeEnabled();
    expect(retry).not.toHaveAttribute('aria-busy');
  });
});
