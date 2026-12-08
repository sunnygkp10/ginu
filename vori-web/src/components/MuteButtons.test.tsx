/**
 * F6: the mic / speaker / pause buttons draw the tapped value and a spinner
 * at once, then settle on the Mac's ack, a refusal, a timeout, or a patch.
 */

import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { connection } from '../connection/connection';
import { useSession, useSettings } from '../store/slices';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';
import { MemoryRouter } from 'react-router-dom';
import { useMachine } from '../store/slices';
import { MuteButtons } from './VoiceBar';
import type { MachineAudioChoice } from '../audio/types';
import { CONTROL_ACK_TIMEOUT_MS, useControlOverlay } from './pendingAction';

const remote = vi.hoisted(() => ({ is: false }));
vi.mock('../remote/connect', async (orig) => ({ ...(await orig<object>()), isRemoteClient: () => remote.is }));
vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), wake: vi.fn() } }));

type Ack = (ok: boolean, why?: string, data?: unknown) => void;
let ack: Ack;

beforeEach(() => {
  vi.useFakeTimers();
  useControlOverlay.setState({}, true);
  useSession.setState((s) => ({ data: { ...s.data, paused: false, mic_muted: false, speaker_muted: false } }));
  useWiredStore.getState().setFromHello({ session: 1 }, ['mic_mute', 'speaker_mute', 'pause']);
  vi.mocked(connection.act).mockImplementation(((_n: string, _p: unknown, cb?: Ack) => {
    ack = cb!;
    return 'r-1';
  }) as never);
});
afterEach(() => { vi.useRealTimers(); vi.clearAllMocks(); });

const mic = () => screen.getByRole('button', { name: /microphone/ });

describe('optimistic controls', () => {
  it('shows the new label and a spinner before any frame arrives', () => {
    render(<MuteButtons />);
    fireEvent.click(mic());
    expect(mic().getAttribute('aria-label')).toBe('unmute microphone');
    expect(mic().getAttribute('aria-busy')).toBe('true');
    expect(connection.act).toHaveBeenCalledWith('mic_mute', { on: true }, expect.any(Function));
    expect(useSession.getState().data.mic_muted).toBe(false);   // the store itself is untouched
  });

  it('an ack with state applies it to the session and clears the spinner', () => {
    render(<MuteButtons />);
    fireEvent.click(mic());
    act(() => ack(true, 'named-only', { paused: false, mic_muted: true, speaker_muted: false }));
    expect(useSession.getState().data.mic_muted).toBe(true);
    expect(useControlOverlay.getState().mic_muted).toBeUndefined();
    expect(mic().getAttribute('aria-busy')).toBeNull();
    expect(mic().getAttribute('aria-label')).toBe('unmute microphone');
  });

  it('a refusal reverts and says why', () => {
    const toast = vi.spyOn(useLive.getState(), 'toast');
    render(<MuteButtons />);
    fireEvent.click(mic());
    act(() => ack(false, 'mic is busy'));
    expect(mic().getAttribute('aria-label')).toBe('mute microphone');
    expect(mic().getAttribute('aria-busy')).toBeNull();
    expect(toast).toHaveBeenCalledWith('mic is busy', true);
  });

  it('no ack within five seconds reverts', () => {
    render(<MuteButtons />);
    fireEvent.click(mic());
    act(() => { vi.advanceTimersByTime(CONTROL_ACK_TIMEOUT_MS - 1); });
    expect(mic().getAttribute('aria-busy')).toBe('true');
    act(() => { vi.advanceTimersByTime(2); });
    expect(mic().getAttribute('aria-label')).toBe('mute microphone');
    expect(mic().getAttribute('aria-busy')).toBeNull();
  });

  it('an old backend ack with no state waits for the session patch', () => {
    render(<MuteButtons />);
    fireEvent.click(mic());
    act(() => ack(true, 'named-only'));
    expect(mic().getAttribute('aria-busy')).toBe('true');
    act(() => useSession.setState((s) => ({ data: { ...s.data, mic_muted: true } })));
    expect(mic().getAttribute('aria-busy')).toBeNull();
    expect(mic().getAttribute('aria-label')).toBe('unmute microphone');
  });

  it('a later session patch beats the overlay, even a contrary one', () => {
    render(<MuteButtons />);
    fireEvent.click(mic());
    act(() => useSession.setState((s) => ({ data: { ...s.data, mic_muted: true, cpu_pct: 3 } })));
    expect(useControlOverlay.getState().mic_muted).toBeUndefined();
    act(() => useSession.setState((s) => ({ data: { ...s.data, mic_muted: false } })));
    expect(mic().getAttribute('aria-label')).toBe('mute microphone');
  });

  it('an unrelated session patch leaves the pending tap alone', () => {
    render(<MuteButtons />);
    fireEvent.click(mic());
    act(() => useSession.setState((s) => ({ data: { ...s.data, cpu_pct: 9 } })));
    expect(mic().getAttribute('aria-busy')).toBe('true');
  });
});

