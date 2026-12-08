/** Landing.tsx's Start button (onboarding design §7.2, ON-10): a pending
 *  TCC dialog is not a failure, but silence past a fixed 5s page-side
 *  timer needs to say what it's waiting on. No `__TAURI__` in this
 *  environment, so the `arm_audio` invoke itself is exercised by hand on
 *  the app — this covers the render path off `machine.mic_permission`.
 *
 *  Also R finding D: a signed-out CLI used to make Start conversation
 *  reach a real turn and crash there. `voice_enter` now refuses up front;
 *  this file covers the refusal landing on screen with a Sign In action. */
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useMachine, useSession, useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { Landing } from './Landing';

const mockAct = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: vi.fn(),
  },
}));

const BASE_MACHINE = useMachine.getState().data;
const BASE_SESSION = useSession.getState().data;
const BASE_SETTINGS = useSettings.getState().data;

function setMicPermission(state: 'unknown' | 'granted' | 'denied' | 'undetermined' | 'no_prompt') {
  useMachine.getState().apply({ ...BASE_MACHINE, mic_permission: { state, hint: '' } }, 1);
}

beforeEach(() => {
  vi.useFakeTimers();
  mockAct.mockReset();
  useWiredStore.setState({ ready: true, acts: null });
  // Every test below presses Start for real, so it needs the immediate
  // path (`modelsReady`) rather than the `starting` → effect handoff.
  useSession.getState().apply({ ...BASE_SESSION, models_ready: true } as never, 1);
});

afterEach(() => {
  vi.useRealTimers();
  useMachine.getState().apply(BASE_MACHINE, -1);
  useSession.getState().apply(BASE_SESSION, -1);
  useSettings.getState().apply(BASE_SETTINGS, -1);
  useWiredStore.setState({ ready: false, acts: null });
});

describe('Landing — an absent mic_permission never crashes the page (graceful-failure audit §1 #11)', () => {
  test('a raw store write with mic_permission missing entirely still renders (Landing’s own read-site guard)', () => {
    // `apply()`'s own opt-in default-merge (store/slices.test.ts) already
    // keeps this from happening through the normal write path — bypassing
    // it with a raw zustand `setState` isolates Landing's OWN `?.` guard
    // as the thing standing between this and a crash.
    useMachine.setState((s) => ({ ...s, data: { ...BASE_MACHINE, mic_permission: undefined as never } }));
    // RED PROOF: revert `micPermission?.state` (both occurrences) back to
    // `micPermission.state` and this throws — a `TypeError: Cannot read
    // properties of undefined (reading 'state')`, the exact crash the
    // audit traced to Landing.tsx:81 against an older engine.
    render(<MemoryRouter><Landing /></MemoryRouter>);
    expect(screen.getByText('Start conversation')).toBeInTheDocument();
  });
});

describe('Landing — pending TCC dialog copy', () => {
  test('says nothing extra while the mic state is unknown', async () => {
    render(<MemoryRouter><Landing /></MemoryRouter>);
    await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
    expect(screen.getByText('Start conversation')).toBeInTheDocument();
    expect(screen.queryByText(/waiting for the microphone permission dialog/)).not.toBeInTheDocument();
  });

  test('keeps showing Start conversation for the first 5s of an undetermined state', async () => {
    setMicPermission('undetermined');
    render(<MemoryRouter><Landing /></MemoryRouter>);
    await act(async () => { await vi.advanceTimersByTimeAsync(4999); });
    expect(screen.getByText('Start conversation')).toBeInTheDocument();
  });

  test('shows the pending-dialog copy once undetermined has held for 5s', async () => {
    setMicPermission('undetermined');
    render(<MemoryRouter><Landing /></MemoryRouter>);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(screen.getByText(/waiting for the microphone permission dialog/)).toBeInTheDocument();
  });

  test('drops the pending copy once the state resolves away from undetermined', async () => {
    setMicPermission('undetermined');
    render(<MemoryRouter><Landing /></MemoryRouter>);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(screen.getByText(/waiting for the microphone permission dialog/)).toBeInTheDocument();

    act(() => { setMicPermission('granted'); });
    expect(screen.getByText('Start conversation')).toBeInTheDocument();
  });
});

