/**
 * htmlpad 2.7 — the bridge. Every frame message is validated by shape and
 * size; an unknown one is dropped and counted; nothing the frame posts to
 * `window` reaches the host. The kit end of the channel is the real kit
 * string, run in this test's window, so the handshake tested is the one
 * that ships.
 */
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  connectPageFrame, MAX_ANCHORS, MAX_ERROR, MAX_MESSAGE, validateFrameMsg, validHostMsg,
} from './bridge';
import { KIT_JS, KIT_VERSION } from './kitScript';

const tick = () => new Promise((r) => setTimeout(r, 0));

describe('validateFrameMsg: a closed vocabulary', () => {
  test('ready', () => {
    expect(validateFrameMsg({ t: 'ready', kit: '2', anchors: ['a', 'risk-1', 'a'] }))
      .toEqual({ t: 'ready', kit: '2', anchors: ['a', 'risk-1'] });
    expect(validateFrameMsg({ t: 'ready', kit: '2', anchors: ['Bad'] })).toBeNull();
    expect(validateFrameMsg({ t: 'ready', kit: 2, anchors: [] })).toBeNull();
    expect(validateFrameMsg({ t: 'ready', kit: '2', anchors: 'a' })).toBeNull();
    expect(validateFrameMsg({ t: 'ready', kit: '2', anchors: [], extra: 1 })).toBeNull();
    const many = Array.from({ length: MAX_ANCHORS + 1 }, (_, i) => `a${i}`);
    expect(validateFrameMsg({ t: 'ready', kit: '2', anchors: many })).toBeNull();
    // with the manifest's ids, an anchor the page does not have is not passed on
    expect(validateFrameMsg({ t: 'ready', kit: '2', anchors: ['a', 'zz'] }, new Set(['a'])))
      .toEqual({ t: 'ready', kit: '2', anchors: ['a'] });
  });

  test('beat', () => {
    expect(validateFrameMsg({ t: 'beat' })).toEqual({ t: 'beat' });
    expect(validateFrameMsg({ t: 'beat', n: 1 })).toBeNull();
  });

  test('error, capped', () => {
    expect(validateFrameMsg({ t: 'error', message: 'boom' })).toEqual({ t: 'error', message: 'boom' });
    const long = validateFrameMsg({ t: 'error', message: 'x'.repeat(5000) });
    expect(long).toEqual({ t: 'error', message: 'x'.repeat(MAX_ERROR) });
    expect(validateFrameMsg({ t: 'error', message: { html: '<b>' } })).toBeNull();
  });

  test('miss, point, view', () => {
    const ids = new Set(['risk']);
    expect(validateFrameMsg({ t: 'miss', id: 'nope' }, ids)).toEqual({ t: 'miss', id: 'nope' });
    expect(validateFrameMsg({ t: 'miss', id: '<img>' }, ids)).toBeNull();
    expect(validateFrameMsg({ t: 'point', id: 'risk', how: 'tap' }, ids))
      .toEqual({ t: 'point', id: 'risk', how: 'tap' });
    expect(validateFrameMsg({ t: 'point', id: 'risk', how: 'hover' }, ids)).toBeNull();
    expect(validateFrameMsg({ t: 'point', id: 'other', how: 'tap' }, ids)).toBeNull();
    expect(validateFrameMsg({ t: 'view', id: 'risk' }, ids)).toEqual({ t: 'view', id: 'risk' });
    expect(validateFrameMsg({ t: 'view', id: 'other' }, ids)).toBeNull();
  });

  test('unknown, malformed and oversized messages are refused', () => {
    for (const bad of [null, undefined, 'ready', 42, [], { t: 'eval', code: '1' }, { t: 'cue', id: 'a' },
      { kit: '2' }, { t: 'ready', kit: '2', anchors: ['a'.repeat(30)], pad: 'x'.repeat(MAX_MESSAGE) }]) {
      expect(validateFrameMsg(bad)).toBeNull();
    }
    const cyclic: Record<string, unknown> = { t: 'beat' };
    cyclic.self = cyclic;
    expect(validateFrameMsg(cyclic)).toBeNull();
  });

  test('host messages are checked before they go', () => {
    expect(validHostMsg({ t: 'cue', id: 'risk' })).toBe(true);
    expect(validHostMsg({ t: 'cue', id: 'risk', instant: true })).toBe(true);
    expect(validHostMsg({ t: 'cue', id: 'Risk' })).toBe(false);
    expect(validHostMsg({ t: 'freeze' })).toBe(true);
    expect(validHostMsg({ t: 'step', d: 1 })).toBe(true);
    expect(validHostMsg({ t: 'step', d: 2 } as never)).toBe(false);
    expect(validHostMsg({ t: 'nav' } as never)).toBe(false);
  });
});

