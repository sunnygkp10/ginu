/** htmlpad 2.9 — the cue runner against a scripted clock. */
import { describe, expect, test } from 'vitest';
import type { PagePosition } from 'vori-types';
import type { HostMsg, PageBridge } from './bridge';
import { createCueRunner, type CueRunner } from './cueRunner';

function scripted() {
  let key: number | string | null = null;
  let pos: number | null = null;
  const timers: Array<() => void> = [];
  const runner = createCueRunner({
    position: (k) => (k === key ? pos : null),
    later: (_ms, fn) => { timers.push(fn); return () => { const i = timers.indexOf(fn); if (i >= 0) timers.splice(i, 1); }; },
  });
  return {
    runner,
    at(k: number | string | null, p: number | null) { key = k; pos = p; runner.check(); },
    timers,
  };
}

function fakeFrame(ready = true) {
  const sent: HostMsg[] = [];
  const bridge = {
    ready,
    dropped: 0,
    post(m: HostMsg) { if (!bridge.ready) return false; sent.push(m); return true; },
    close() {},
  } as unknown as PageBridge & { ready: boolean };
  return { bridge, sent, ids: () => sent.map((m) => (m.t === 'cue' ? m.id : m.t)) };
}

const page = (at: string | null, status: PagePosition['status'], id = 'p-1'): PagePosition =>
  ({ id, version: 1, title: 'T', at, step: 1, steps: 3, status });

function live(r: CueRunner) {
  const f = fakeFrame();
  r.attach(f.bridge);
  return f;
}

describe('firing against the clock', () => {
  test('in order and once each, as the position passes them', () => {
    const s = scripted();
    const f = live(s.runner);
    s.runner.setSentence(1, [[0.6, 'c'], [0.1, 'a'], [0.3, 'b']]);
    s.at(1, 0.0);
    expect(f.ids()).toEqual([]);
    s.at(1, 0.15);
    expect(f.ids()).toEqual(['a']);
    s.at(1, 0.15);
    s.at(1, 0.2);
    expect(f.ids()).toEqual(['a']);                // once only
    s.at(1, 0.7);
    expect(f.ids()).toEqual(['a', 'b', 'c']);      // in order, even both at once
    s.at(1, 0.9);
    expect(f.ids()).toEqual(['a', 'b', 'c']);
  });

  test('a mark not yet heard on the phone (negative position) does not fire', () => {
    const s = scripted();
    const f = live(s.runner);
    s.runner.setSentence(2, [[0.0, 'a']]);
    s.at(2, -0.12);
    expect(f.ids()).toEqual([]);
    s.at(2, 0.0);
    expect(f.ids()).toEqual(['a']);
  });

  test('the next mark is re-checked on a timer, not only at the next frame', () => {
    const s = scripted();
    live(s.runner);
    s.runner.setSentence(1, [[0.5, 'a']]);
    s.at(1, 0.1);
    expect(s.timers).toHaveLength(1);
    s.at(1, 0.6);
    expect(s.timers).toHaveLength(0);              // fired, nothing left to wait for
  });

  test('a re-published sentence keeps what has fired', () => {
    const s = scripted();
    const f = live(s.runner);
    s.runner.setSentence(1, [[0.1, 'a'], [0.5, 'b']]);
    s.at(1, 0.2);
    s.runner.setSentence(1, [[0.1, 'a'], [0.5, 'b']]);
    s.at(1, 0.2);
    expect(f.ids()).toEqual(['a']);
  });
});

describe('catch-up on a sentence change', () => {
  test("the previous sentence's unfired marks fire first, in order", () => {
    const s = scripted();
    const f = live(s.runner);
    s.runner.setSentence(1, [[0.1, 'a'], [0.4, 'b'], [0.45, 'c']]);
    s.at(1, 0.2);
    s.runner.setSentence(2, [[0.0, 'd']]);         // the clock never reached b or c
    expect(f.ids()).toEqual(['a', 'b', 'c']);
    s.at(2, 0.0);
    expect(f.ids()).toEqual(['a', 'b', 'c', 'd']);
  });

  test('an old server keys sentences by text and still catches up', () => {
    const s = scripted();
    const f = live(s.runner);
    s.runner.setSentence('One two.', [[0.5, 'a']]);
    s.runner.setSentence('Three.', undefined);
    expect(f.ids()).toEqual(['a']);
  });
});

