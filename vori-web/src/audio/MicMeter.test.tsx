import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { connection } from '../connection/connection';
import { useLive } from '../store/live';
import { useMachine, useSession } from '../store/slices';
import { MicMeter } from './MicMeter';
import { levelToBar, stepLevel, STALE_MS, SILENCE_MS } from './useMicLevel';
import type { MachineAudioChoice } from './types';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn() } }));

const slice = (over: Partial<MachineAudioChoice> = {}): MachineAudioChoice => ({
  supported: true, why: '', inputs: [], outputs: [],
  selected: { input: null, output: null }, in_use: { input: null, output: null },
  fallback: {}, switching: false, blocked: null, audio_home: 'local', ...over,
});
const serve = (c: MachineAudioChoice | undefined, extra: object = {}) =>
  act(() => useMachine.getState().apply({ audio_choice: c, mic_permission: { state: 'granted', hint: '' }, ...extra } as never, 1));
const frame = (mic: number | null | undefined) =>
  act(() => useLive.setState({ level: { activity: 'listening', in: 0, out: 0, ...(mic === undefined ? {} : { mic }) } as never }));
const tick = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
const meter = () => screen.queryByRole('meter');
const now = () => Number(meter()!.getAttribute('aria-valuenow'));
const getUserMedia = vi.fn();

beforeEach(() => {
  vi.useFakeTimers();
  Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia }, configurable: true });
  useLive.setState({ level: null });
  useSession.setState((s) => ({ data: { ...s.data, activity: 'listening', mic_attention: 'voice', mic_muted: false } }));
  serve(slice());
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.clearAllMocks(); vi.unstubAllGlobals(); serve(undefined); });

describe('level mapping', () => {
  it('maps −60…0 dBFS onto the bar, with a floor', () => {
    expect(levelToBar(0)).toBe(0);
    expect(levelToBar(0.0005)).toBe(0);
    expect(levelToBar(1)).toBe(1);
    expect(levelToBar(0.01)).toBeCloseTo(1 / 3, 5);
  });
  it('attacks instantly and releases gradually', () => {
    expect(stepLevel(0.2, 0.9, 50)).toBe(0.9);
    const down = stepLevel(0.9, 0.1, 50);
    expect(down).toBeLessThan(0.9);
    expect(down).toBeGreaterThan(0.1);
  });
});

