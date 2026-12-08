/** Check now answers beside the button; See what's new answers in place. */
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useSession, useUpdates } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import whatsNew from '../../tours/whats-new.generated.json';

// The generated file follows CHANGELOG.md and is empty until a release is
// cut, so these tests supply one release with one tourable step.
vi.mock('../../tours/whats-new.generated.json', () => ({
  default: {
    versions: [{
      version: '1.0.0', date: '2026-01-01',
      steps: [{ text: 'Pick the model for each engine.', target: { surface: 'engine' }, category: 'Added' }],
    }],
  },
}));
import { UpdatesGroup } from './Updates';

const mockAct = vi.fn();
vi.mock('../../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() },
}));
vi.mock('../../scratchpad/MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div>{text}</div>,
}));

const BASE = useUpdates.getState().data;
const SESSION = useSession.getState().data;
let ver = 1;
const slice = (patch: Partial<typeof BASE>) =>
  act(() => { useUpdates.getState().apply({ ...useUpdates.getState().data, ...patch }, ++ver); });

/** What a finished check does: the slice moves. */
function answerWith(patch: Partial<typeof BASE>) {
  mockAct.mockImplementation((name: string) => {
    if (name === 'update_check') queueMicrotask(() => slice({ checked_at: '2026-10-06T10:00:00Z', ...patch }));
  });
}

const draw = () => render(<MemoryRouter><UpdatesGroup /></MemoryRouter>);
const press = async () => {
  fireEvent.click(screen.getByRole('button', { name: /check now/i }));
  await act(async () => { await Promise.resolve(); });
};

beforeEach(() => {
  mockAct.mockReset();
  useWiredStore.getState().setFromHello({ updates: 1 }, ['update_check', 'session_command'], [], undefined, []);
  slice({ current: '0.3.2', latest: '0.3.2' });
});
afterEach(() => {
  useUpdates.getState().apply(BASE, -1);
  useSession.getState().apply(SESSION, -1);
});

describe('Check now', () => {
  test('latest: a tick and the real version, kept until the next check', async () => {
    answerWith({ latest: '0.3.2', available: false });
    draw();
    expect(screen.queryByText(/latest version/)).toBeNull();
    await press();
    expect(screen.getByRole('status').textContent).toContain("You're on the latest version (0.3.2)");
    expect(screen.getByText('✓')).toBeTruthy();
    // an unrelated slice change does not wipe it
    slice({ auto_update: true });
    expect(screen.getByText(/latest version \(0\.3\.2\)/)).toBeTruthy();
  });

  test('update available: names the version', async () => {
    answerWith({ latest: '0.4.0', available: true, notes: 'n' });
    draw();
    await press();
    expect(screen.getAllByRole('status')[0].textContent).toBe('0.4.0 is available');
    expect(screen.queryByText(/latest version/)).toBeNull();
    expect(screen.getByRole('button', { name: /install now/i })).toBeTruthy();
  });

  test('failure keeps the CHECK_FAILED sentence in the same spot', async () => {
    answerWith({ check_error: 'HTTP 502' });
    draw();
    await press();
    expect(screen.getByText("couldn't reach the update service")).toBeTruthy();
    expect(screen.queryByText(/latest version/)).toBeNull();
  });

  test('a newer release with no artefact for this platform is not "latest" and not a failure', async () => {
    answerWith({ latest: '0.4.0', available: false });
    draw();
    await press();
    expect(screen.getByRole('status').textContent).toBe("Updates for this platform aren't published yet");
    expect(screen.queryByText(/latest version/)).toBeNull();
    expect(screen.queryByText(/couldn't reach/)).toBeNull();
  });

  test('the button spins while pending', async () => {
    mockAct.mockImplementation(() => {});
    draw();
    await press();
    const btn = screen.getByRole('button', { name: /check/i });
    expect(btn.querySelector('.vori-button-spinner')).not.toBeNull();
    expect(screen.queryByText(/latest version/)).toBeNull();
  });
});

describe("See what's new", () => {
  const newest = (whatsNew as { versions: { version: string }[] }).versions
    .map((v) => v.version).sort().at(-1)!;
  const tourSlot = (seen: string) => act(() => {
    useSession.getState().apply({ ...SESSION, tour: { active: false, offer: false, seen: { 'whats-new': seen } } } as never, ++ver);
  });
  const tourCalls = () => mockAct.mock.calls.filter((c) => c[0] === 'session_command');

  test('nothing to tour: an inline note, no tour, release notes stay visible', () => {
    slice({ current: newest, latest: newest, notes: 'the release notes' });
    tourSlot(newest);
    draw();
    fireEvent.click(screen.getByRole('button', { name: /see what.s new/i }));
    expect(screen.getByText('Nothing new since you last looked')).toBeTruthy();
    expect(screen.getByText('the release notes')).toBeTruthy();
    expect(tourCalls()).toEqual([]);
  });

  test('release notes render without their tour tags', () => {
    slice({ current: newest, latest: newest, notes: '- Faster recognition. <!-- tour: engine -->' });
    tourSlot(newest);
    draw();
    fireEvent.click(screen.getByRole('button', { name: /see what.s new/i }));
    expect(screen.getByText('- Faster recognition.')).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/tour:|<!--/);
  });

  test('something to tour: starts it, no note', () => {
    slice({ current: newest, latest: newest });
    tourSlot('0.0.0');
    draw();
    fireEvent.click(screen.getByRole('button', { name: /see what.s new/i }));
    expect(screen.queryByText(/Nothing new since/)).toBeNull();
    expect(tourCalls().map((c) => c[1].arg)).toEqual(['whats-new']);
  });
});

describe('the running version', () => {
  const shellIs = (version: string) => {
    (window as unknown as { __TAURI__?: unknown }).__TAURI__ = {
      event: { listen: vi.fn(), emit: vi.fn() },
      core: { invoke: vi.fn(async (cmd: string) => (cmd === 'app_version' ? version : undefined)) },
    };
  };
  afterEach(() => { delete (window as unknown as { __TAURI__?: unknown }).__TAURI__; });

  test('comes from the shell, not from an attached session still on the old build', async () => {
    shellIs('0.3.3');
    slice({ current: '0.3.2' });
    draw();
    await act(async () => { await Promise.resolve(); });
    const running = screen.getByText('running').parentElement as HTMLElement;
    expect(running.textContent).toContain('0.3.3');
    expect(running.textContent).not.toContain('0.3.2');
    expect(screen.getByText(/attached from a terminal/)).toBeTruthy();
  });

  test('in a browser tab it falls back to the session', () => {
    slice({ current: '0.3.2' });
    draw();
    expect((screen.getByText('running').parentElement as HTMLElement).textContent).toContain('0.3.2');
    expect(screen.queryByText(/attached from a terminal/)).toBeNull();
  });
});
