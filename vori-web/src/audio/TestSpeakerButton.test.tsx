import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { connection } from '../connection/connection';
import { useMachine } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { PLAYING_MS, TestSpeakerButton } from './TestSpeakerButton';
import type { MachineAudioChoice } from './types';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn() } }));

type Ack = (ok: boolean, why?: string) => void;
let ack: Ack;

const slice = (over: Partial<MachineAudioChoice> = {}): MachineAudioChoice => ({
  supported: true, why: '', inputs: [], outputs: [],
  selected: { input: null, output: null }, in_use: { input: null, output: null },
  fallback: {}, switching: false, blocked: null, audio_home: 'local', ...over,
});
const serve = (c: MachineAudioChoice | undefined) =>
  act(() => useMachine.getState().apply({ audio_choice: c } as never, 1));
const btn = () => screen.getByRole('button') as HTMLButtonElement;

beforeEach(() => {
  vi.useFakeTimers();
  useWiredStore.getState().setFromHello({ machine: 1 }, ['test_speaker', 'set_audio_device']);
  vi.mocked(connection.act).mockImplementation(((_n: string, _p: unknown, cb?: Ack) => { ack = cb!; return 'r'; }) as never);
  serve(slice());
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.clearAllMocks(); serve(undefined); });

describe('TestSpeakerButton', () => {
  it('sends exactly one test_speaker, and a second click while Playing… sends nothing', () => {
    render(<TestSpeakerButton />);
    expect(btn().textContent).toBe('Play test sound');
    fireEvent.click(btn());
    expect(connection.act).toHaveBeenCalledTimes(1);
    expect(connection.act).toHaveBeenCalledWith('test_speaker', {}, expect.any(Function));
    act(() => ack(true));
    expect(btn().textContent).toBe('Playing…');
    fireEvent.click(btn());
    expect(connection.act).toHaveBeenCalledTimes(1);
  });

  it('returns to "Play test sound" after the tone and the margin, not before', () => {
    render(<TestSpeakerButton />);
    fireEvent.click(btn());
    act(() => ack(true));
    // the plan's number, written out: 0.8 s tone + 0.5 s margin
    expect(PLAYING_MS).toBe(1300);
    act(() => { vi.advanceTimersByTime(1290); });
    expect(btn().textContent).toBe('Playing…');
    act(() => { vi.advanceTimersByTime(20); });
    expect(btn().textContent).toBe('Play test sound');
    fireEvent.click(btn());
    expect(connection.act).toHaveBeenCalledTimes(2);
  });

  it('a refusal is shown in an alert, re-enables the button and starts no timer', () => {
    render(<TestSpeakerButton />);
    fireEvent.click(btn());
    act(() => ack(false, 'No speaker is open yet.'));
    expect(screen.getByRole('alert').textContent).toBe('No speaker is open yet.');
    expect(btn().disabled).toBe(false);
    expect(btn().textContent).toBe('Play test sound');
    expect(vi.getTimerCount()).toBe(0);
    fireEvent.click(btn());
    expect(screen.queryByRole('alert')).toBeNull();   // cleared by the next press
  });

  it.each([
    ['switching', { switching: true }],
    ['a phone holds the audio', { audio_home: 'remote' as const }],
    ['blocked', { blocked: 'Text mode — there is no local audio.' }],
  ])('is disabled while %s, with the reason as its tooltip', (_n, over) => {
    serve(slice(over));
    render(<TestSpeakerButton />);
    expect(btn().disabled).toBe(true);
    expect(btn().title).not.toBe('');
    fireEvent.click(btn());
    expect(connection.act).not.toHaveBeenCalled();
  });

  it('is disabled when the act is not served', () => {
    useWiredStore.setState({ acts: new Set(['mic_mute']) });
    render(<TestSpeakerButton />);
    expect(btn().disabled).toBe(true);
  });

  it('is disabled, not missing, when the server reports no slice', () => {
    serve(undefined);
    render(<TestSpeakerButton />);
    expect(btn().disabled).toBe(true);
  });

  it('renders nothing when the platform reports supported: false', () => {
    serve(slice({ supported: false }));
    const { container } = render(<TestSpeakerButton />);
    expect(container.firstChild).toBeNull();
  });

  it('leaves no timer behind when unmounted mid-tone', () => {
    const { unmount } = render(<TestSpeakerButton />);
    fireEvent.click(btn());
    act(() => ack(true));
    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
