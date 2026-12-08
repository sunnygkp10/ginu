/**
 * The recorded explainer as a video. Each test fails on the old behaviour (a
 * long scrolling HTML page
 * with the audio attached):
 *
 * - a recording with a scene cut mounts a 16:9 stage, never the page frame;
 * - exactly one scene is ever in the DOM, and which one is read off the
 *   audio element's own time — seek it and the scene follows;
 * - a build inside a scene is out before its cue and in after it, also
 *   when the time goes backwards;
 * - the bar's chapter, speed, captions, full-screen and key controls all
 *   act on that one audio element.
 */

import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, test, vi } from 'vitest';

const acts = vi.fn((..._a: unknown[]) => 'rid');
vi.mock('../../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => acts(...a), query: vi.fn(), subscribe: vi.fn(() => () => undefined) },
}));

import { installDispatcher } from '../../keys/dispatch';
import { useLive } from '../../store/live';
import { useSession } from '../../store/slices';
import { renderWithProviders as render } from '../../testUtils';
import { ComponentRenderer } from '../../scratchpad/renderers';
import { CAPTIONS_KEY } from '../Captions';
import sample from './localInference1.sample.json';
import { asSceneDoc, captionAt, nextSpeed, sceneIndexAt } from './sceneDoc';
import type { SceneDoc } from './sceneDoc';
import { CARRY_ON_MS, SETTLE_MS, VideoPlayer } from './VideoPlayer';

const DOC = asSceneDoc(sample) as SceneDoc;
const PID = 'p-5887b411';

let uninstall: () => void = () => undefined;
beforeAll(() => { uninstall = installDispatcher(); });
afterAll(() => uninstall());

// ---- a scriptable media element -----------------------------------------
const times = new WeakMap<HTMLMediaElement, number>();
const rates = new WeakMap<HTMLMediaElement, number>();
let plays = 0;
beforeEach(() => {
  plays = 0;
  acts.mockClear();
  window.localStorage.removeItem(CAPTIONS_KEY);
  useSession.setState({ data: {} as never });
  useLive.setState({ level: null } as never);
  Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', {
    configurable: true,
    get(this: HTMLMediaElement) { return times.get(this) ?? 0; },
    set(this: HTMLMediaElement, v: number) { times.set(this, v); this.dispatchEvent(new Event('seeked')); },
  });
  Object.defineProperty(HTMLMediaElement.prototype, 'playbackRate', {
    configurable: true,
    get(this: HTMLMediaElement) { return rates.get(this) ?? 1; },
    set(this: HTMLMediaElement, v: number) { rates.set(this, v); this.dispatchEvent(new Event('ratechange')); },
  });
  Object.defineProperty(HTMLMediaElement.prototype, 'duration', { configurable: true, get: () => DOC.duration });
  HTMLMediaElement.prototype.play = function play(this: HTMLMediaElement) {
    plays += 1;
    this.dispatchEvent(new Event('play'));
    return Promise.resolve();
  };
  HTMLMediaElement.prototype.pause = function pause(this: HTMLMediaElement) {
    this.dispatchEvent(new Event('pause'));
  };
});
afterEach(() => { vi.useRealTimers(); });

const audio = () => screen.getByTestId('vp-audio') as HTMLAudioElement;
/** The audio reaching `t` on its own, as playback does. */
const reach = (t: number) => act(() => {
  times.set(audio(), t);
  audio().dispatchEvent(new Event('timeupdate'));
});
const scenesInDom = () => Array.from(document.querySelectorAll('[data-scene]'));
const sceneOnScreen = () => {
  const s = scenesInDom();
  expect(s).toHaveLength(1);
  return s[0].getAttribute('data-scene');
};
const mount = () => render(<VideoPlayer doc={DOC} pageId={PID} version={1} title="Local inference, part 1" />);

describe('the document', () => {
  test('part one is cut into one idea per scene, tiling the recording', () => {
    expect(DOC.scenes.length).toBeGreaterThanOrEqual(25);
    for (let k = 1; k < DOC.scenes.length; k++) expect(DOC.scenes[k].t).toBe(DOC.scenes[k - 1].end);
  });

  test('scene, caption and speed are pure functions of the time', () => {
    const s = DOC.scenes[10];
    expect(sceneIndexAt(DOC, s.t - 0.01)).toBe(9);
    expect(sceneIndexAt(DOC, s.t)).toBe(10);
    expect(sceneIndexAt(DOC, -5)).toBe(0);
    expect(sceneIndexAt(DOC, 1e6)).toBe(DOC.scenes.length - 1);
    const c = DOC.captions[0];
    expect(captionAt(DOC, c.t0)?.said).toBe(0);
    expect(captionAt(DOC, c.t1)?.said).toBe(c.cues[c.cues.length - 1][1]);
    expect(nextSpeed(1)).toBe(1.25);
    expect(nextSpeed(2)).toBe(0.75);
    expect(asSceneDoc({ scenes: [] })).toBeNull();
    expect(asSceneDoc(null)).toBeNull();
  });
});

