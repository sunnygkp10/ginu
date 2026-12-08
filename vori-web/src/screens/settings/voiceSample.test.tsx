import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useMachine, useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { VoiceGroup } from './Voice';

const send = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...args: unknown[]) => send(...args), query: vi.fn() } }));
const base = useSettings.getState().data, baseMachine = useMachine.getState().data;
const acts = ['set_voice', 'play_sample', 'set_speed', 'set_tone', 'set_eagerness'];

class FakeAudio {
  static all: FakeAudio[] = [];
  currentTime = 0; duration = NaN; paused = true; plays = 0;
  private l = new Map<string, Set<() => void>>();
  constructor(public src: string) { FakeAudio.all.push(this); }
  addEventListener(t: string, f: () => void) { (this.l.get(t) ?? this.l.set(t, new Set()).get(t)!).add(f); }
  removeEventListener(t: string, f: () => void) { this.l.get(t)?.delete(f); }
  emit(t: string) { this.l.get(t)?.forEach((f) => f()); }
  play() { this.plays++; this.paused = false; return Promise.resolve(); }
  pause() { this.paused = true; }
}
const mount = () => render(<MemoryRouter initialEntries={['/settings/voice']}><VoiceGroup /></MemoryRouter>);
const btn = (verb: string, name: string) => screen.getByRole('button', { name: `${verb} sample of ${name}` });
const ack = (n: number, ok: boolean, why = '', data?: unknown) => act(() => { send.mock.calls[n][2](ok, why, data); });
const clip = { wav_b64: 'AAAA', duration: 4, line: 'Hi.' };
const flush = () => act(async () => { await Promise.resolve(); });

beforeEach(() => {
  vi.useFakeTimers(); send.mockReset(); FakeAudio.all = []; vi.stubGlobal('Audio', FakeAudio);
  useWiredStore.setState({ ready: true, slices: new Set(['settings', 'machine']), acts: new Set(acts) });
  useSettings.getState().apply({ ...base, voice: 'bm_lewis', tone: 'warm' as const }, -1);
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); useSettings.getState().apply(base, -1); useMachine.getState().apply(baseMachine, -1); });

test('idle → loading spinner → playing with a pause icon and a progress bar', async () => {
  mount(); fireEvent.click(btn('Play', 'Heart'));
  expect(btn('Play', 'Heart')).toHaveAttribute('aria-busy', 'true');
  expect(btn('Play', 'Heart')).toBeDisabled();
  ack(0, true, 'ready', clip); await flush();
  expect(btn('Pause', 'Heart')).not.toHaveAttribute('aria-busy');
  const bar = screen.getByRole('progressbar', { name: 'Heart sample progress' });
  expect(bar).toHaveAttribute('aria-valuemax', '4');
  FakeAudio.all[0].currentTime = 1; act(() => { vi.advanceTimersByTime(150); });
  expect(bar).toHaveAttribute('aria-valuenow', '1');
});
test('click while playing pauses, click again resumes from the same place', async () => {
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, true, '', clip); await flush();
  fireEvent.click(btn('Pause', 'Heart')); expect(FakeAudio.all[0].paused).toBe(true);
  expect(btn('Play', 'Heart')).toBeEnabled(); expect(screen.getByText('Resume')).toBeVisible();
  fireEvent.click(btn('Play', 'Heart')); await flush();
  expect(FakeAudio.all[0].paused).toBe(false); expect(btn('Pause', 'Heart')).toBeVisible(); expect(send).toHaveBeenCalledTimes(1);
});
test('the clip ending returns the button to play and removes the bar', async () => {
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, true, '', clip); await flush();
  act(() => FakeAudio.all[0].emit('ended'));
  expect(btn('Play', 'Heart')).toBeEnabled(); expect(screen.queryByRole('progressbar')).toBeNull();
});
test('only one sample plays: starting another stops the first', async () => {
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, true, '', clip); await flush();
  fireEvent.click(btn('Play', 'Bella'));
  expect(FakeAudio.all[0].paused).toBe(true); expect(btn('Play', 'Heart')).toBeEnabled();
  expect(btn('Play', 'Bella')).toHaveAttribute('aria-busy', 'true');
});
test('a late ack for a superseded voice is ignored', async () => {
  mount(); fireEvent.click(btn('Play', 'Heart')); fireEvent.click(btn('Play', 'Bella'));
  ack(0, true, '', clip); await flush(); expect(FakeAudio.all.every((a) => !a.src.endsWith(clip.wav_b64))).toBe(true);
  ack(1, true, '', clip); await flush(); expect(btn('Pause', 'Bella')).toBeVisible();
});
test('a rejected request shows the error on the row and returns to play', () => {
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, false, 'the voice isn’t loaded yet');
  expect(screen.getByRole('alert')).toHaveTextContent('isn’t loaded'); expect(btn('Play', 'Heart')).toBeEnabled();
  expect(btn('Play', 'Heart')).not.toHaveAttribute('aria-busy');
});
const rejecting = (name: string) => class extends FakeAudio {
  play() { this.plays++; return this.plays === 1 ? Promise.resolve() : Promise.reject(Object.assign(new Error(name), { name })); }
};
test('the element is made and played inside the click, then reused for the clip', async () => {
  mount(); fireEvent.click(btn('Play', 'Heart'));
  expect(FakeAudio.all).toHaveLength(1); expect(FakeAudio.all[0].plays).toBe(1);
  ack(0, true, '', clip); await flush();
  expect(FakeAudio.all).toHaveLength(1); expect(FakeAudio.all[0].src.endsWith(clip.wav_b64)).toBe(true); expect(FakeAudio.all[0].plays).toBe(2);
});
test('only NotAllowedError is reported as a browser block', async () => {
  vi.stubGlobal('Audio', rejecting('NotAllowedError'));
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, true, '', clip); await flush();
  expect(screen.getByRole('alert')).toHaveTextContent('blocked'); expect(btn('Play', 'Heart')).toBeEnabled();
});
test('a decode failure says so instead of claiming a block', async () => {
  vi.stubGlobal('Audio', rejecting('NotSupportedError'));
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, true, '', clip); await flush();
  expect(screen.getByRole('alert')).toHaveTextContent('could not decode'); expect(screen.getByRole('alert')).not.toHaveTextContent('blocked');
});
test('an unknown play failure names the error', async () => {
  vi.stubGlobal('Audio', rejecting('EvilError'));
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, true, '', clip); await flush();
  expect(screen.getByRole('alert')).toHaveTextContent('(EvilError)');
});
test('a media error mid-play returns to play with the error shown', async () => {
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, true, '', clip); await flush();
  act(() => FakeAudio.all[0].emit('error'));
  expect(screen.getByRole('alert')).toBeVisible(); expect(btn('Play', 'Heart')).toBeEnabled(); expect(screen.queryByRole('progressbar')).toBeNull();
});
test('an old server that sends no clip returns straight to play', () => {
  mount(); fireEvent.click(btn('Play', 'Heart')); ack(0, true, 'playing');
  expect(btn('Play', 'Heart')).toBeEnabled(); expect(screen.queryByRole('alert')).toBeNull();
});
