/**
 * htmlpad 2.10 — a dead kit and the failure rows of §7.3. The bridge is
 * replaced by a fake that hands the test the kit's side, so the kit can be
 * made to say ready and then go quiet.
 */
import { render, waitFor } from '@testing-library/react';
import { act } from 'react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { Component } from 'vori-types';
import type { BridgeHandlers } from './bridge';

let handlers: BridgeHandlers = {};
let closed = 0;
const fake = { ready: false, dropped: 0, post: vi.fn(() => fake.ready), close: () => { closed += 1; } };
vi.mock('./bridge', () => ({
  connectPageFrame: (_t: Window, h: BridgeHandlers) => { handlers = h; return fake; },
  pointLimiter: () => () => true,
}));
vi.mock('./pageSource', () => ({
  fetchPage: () => Promise.resolve('<article data-page="plain" data-title="T"><section id="a" data-label="A"><h2>A</h2></section></article>'),
}));
const logged: Array<[string, Record<string, unknown>]> = [];
vi.mock('../connection/connection', () => ({
  connection: { pageLog: (k: string, f: Record<string, unknown>) => logged.push([k, f]) },
}));

import { BEAT_DEADLINE_MS, KIT_SILENT_MS, PageFrame } from './PageFrame';

const PAGE: Component = { type: 'page', page: 'p-dead0001', version: 1, title: 'T', text: '## A' };
const frame = () => document.querySelector('iframe');
const plain = () => document.querySelector('[data-testid="plain"]');

function mount() {
  return render(<PageFrame obj={PAGE} fallback={<pre data-testid="plain">plain form</pre>} />);
}

async function loadedAndReady() {
  mount();
  await waitFor(() => expect(frame()).not.toBeNull());
  await act(async () => { frame()!.dispatchEvent(new Event('load')); });
  fake.ready = true;
  await act(async () => { handlers.onReady?.('2', ['a']); });
}

beforeEach(() => {
  handlers = {};
  closed = 0;
  fake.ready = false;
  logged.length = 0;
});
afterEach(() => vi.useRealTimers());

test('a kit that stops beating is replaced by the plain form within 4 s', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  await loadedAndReady();
  for (let i = 0; i < 3; i++) {           // beating: alive
    await act(async () => { vi.advanceTimersByTime(1000); handlers.onBeat?.(); });
  }
  expect(frame()).not.toBeNull();
  await act(async () => { vi.advanceTimersByTime(4000); });   // silence
  expect(frame()).toBeNull();
  expect(plain()).not.toBeNull();
  expect(document.querySelector('[data-page-frame]')!.getAttribute('data-page-frame')).toBe('dead');
  expect(closed).toBeGreaterThan(0);
  expect(logged.map(([k]) => k)).toEqual(['page_frame_dead']);
  expect(logged[0][1].page).toBe('p-dead0001');
  expect(Number(logged[0][1].after_ms)).toBeGreaterThan(BEAT_DEADLINE_MS);
});

test('no watchdog before the kit has said ready (the load deadline covers that)', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  mount();
  await waitFor(() => expect(frame()).not.toBeNull());
  await act(async () => { frame()!.dispatchEvent(new Event('load')); });
  await act(async () => { vi.advanceTimersByTime(BEAT_DEADLINE_MS + 1000); });
  expect(logged.filter(([k]) => k === 'page_frame_dead')).toEqual([]);
});

test('a cue for a missing anchor is logged and changes nothing', async () => {
  await loadedAndReady();
  await act(async () => { handlers.onMiss?.('nowhere'); });
  expect(logged).toEqual([['page_cue_miss', { page: 'p-dead0001', id: 'nowhere' }]]);
  expect(frame()).not.toBeNull();
});

test('a kit error is logged and the page stays as it is', async () => {
  await loadedAndReady();
  await act(async () => { handlers.onError?.('TypeError: x is undefined'); });
  expect(logged).toEqual([['page_kit_error', { page: 'p-dead0001', message: 'TypeError: x is undefined' }]]);
  expect(frame()).not.toBeNull();
});

test('a loaded frame whose kit never says ready is logged as page_kit_silent', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  mount();
  await waitFor(() => expect(frame()).not.toBeNull());
  await act(async () => { frame()!.dispatchEvent(new Event('load')); });
  await act(async () => { vi.advanceTimersByTime(KIT_SILENT_MS + 100); });
  expect(logged).toEqual([['page_kit_silent', { page: 'p-dead0001', after_ms: KIT_SILENT_MS }]]);
});

test('a kit that said ready is not reported silent', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  await loadedAndReady();
  await act(async () => { vi.advanceTimersByTime(1000); handlers.onBeat?.(); });
  await act(async () => { vi.advanceTimersByTime(KIT_SILENT_MS); handlers.onBeat?.(); });
  expect(logged.filter(([k]) => k === 'page_kit_silent')).toEqual([]);
});