describe('a recorded page with a scene cut is a video, not a document', () => {
  const PAGE = { type: 'page', page: PID, version: 1, text: 'plain', scenes: true } as unknown as Parameters<typeof ComponentRenderer>[0]['obj'];

  test('mounts the stage, never the scrolling page frame', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(sample), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    render(<ComponentRenderer obj={PAGE} />);
    expect(await screen.findByTestId('vp-stage')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(`/page/${PID}/1/scenes`, expect.anything());
    expect(document.querySelector('iframe')).toBeNull();
    expect(scenesInDom()).toHaveLength(1);
    vi.unstubAllGlobals();
  });

  test('a page without a cut, or a cut that will not load, plays the old way', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 404 })));
    render(<ComponentRenderer obj={PAGE} />);
    await waitFor(() => expect(document.querySelector('[data-player]')).not.toBeNull());
    expect(screen.queryByTestId('vp-stage')).toBeNull();
    vi.unstubAllGlobals();
  });
});

describe('one stage, one clock', () => {
  test('the screen is a fixed 16:9 box and the stage a fixed logical size', () => {
    mount();
    const box = screen.getByTestId('vp-screen');
    const w = parseFloat(box.style.width);
    const h = parseFloat(box.style.height);
    expect(w).toBeGreaterThan(0);
    expect(h / w).toBeCloseTo(9 / 16, 5);
    expect(screen.getByTestId('vp-stage').style.transform).toMatch(/^scale\(/);
  });

  test('exactly one scene at a time, the one the audio is in — forwards and backwards', () => {
    mount();
    expect(sceneOnScreen()).toBe(DOC.scenes[0].id);
    for (const k of [3, 17, 33, 5, 0]) {
      reach(DOC.scenes[k].t + 0.1);
      expect(sceneOnScreen()).toBe(DOC.scenes[k].id);
    }
  });

  test('a build is out before the words that mention it and in after them', () => {
    mount();
    const s = DOC.scenes.find((x) => x.id === 'stack-layers')!;
    const client = s.parts[0].items![0];       // "Client", cued at its mark
    const row = () => screen.getByText('Client').closest('[data-built]')!;
    reach(client.t - 0.2);
    expect(row().getAttribute('data-built')).toBe('false');
    reach(client.t + 0.01);
    expect(row().getAttribute('data-built')).toBe('true');
    reach(client.t - 0.2);                     // a seek back un-builds it
    expect(row().getAttribute('data-built')).toBe('false');
  });

  test('a seek moves the audio and the picture in the same step', () => {
    mount();
    const target = DOC.scenes[20];
    const track = screen.getByTestId('seek-track');
    track.getBoundingClientRect = () => ({ left: 0, width: 1000, top: 0, height: 10, right: 1000, bottom: 10, x: 0, y: 0, toJSON: () => ({}) });
    const x = ((target.t + 1) / DOC.duration) * 1000;
    fireEvent.pointerDown(track, { clientX: x, pointerId: 1 });
    fireEvent.pointerUp(track, { clientX: x, pointerId: 1 });
    expect(audio().currentTime).toBeCloseTo(target.t + 1, 0);
    expect(sceneOnScreen()).toBe(target.id);
  });
});

describe('the bar', () => {
  test('the big play overlay starts it, then goes', async () => {
    mount();
    expect(screen.getByTestId('vp-big-play')).toBeInTheDocument();
    expect(screen.queryByTestId('vp-caption-line')).toBeNull();   // nothing over the poster
    await act(async () => { fireEvent.click(screen.getByTestId('vp-big-play')); });
    expect(plays).toBe(1);
    expect(screen.queryByTestId('vp-big-play')).toBeNull();
    expect(screen.getByTestId('vp-root').getAttribute('data-state')).toBe('playing');
  });

  test('a chapter row jumps there and playback carries on', async () => {
    mount();
    const ch = DOC.chapters[3];
    await act(async () => { fireEvent.click(screen.getByTestId(`vp-chapter-${ch.id}`)); });
    expect(audio().currentTime).toBe(ch.start);
    expect(plays).toBe(1);
    expect(screen.getByTestId(`vp-chapter-${ch.id}`).getAttribute('aria-current')).toBe('true');
    expect(within(screen.getByTestId(`vp-chapter-${ch.id}`)).getByText(ch.title)).toBeInTheDocument();
  });

  test('previous and next chapter, by button and by Shift+arrow', async () => {
    mount();
    reach(DOC.chapters[2].start + 10);
    fireEvent.click(screen.getByTestId('vp-next'));
    expect(audio().currentTime).toBe(DOC.chapters[3].start);
    fireEvent.keyDown(screen.getByTestId('vp-root'), { key: 'ArrowRight', code: 'ArrowRight', shiftKey: true });
    expect(audio().currentTime).toBe(DOC.chapters[4].start);
    fireEvent.keyDown(screen.getByTestId('vp-root'), { key: 'ArrowLeft', code: 'ArrowLeft', shiftKey: true });
    expect(audio().currentTime).toBe(DOC.chapters[3].start);
    // on the seek slider Shift+arrow is still a chapter, not a 5 s step;
    // a plain arrow there is the slider's own 5 s step
    fireEvent.keyDown(screen.getByTestId('seek-track'), { key: 'ArrowRight', code: 'ArrowRight', shiftKey: true });
    expect(audio().currentTime).toBe(DOC.chapters[4].start);
    fireEvent.keyDown(screen.getByTestId('seek-track'), { key: 'ArrowRight', code: 'ArrowRight' });
    expect(audio().currentTime).toBe(DOC.chapters[4].start + 5);
  });

  test('the keys belong to the player: outside it they do nothing', () => {
    mount();
    fireEvent.keyDown(document.body, { key: 'ArrowRight', code: 'ArrowRight', shiftKey: true });
    fireEvent.keyDown(document.body, { key: 'c', code: 'KeyC' });
    expect(audio().currentTime).toBe(0);
    expect(screen.getByTestId('vp-captions').getAttribute('aria-pressed')).toBe('true');
  });

  test('speed cycles the audio element\'s own rate', () => {
    mount();
    const btn = screen.getByTestId('vp-speed');
    expect(btn.textContent).toBe('1×');
    for (const r of [1.25, 1.5, 2, 0.75, 1]) {
      fireEvent.click(btn);
      expect(audio().playbackRate).toBe(r);
      expect(btn.textContent).toBe(`${r}×`);
    }
  });

  test('captions show the sentence being voiced, said part apart; C and the button toggle them', () => {
    mount();
    const c = DOC.captions[5];
    reach(c.cues[3][0] + 0.01);
    const line = screen.getByTestId('vp-caption-line');
    expect(line.textContent).toBe(c.text);
    expect(line.querySelector('.vp-said')!.textContent).toBe(c.text.slice(0, c.cues[3][1]));
    fireEvent.keyDown(screen.getByTestId('vp-root'), { key: 'c', code: 'KeyC' });
    expect(screen.queryByTestId('vp-caption-line')).toBeNull();
    fireEvent.click(screen.getByTestId('vp-captions'));
    expect(screen.getByTestId('vp-caption-line')).toBeInTheDocument();
  });

  test('Space plays and pauses; F asks for full screen on the player', async () => {
    mount();
    const root = screen.getByTestId('vp-root');
    const req = vi.fn(() => Promise.resolve());
    (root as unknown as { requestFullscreen: () => Promise<void> }).requestFullscreen = req;
    await act(async () => { fireEvent.keyDown(root, { key: ' ', code: 'Space' }); });
    expect(root.getAttribute('data-state')).toBe('playing');
    await act(async () => { fireEvent.keyDown(root, { key: ' ', code: 'Space' }); });
    expect(root.getAttribute('data-state')).toBe('paused');
    fireEvent.keyDown(root, { key: 'f', code: 'KeyF' });
    expect(req).toHaveBeenCalledTimes(1);
  });

  test('readout and time come from the audio', () => {
    mount();
    reach(83.4);
    expect(screen.getByTestId('vp-readout').textContent).toBe('1:23 / 9:33');
  });
});

describe('the Mac', () => {
  test('is told the browser is voicing it, sentence by sentence', async () => {
    mount();
    await act(async () => { fireEvent.click(screen.getByTestId('vp-big-play')); });
    reach(DOC.captions[2].t0 + 0.1);
    const watch = acts.mock.calls.filter((c) => c[0] === 'page.watch').map((c) => c[1] as { playing: boolean; say?: string });
    expect(watch.some((w) => w.playing && w.say === DOC.captions[2].text)).toBe(true);
    await act(async () => { fireEvent.click(screen.getByTestId('vp-toggle')); });
    const last = acts.mock.calls.filter((c) => c[0] === 'page.watch').pop()![1] as { playing: boolean };
    expect(last.playing).toBe(false);
  });

  test('Ginu answering live pauses the video; it carries on after', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] });
    mount();
    await act(async () => { fireEvent.click(screen.getByTestId('vp-big-play')); });
    act(() => { vi.advanceTimersByTime(SETTLE_MS + 100); });
    act(() => { useLive.setState({ level: { activity: 'speaking' } } as never); });
    expect(screen.getByTestId('vp-root').getAttribute('data-state')).toBe('interrupted');
    expect(screen.getByTestId('vp-hint')).toBeInTheDocument();
    act(() => { useLive.setState({ level: { activity: 'listening' } } as never); });
    await act(async () => { vi.advanceTimersByTime(CARRY_ON_MS + 10); });
    expect(plays).toBe(2);
    expect(screen.getByTestId('vp-root').getAttribute('data-state')).toBe('playing');
  });
});
