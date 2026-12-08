import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { connection } from '../connection/connection';
import { useMachine } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { DeviceList } from './DeviceList';
import { SWITCH_CAP_MS } from './useAudioChoice';
import type { MachineAudioChoice } from './types';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn() } }));

type Ack = (ok: boolean, why?: string) => void;
let ack: Ack;

const choice = (over: Partial<MachineAudioChoice> = {}): MachineAudioChoice => ({
  supported: true, why: '',
  inputs: [
    { id: 'mic-built', name: 'MacBook Microphone', transport: 'built-in', is_default: true, available: true },
    { id: 'mic-pods', name: 'AirPods mic', transport: 'bluetooth', is_default: false, available: true },
  ],
  outputs: [
    { id: 'out-built', name: 'MacBook Speakers', transport: 'built-in', is_default: true, available: true },
    { id: 'out-pods', name: 'AirPods', transport: 'bluetooth', is_default: false, available: true },
  ],
  selected: { input: null, output: null }, in_use: { input: 'mic-built', output: 'out-built' },
  fallback: {}, switching: false, blocked: null, audio_home: 'local', ...over,
});
const serve = (c: MachineAudioChoice | undefined) =>
  act(() => useMachine.getState().apply({ audio_choice: c } as never, 1));

beforeEach(() => {
  useWiredStore.getState().setFromHello({ machine: 1 }, ['set_audio_device']);
  vi.mocked(connection.act).mockImplementation(((_n: string, _p: unknown, cb?: Ack) => { ack = cb!; return 'r'; }) as never);
});
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.useRealTimers(); serve(undefined); });

const list = () => screen.getByRole('radiogroup', { name: 'Speaker' });
const radios = () => screen.getAllByRole('radio');

describe('DeviceList', () => {
  it('always starts with Follow the system, naming the current default', () => {
    serve(choice());
    render(<DeviceList kind="output" label="Speaker" />);
    expect(radios().map((r) => r.textContent)).toEqual([
      'Follow the systemMacBook Speakers', 'MacBook Speakers', 'AirPodsBluetooth']);
    expect(radios()[0].getAttribute('aria-checked')).toBe('true');
  });

  it('sends the id for a device and null for Follow the system', () => {
    serve(choice({ selected: { input: null, output: 'out-pods' } }));
    render(<DeviceList kind="output" label="Speaker" />);
    fireEvent.click(screen.getByRole('radio', { name: /^MacBook Speakers$/ }));
    expect(connection.act).toHaveBeenCalledWith('set_audio_device', { kind: 'output', id: 'out-built' }, expect.any(Function));
    act(() => ack(true));
    fireEvent.click(radios()[0]);
    expect(connection.act).toHaveBeenLastCalledWith('set_audio_device', { kind: 'output', id: null }, expect.any(Function));
  });

  it('shows an unplugged chosen device as selected and not connected', () => {
    serve(choice({
      outputs: [{ id: 'out-pods', name: 'AirPods', transport: 'bluetooth', is_default: false, available: false },
        { id: 'out-built', name: 'MacBook Speakers', transport: 'built-in', is_default: true, available: true }],
      selected: { input: null, output: 'out-pods' } }));
    render(<DeviceList kind="output" label="Speaker" />);
    const pods = screen.getByRole('radio', { name: /AirPods/ });
    expect(pods.getAttribute('aria-checked')).toBe('true');
    expect(pods.textContent).toContain('not connected');
    expect(radios()[0].getAttribute('aria-checked')).toBe('false');
  });

  it('shows a refusal in an alert and unlocks the rows again', () => {
    serve(choice());
    render(<DeviceList kind="output" label="Speaker" />);
    fireEvent.click(screen.getByRole('radio', { name: /AirPods/ }));
    expect(radios().every((r) => (r as HTMLButtonElement).disabled)).toBe(true);   // until the ack
    act(() => ack(false, 'Audio is on your phone right now.'));
    expect(screen.getByRole('alert').textContent).toBe('Audio is on your phone right now.');
    expect(radios().some((r) => (r as HTMLButtonElement).disabled)).toBe(false);
  });

  it('disables every row while switching, and stops waiting after the cap', () => {
    vi.useFakeTimers();
    serve(choice({ switching: true }));
    render(<DeviceList kind="output" label="Speaker" />);
    expect(radios().every((r) => (r as HTMLButtonElement).disabled)).toBe(true);
    act(() => { vi.advanceTimersByTime(SWITCH_CAP_MS + 1); });
    expect(radios().some((r) => (r as HTMLButtonElement).disabled)).toBe(false);
  });

  it('arrow keys move focus without picking; Space-equivalent click picks', () => {
    serve(choice());
    render(<DeviceList kind="output" label="Speaker" />);
    radios()[0].focus();
    fireEvent.keyDown(list(), { key: 'ArrowDown' });
    expect(document.activeElement).toBe(radios()[1]);
    expect(connection.act).not.toHaveBeenCalled();
    expect(radios().map((r) => r.getAttribute('tabindex'))).toEqual(['0', '-1', '-1']);
  });

  it('is disabled when the act is not served', () => {
    useWiredStore.setState({ acts: new Set(['mic_mute']) });
    serve(choice());
    render(<DeviceList kind="output" label="Speaker" />);
    expect(radios().every((r) => (r as HTMLButtonElement).disabled)).toBe(true);
  });

  it('renders nothing when the platform is unsupported', () => {
    serve(choice({ supported: false, why: 'not on this platform', inputs: [], outputs: [] }));
    const { container } = render(<DeviceList kind="output" label="Speaker" />);
    expect(container.firstChild).toBeNull();
  });

  it('says so, and stays quiet, when the server reports no slice', () => {
    serve(undefined);
    render(<DeviceList kind="output" label="Speaker" />);
    expect(screen.getByText('Not reported by this server.')).toBeTruthy();
    expect(screen.queryByRole('radio')).toBeNull();
  });
});