describe('connectPageFrame: one port, handed over on load', () => {
  function fakeFrame() {
    let port: MessagePort | null = null;
    const target = {
      postMessage: vi.fn((_msg: unknown, _origin: string, transfer?: Transferable[]) => {
        port = (transfer?.[0] as MessagePort) ?? null;
      }),
    } as unknown as Window;
    return { target, port: () => port! };
  }

  test('hello goes to the frame with a port, target *', () => {
    const f = fakeFrame();
    connectPageFrame(f.target, {});
    const call = (f.target.postMessage as unknown as ReturnType<typeof vi.fn>).mock.calls[0];
    expect(call[0]).toEqual({ t: 'hello' });
    expect(call[1]).toBe('*');
    expect(call[2]).toHaveLength(1);
  });

  test('each message reaches its handler; an unknown one is dropped and counted', async () => {
    const f = fakeFrame();
    const seen: unknown[] = [];
    const b = connectPageFrame(f.target, {
      onReady: (kit, anchors) => seen.push(['ready', kit, anchors]),
      onBeat: () => seen.push('beat'),
      onError: (m) => seen.push(['error', m]),
      onMiss: (id) => seen.push(['miss', id]),
      onPoint: (id, how) => seen.push(['point', id, how]),
      onView: (id) => seen.push(['view', id]),
    }, new Set(['risk']));
    const p = f.port();
    p.start();
    p.postMessage({ t: 'beat' });                         // before ready: not a beat yet
    p.postMessage({ t: 'ready', kit: '2', anchors: ['risk'] });
    p.postMessage({ t: 'beat' });
    p.postMessage({ t: 'error', message: 'bad' });
    p.postMessage({ t: 'miss', id: 'gone' });
    p.postMessage({ t: 'point', id: 'risk', how: 'select' });
    p.postMessage({ t: 'view', id: 'risk' });
    p.postMessage({ t: 'navigate', url: 'https://x' });  // unknown
    p.postMessage({ t: 'ready', kit: '2', anchors: [] }); // a second handshake
    await tick(); await tick();
    expect(seen).toEqual([
      ['ready', '2', ['risk']], 'beat', ['error', 'bad'], ['miss', 'gone'],
      ['point', 'risk', 'select'], ['view', 'risk'],
    ]);
    expect(b.dropped).toBe(2);
    b.close();
  });

  test('nothing is posted to the kit before ready, or after close', async () => {
    const f = fakeFrame();
    const b = connectPageFrame(f.target, {});
    expect(b.post({ t: 'cue', id: 'a' })).toBe(false);
    const p = f.port();
    const got: unknown[] = [];
    p.onmessage = (e) => got.push(e.data);
    p.postMessage({ t: 'ready', kit: '2', anchors: [] });
    await tick();
    expect(b.post({ t: 'cue', id: 'a' })).toBe(true);
    expect(b.post({ t: 'cue', id: 'NOT AN ID' })).toBe(false);
    b.close();
    expect(b.post({ t: 'cue', id: 'a' })).toBe(false);
    await tick();
    expect(got).toEqual([{ t: 'cue', id: 'a' }]);
  });
});