describe('quick device picker', () => {
  const choice = (over: Partial<MachineAudioChoice> = {}): MachineAudioChoice => ({
    supported: true, why: '',
    inputs: [{ id: 'mic-1', name: 'Desk mic', transport: 'usb', is_default: true, available: true }],
    outputs: [{ id: 'out-1', name: 'Desk speakers', transport: 'built-in', is_default: true, available: true }],
    selected: { input: null, output: null }, in_use: { input: 'mic-1', output: 'out-1' },
    fallback: {}, switching: false, blocked: null, audio_home: 'local', ...over,
  });
  const serve = (c: MachineAudioChoice | undefined) =>
    act(() => useMachine.getState().apply({ audio_choice: c } as never, 1));
  const setup = (wired = true) => {
    useWiredStore.getState().setFromHello({ session: 1, machine: 1 },
      ['mic_mute', 'speaker_mute', 'pause', ...(wired ? ['set_audio_device'] : [])]);
    serve(choice());
    return render(<MemoryRouter><MuteButtons /></MemoryRouter>);
  };
  const chevron = () => screen.queryByRole('button', { name: 'choose microphone and speaker' });
  afterEach(() => { remote.is = false; serve(undefined); });

  it('is shown locally and hidden on a remote client', () => {
    const { unmount } = setup();
    expect(chevron()).not.toBeNull();
    unmount();
    remote.is = true;
    setup();
    expect(chevron()).toBeNull();
  });

  it('is hidden when the act is unwired or the platform is unsupported', () => {
    const { unmount } = setup(false);
    expect(chevron()).toBeNull();
    unmount();
    setup();
    serve(choice({ supported: false }));
    expect(chevron()).toBeNull();
  });

  it('opens, lists both legs, picks, and closes on an outside pointerdown', () => {
    setup();
    fireEvent.click(chevron()!);
    expect(screen.getByRole('radiogroup', { name: 'Microphone' })).not.toBeNull();
    expect(screen.getByRole('radiogroup', { name: 'Speaker' })).not.toBeNull();
    fireEvent.click(screen.getByRole('radio', { name: /^Desk mic/ }));
    expect(connection.act).toHaveBeenCalledWith('set_audio_device', { kind: 'input', id: 'mic-1' }, expect.any(Function));
    fireEvent.pointerDown(document.body);
    act(() => { vi.advanceTimersByTime(1000); });
    expect(screen.queryByRole('radiogroup', { name: 'Microphone' })).toBeNull();
  });

  it('mounts the meter only while open and links to the Devices tab', () => {
    useLive.setState({ level: { mic: 0.1 } } as never);
    setup();
    expect(screen.queryByRole('meter')).toBeNull();
    fireEvent.click(chevron()!);
    expect(screen.getByRole('meter', { name: 'Microphone level' })).not.toBeNull();
    expect(screen.getByRole('link', { name: 'Sound settings' }).getAttribute('href'))
      .toBe('/settings/voice?tab=Devices');
    fireEvent.pointerDown(document.body);
    act(() => { vi.advanceTimersByTime(1000); });
    expect(screen.queryByRole('meter')).toBeNull();
  });

  it('puts Owner detection under the microphone list when a voiceprint exists', () => {
    const o = { available: true, active: true, protecting: true, preference: 'default', env_override: null, guest_open: false,
      can_record: true, record_blocker: null, print: { status: 'recorded', recorded_at: 1791000000, samples: 5 }, enrolment: null, notice: null };
    act(() => useSettings.getState().apply({ ...useSettings.getState().data, owner: o } as never, -1));
    useWiredStore.getState().setFromHello({ session: 1, machine: 1, settings: 1 }, ['mic_mute', 'speaker_mute', 'pause', 'set_audio_device', 'owner_set']);
    serve(choice());
    render(<MemoryRouter><MuteButtons /></MemoryRouter>);
    fireEvent.click(chevron()!);
    expect(screen.getByRole('switch', { name: 'Owner detection' })).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('link', { name: 'Re-record voiceprint' })).not.toBeNull();
  });

  it('shows a dot while either leg is on its fallback', () => {
    setup();
    expect(screen.queryByTestId('device-fallback-dot')).toBeNull();
    serve(choice({ fallback: { output: 'Desk speakers' } }));
    expect(screen.getByTestId('device-fallback-dot')).not.toBeNull();
  });
});