describe('MicMeter', () => {
  it('rises with a ramp of values and decays after a drop rather than snapping', () => {
    render(<MicMeter />);
    const seen: number[] = [];
    for (const v of [0.002, 0.01, 0.05, 0.3]) { frame(v); seen.push(now()); }
    expect(seen).toEqual([...seen].sort((a, b) => a - b));
    expect(new Set(seen).size).toBe(4);
    const peak = now();
    frame(0.0006); tick(50);
    const a = now();
    expect(a).toBeLessThan(peak);
    expect(a).toBeGreaterThan(0);
    frame(0.0006); tick(50);
    expect(now()).toBeLessThan(a);
    tick(1000); frame(0.0006);
    expect(now()).toBe(0);
  });

  it('labels the bar "Hearing you" over a speaking level only', () => {
    render(<MicMeter />);
    frame(0.002);
    expect(screen.queryByText('Hearing you')).toBeNull();
    frame(0.1);
    expect(screen.getByText('Hearing you')).toBeTruthy();
  });

  it('while a phone holds the audio: the phone caption, no bar, whatever mic says', () => {
    serve(slice({ audio_home: 'remote' }));
    render(<MicMeter />);
    frame(null);
    expect(meter()).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('Audio is on your phone right now.');
    frame(0.5);   // a stray number must still not draw the phone's level
    expect(meter()).toBeNull();
  });

  it('shows Switching… with an empty bar', () => {
    serve(slice({ switching: true }));
    render(<MicMeter />);
    frame(0.3);
    expect(now()).toBe(0);
    expect(screen.getByText('Switching…')).toBeTruthy();
  });

  it('says there is no signal after 1.5 s without a frame, and recovers on the next', () => {
    render(<MicMeter />);
    frame(0.1);
    tick(STALE_MS - 100);
    expect(screen.queryByText('No signal from this microphone')).toBeNull();
    tick(300);
    expect(screen.getByText('No signal from this microphone')).toBeTruthy();
    expect(now()).toBe(0);
    frame(0.1);
    expect(screen.queryByText('No signal from this microphone')).toBeNull();
    expect(now()).toBeGreaterThan(0);
  });

  it('says silence after 3 s of exact zero, with the permission hint when not granted', () => {
    serve(slice(), { mic_permission: { state: 'denied', hint: 'Allow the microphone in System Settings.' } });
    render(<MicMeter />);
    for (let t = 0; t < SILENCE_MS + 200; t += 100) { frame(0); tick(100); }
    expect(screen.getByText('This microphone is giving Ginu silence')).toBeTruthy();
    expect(screen.getByText('Allow the microphone in System Settings.')).toBeTruthy();
    frame(0.05);
    expect(screen.queryByText('This microphone is giving Ginu silence')).toBeNull();
  });

  it('does not show the permission hint when permission is granted', () => {
    serve(slice(), { mic_permission: { state: 'granted', hint: 'Allow the microphone in System Settings.' } });
    render(<MicMeter />);
    for (let t = 0; t < SILENCE_MS + 200; t += 100) { frame(0); tick(100); }
    expect(screen.getByText('This microphone is giving Ginu silence')).toBeTruthy();
    expect(screen.queryByText(/System Settings/)).toBeNull();
  });

  it('muted: dimmed with its caption, and still moving', () => {
    useSession.setState((s) => ({ data: { ...s.data, mic_muted: true } }));
    render(<MicMeter />);
    frame(0.1);
    expect(screen.getByText('Muted — the mic is still live for its name')).toBeTruthy();
    expect(now()).toBeGreaterThan(0);
    expect(meter()!.getAttribute('data-dimmed')).toBe('true');
    expect(screen.queryByText('Hearing you')).toBeNull();
  });

  it('names the default it fell back to', () => {
    serve(slice({ fallback: { input: 'AirPods mic was disconnected — using the system default (MacBook Microphone)' } }));
    render(<MicMeter />);
    frame(0.1);
    expect(screen.getByText(/using the system default \(MacBook Microphone\)/)).toBeTruthy();
    expect(meter()).not.toBeNull();
  });

  it('blocked: the server sentence and no bar', () => {
    serve(slice({ blocked: 'Text mode — there is no local audio.' }));
    render(<MicMeter />);
    expect(meter()).toBeNull();
    expect(screen.getByText('Text mode — there is no local audio.')).toBeTruthy();
  });

  it('renders nothing on a platform that reports supported: false', () => {
    serve(slice({ supported: false }));
    const { container } = render(<MicMeter />);
    frame(0.2);
    expect(container.firstChild).toBeNull();
  });

  it('with the slice absent: nothing until a level arrives, then a plain bar', () => {
    serve(undefined);
    const { container } = render(<MicMeter />);
    expect(container.firstChild).toBeNull();
    frame(undefined);   // an older backend's level has no mic
    expect(container.firstChild).toBeNull();
    frame(0.1);
    expect(meter()).not.toBeNull();
  });

  it('lights blocks left to right: green, then yellow, red last', () => {
    render(<MicMeter />);
    const leds = () => Array.from(meter()!.children) as HTMLElement[];
    const litZones = () => leds().filter((e) => e.dataset.lit === 'true').map((e) => e.dataset.zone);
    frame(0.0006); tick(50);
    expect(litZones()).toEqual([]);
    expect(leds().length).toBe(12);
    expect(leds().slice(-2).map((e) => e.dataset.zone)).toEqual(['red', 'red']);
    expect(leds()[0].dataset.zone).toBe('green');
    frame(1); tick(100);
    expect(litZones().length).toBe(12);
    expect(litZones()).toContain('yellow');
  });

  it('is accessible without announcing the level', () => {
    render(<MicMeter />);
    frame(0.1);
    const m = meter()!;
    expect(m.getAttribute('aria-label')).toBe('Microphone level');
    expect(m.getAttribute('aria-valuemin')).toBe('0');
    expect(m.getAttribute('aria-valuemax')).toBe('100');
    expect(m.closest('[aria-live]')).toBeNull();
  });

  it('never acts and never asks the browser for a microphone', () => {
    render(<MicMeter />);
    frame(0.1); tick(5000); frame(null);
    expect(connection.act).not.toHaveBeenCalled();
    expect(getUserMedia).not.toHaveBeenCalled();
  });
});