describe('Landing — a signed-out CLI refuses Start conversation up front (R finding D)', () => {
  function seedEngine(platform: string, availability: Array<{
    id: string; label: string; installed: boolean | null; auth: string; version: string; login?: string;
  }>) {
    useSettings.getState().apply({
      ...BASE_SETTINGS,
      engine: { ...BASE_SETTINGS.engine, platform, availability },
    } as never, 1);
  }

  function pressStart() {
    fireEvent.click(screen.getByText('Start conversation'));
  }

  test('a successful voice_enter shows no error at all', () => {
    mockAct.mockImplementation((act: string, _p: unknown, cb?: (ok: boolean, why?: string) => void) => {
      if (act === 'voice_enter') cb?.(true, 'voice mode');
    });
    render(<MemoryRouter><Landing /></MemoryRouter>);
    pressStart();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  test('a signed-out refusal shows the plain reason and a Sign in button', () => {
    seedEngine('claude', [
      { id: 'claude', label: 'Claude Code', installed: true, auth: 'unauthenticated',
        version: '2.1.0', login: 'claude auth login' },
    ]);
    mockAct.mockImplementation((act: string, _p: unknown, cb?: (ok: boolean, why?: string) => void) => {
      if (act === 'voice_enter') cb?.(false, 'Claude Code is signed out — sign in, then try again');
    });
    render(<MemoryRouter><Landing /></MemoryRouter>);
    pressStart();
    expect(screen.getByRole('alert')).toHaveTextContent(/claude code is signed out/i);

    fireEvent.click(screen.getByRole('button', { name: /^sign in$/i }));
    expect(mockAct).toHaveBeenCalledWith(
      'cli_login', { platform: 'claude' }, expect.any(Function),
    );
  });

  test('a refusal with no CLI info available shows the message but no dead Sign in button', () => {
    seedEngine('claude', []);
    mockAct.mockImplementation((act: string, _p: unknown, cb?: (ok: boolean, why?: string) => void) => {
      if (act === 'voice_enter') cb?.(false, 'could not start the conversation');
    });
    render(<MemoryRouter><Landing /></MemoryRouter>);
    pressStart();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^sign in$/i })).not.toBeInTheDocument();
  });

  test('a CLI with no known login command never gets a Sign in button either', () => {
    seedEngine('kiro', [
      { id: 'kiro', label: 'Kiro CLI', installed: true, auth: 'unknown', version: '1.0.0', login: '' },
    ]);
    mockAct.mockImplementation((act: string, _p: unknown, cb?: (ok: boolean, why?: string) => void) => {
      if (act === 'voice_enter') cb?.(false, 'could not start the conversation');
    });
    render(<MemoryRouter><Landing /></MemoryRouter>);
    pressStart();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^sign in$/i })).not.toBeInTheDocument();
  });
});

describe('Landing — the warm-up button shows real download progress', () => {
  beforeEach(() => {
    // Overrides the outer beforeEach's `models_ready: true` — these tests
    // press Start before the models are ready, which is the only way the
    // `starting` → "warming up…" state is ever seen at all.
    useSession.getState().apply({ ...BASE_SESSION, models_ready: false } as never, 1);
  });

  test('a static label before the download reports a total', () => {
    render(<MemoryRouter><Landing /></MemoryRouter>);
    fireEvent.click(screen.getByText('Start conversation'));
    expect(screen.getByText('warming up…')).toBeInTheDocument();
  });

  test('percent and bytes once the download is running, not a static label', () => {
    render(<MemoryRouter><Landing /></MemoryRouter>);
    fireEvent.click(screen.getByText('Start conversation'));
    act(() => {
      useSession.getState().apply({
        ...BASE_SESSION, models_ready: false,
        weights: {
          stage: 'downloading', done: 800_000_000, total: 1_600_000_000,
          eta_s: 60, total_bytes: 1_600_000_000, error: '',
        },
      } as never, 2);
    });
    expect(screen.getByText('warming up… 50% · 800 MB of 1.6 GB')).toBeInTheDocument();
    expect(screen.queryByText('warming up…')).not.toBeInTheDocument();
  });
});