describe('a page that is late or reloaded', () => {
  test('a page still loading gets exactly one cue: the latest', () => {
    const s = scripted();
    s.runner.setSentence(1, [[0.1, 'a'], [0.2, 'b'], [0.3, 'c']]);
    s.at(1, 0.35);
    expect(s.runner.pending()).toBe('c');
    const loading = fakeFrame(false);
    s.runner.attach(loading.bridge);               // mounted, kit not ready yet
    expect(loading.sent).toEqual([]);
    loading.bridge.ready = true;
    s.runner.attach(loading.bridge);               // ready
    expect(loading.sent).toEqual([{ t: 'cue', id: 'c' }]);
    expect(s.runner.pending()).toBeNull();
  });

  test('a rebuilt frame is put back where it was, instantly', () => {
    const s = scripted();
    live(s.runner);
    s.runner.setSentence(1, [[0.1, 'a']]);
    s.at(1, 0.2);
    s.runner.attach(null);
    const again = fakeFrame();
    s.runner.attach(again.bridge);
    expect(again.sent).toEqual([{ t: 'cue', id: 'a', instant: true }]);
  });

  test('another page starts clean', () => {
    const s = scripted();
    s.runner.setPage(page(null, 'idle', 'p-1'), true);
    s.runner.setSentence(1, [[0.1, 'a']]);
    s.at(1, 0.2);
    s.runner.setPage(page(null, 'idle', 'p-2'), false);
    const f = fakeFrame();
    s.runner.attach(f.bridge);
    expect(f.sent).toEqual([]);
  });
});

describe('frozen', () => {
  test('a cut snaps the page back to the mark heard, even past a mark fired early', () => {
    const s = scripted();
    const f = live(s.runner);
    s.runner.setPage(page(null, 'idle'), true);
    s.runner.setSentence(1, [[0.1, 'risk'], [0.3, 'retry'], [0.6, 'fix']]);
    s.at(1, 0.35);                                 // this clock ran ahead to retry
    expect(f.ids()).toEqual(['risk', 'retry']);
    s.runner.setPage(page('risk', 'frozen'), true); // the Mac: heard up to risk
    expect(f.sent.at(-1)).toEqual({ t: 'cue', id: 'risk', instant: true });
    // the cut sentence's later marks never fire, whatever the clock says
    s.at(1, 0.9);
    expect(f.ids()).toEqual(['risk', 'retry', 'risk']);
    // the same frozen state re-published does not snap again
    s.runner.setPage(page('risk', 'frozen'), false);
    expect(f.ids()).toEqual(['risk', 'retry', 'risk']);
  });

  test('frozen with the page already there still snaps instantly once', () => {
    const s = scripted();
    const f = live(s.runner);
    s.runner.setPage(page(null, 'idle'), true);
    s.runner.setSentence(1, [[0.1, 'risk']]);
    s.at(1, 0.2);
    s.runner.setPage(page('risk', 'frozen'), true);
    expect(f.sent).toEqual([{ t: 'cue', id: 'risk' }, { t: 'cue', id: 'risk', instant: true }]);
  });

  test("with nothing speaking, the Mac's position moves the page (text mode)", () => {
    const s = scripted();
    const f = live(s.runner);
    s.runner.setPage(page('intro', 'live'), false);
    expect(f.ids()).toEqual(['intro']);
    s.runner.setPage(page('intro', 'live'), false);
    expect(f.ids()).toEqual(['intro']);
    // while a sentence is playing the clock is the authority, not the Mac
    s.runner.setPage(page('risk', 'live'), true);
    expect(f.ids()).toEqual(['intro']);
  });
});