describe('the real kit, end to end', () => {
  const article = '<article data-page="plain" data-title="T">'
    + '<section id="intro" data-label="Intro"><h2>Intro</h2>'
    + '<div id="risk" data-anchor data-label="Risk">r</div></section>'
    + '<section id="fix" data-label="Fix"><h2>Fix</h2></section></article>';
  afterEach(() => {
    document.body.innerHTML = '';
    vi.useRealTimers();
  });

  /** Run the kit here: this window is its own parent, so the host's hello
   *  arrives from `window.parent` exactly as it does in a frame. */
  function runKit() {
    document.body.innerHTML = article;
    // eslint-disable-next-line no-new-func
    new Function(KIT_JS)();
  }

  /** The frame as the host sees it. happy-dom's own `postMessage` drops
   *  the transferred port and the source, so delivery is done the way a
   *  browser does it: a `message` event from the parent, port attached. */
  const frameWindow = {
    postMessage(data: unknown, _origin: string, transfer?: Transferable[]) {
      window.dispatchEvent(new MessageEvent('message', {
        data, source: window.parent, ports: (transfer ?? []) as MessagePort[],
      }));
    },
  } as unknown as Window;

  /** A message the frame posts to its parent: what a page would try. */
  function fromFrameToWindow(data: unknown) {
    window.dispatchEvent(new MessageEvent('message', { data, source: window }));
  }

  test('hello → ready with the anchors, then a beat a second', async () => {
    vi.useFakeTimers({ toFake: ['setInterval'] });
    runKit();
    const seen: unknown[] = [];
    const b = connectPageFrame(frameWindow, {
      onReady: (kit, anchors) => seen.push(['ready', kit, anchors]),
      onBeat: () => seen.push('beat'),
    });
    await vi.waitFor(() => expect(b.ready).toBe(true));
    expect(seen[0]).toEqual(['ready', KIT_VERSION, ['intro', 'risk', 'fix']]);
    vi.advanceTimersByTime(2000);
    await vi.waitFor(() => expect(seen.filter((s) => s === 'beat')).toHaveLength(2));
    b.close();
  });

  test('a window message pretending to be the kit reaches nobody', async () => {
    runKit();
    const seen: unknown[] = [];
    const b = connectPageFrame(frameWindow, {
      onReady: () => seen.push('ready'),
      onPoint: (id) => seen.push(['point', id]),
      onError: (m) => seen.push(['error', m]),
    });
    await vi.waitFor(() => expect(b.ready).toBe(true));
    fromFrameToWindow({ t: 'point', id: 'risk', how: 'tap' });
    fromFrameToWindow({ t: 'error', message: 'forged' });
    await tick(); await tick();
    expect(seen).toEqual(['ready']);
    b.close();
  });

  test('a second hello is ignored: the kit keeps its first port', async () => {
    runKit();
    const first: unknown[] = [];
    const second: unknown[] = [];
    const a = connectPageFrame(frameWindow, { onReady: () => first.push('ready') });
    await vi.waitFor(() => expect(a.ready).toBe(true));
    connectPageFrame(frameWindow, { onReady: () => second.push('ready') });
    await tick(); await tick();
    expect(first).toEqual(['ready']);
    expect(second).toEqual([]);
    a.close();
  });

  test('an error the kit catches is reported, capped, on the port', async () => {
    runKit();
    const errors: string[] = [];
    const b = connectPageFrame(frameWindow, { onError: (m) => errors.push(m) });
    await vi.waitFor(() => expect(b.ready).toBe(true));
    window.dispatchEvent(new ErrorEvent('error', { message: 'y'.repeat(500) }));
    await vi.waitFor(() => expect(errors).toHaveLength(1));
    expect(errors[0]).toBe('y'.repeat(200));
    b.close();
  });
});