describe('Landing — Start conversation gives up waiting once the weights error out (graceful-failure audit §1 #11)', () => {
  beforeEach(() => {
    // Overrides the outer beforeEach's `models_ready: true`, exactly like
    // the warm-up describe block above: this only shows up while still
    // waiting on the models.
    useSession.getState().apply({ ...BASE_SESSION, models_ready: false } as never, 1);
  });

  test('pulses "warming up…" while the download is still in flight', () => {
    render(<MemoryRouter><Landing /></MemoryRouter>);
    fireEvent.click(screen.getByText('Start conversation'));
    expect(screen.getByText('warming up…')).toBeInTheDocument();
    expect(mockAct).not.toHaveBeenCalled();
  });

  test('a weights error while waiting enters voice instead of pulsing forever', () => {
    render(<MemoryRouter><Landing /></MemoryRouter>);
    fireEvent.click(screen.getByText('Start conversation'));
    act(() => {
      useSession.getState().apply({
        ...BASE_SESSION, models_ready: false,
        weights: { stage: 'error', error: 'no connection' },
      } as never, 2);
    });
    // RED PROOF: revert `readyToEnter` back to bare `modelsReady` in the
    // waiting effect and this never fires — the button pulses "warming
    // up…" for good, which is exactly the bug this test exists to catch.
    expect(mockAct).toHaveBeenCalledWith('voice_enter', {}, expect.any(Function));
    expect(screen.queryByText('warming up…')).not.toBeInTheDocument();
  });

  test('pressing Start after a weights error enters voice at once, not another pulse', () => {
    useSession.getState().apply({
      ...BASE_SESSION, models_ready: false,
      weights: { stage: 'error', error: 'no connection' },
    } as never, 1);
    render(<MemoryRouter><Landing /></MemoryRouter>);
    fireEvent.click(screen.getByText('Start conversation'));
    expect(mockAct).toHaveBeenCalledWith('voice_enter', {}, expect.any(Function));
    expect(screen.queryByText('warming up…')).not.toBeInTheDocument();
  });
});

describe('Landing — no microphone gets an on-screen notice', () => {
  test('says nothing when the mic loaded fine', () => {
    render(<MemoryRouter><Landing /></MemoryRouter>);
    expect(screen.queryByText(/no microphone found/i)).not.toBeInTheDocument();
  });

  test('shows a clear notice when session.ears reports unavailable', () => {
    useSession.getState().apply({
      ...BASE_SESSION,
      ears: { status: 'unavailable', error: 'no default input device' },
    } as never, 1);
    render(<MemoryRouter><Landing /></MemoryRouter>);
    expect(screen.getByText(/no microphone found/i)).toBeInTheDocument();
  });
});

describe('Landing — no speech synthesiser gets an on-screen notice', () => {
  test('says nothing when the mouth loaded fine', () => {
    render(<MemoryRouter><Landing /></MemoryRouter>);
    expect(screen.queryByText(/voice isn't available/i)).not.toBeInTheDocument();
  });

  test('shows a clear notice when session.mouth reports unavailable', () => {
    useSession.getState().apply({
      ...BASE_SESSION,
      mouth: { status: 'unavailable', error: 'tts is absent — no implementation for windows-arm64 in this release' },
    } as never, 1);
    render(<MemoryRouter><Landing /></MemoryRouter>);
    expect(screen.getByText(/voice isn't available/i)).toBeInTheDocument();
  });
});

describe('Landing — the composer is one row', () => {
  // jsdom has no layout, so assert the structure that produces the row: the
  // send button is a flex sibling of the input, never absolutely positioned
  // (`.vori-pending-button { position: relative }` overrides `absolute`,
  // which is how it once dropped below the input).
  test('the send button sits beside the input in a flex row, not overlaid', () => {
    render(<MemoryRouter><Landing /></MemoryRouter>);
    const input = screen.getByPlaceholderText('type a message…');
    const send = screen.getByRole('button', { name: 'send' });
    expect(send.parentElement).toBe(input.parentElement);
    expect(input.parentElement).toHaveClass('flex');
    expect(send.className).not.toMatch(/\babsolute\b/);
    expect(input).toHaveClass('flex-1', 'min-w-0');
  });
});
