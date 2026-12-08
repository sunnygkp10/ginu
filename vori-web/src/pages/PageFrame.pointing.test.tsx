/**
 * htmlpad 2.12 — pointing back, host side. The bridge is a fake that hands
 * the test the kit's side. The outline lasts while the Mac holds the
 * pointing (`scratchpad.page.pointed`), not until the next sentence; a hand
 * scroll away from the voice's step is the `viewing` facet of `browser:`.
 */
import { render, waitFor } from '@testing-library/react';
import { act } from 'react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { Component, PagePosition } from 'vori-types';
import type { BridgeHandlers } from './bridge';

let handlers: BridgeHandlers = {};
const fake = { ready: false, dropped: 0, post: vi.fn(() => fake.ready), close: () => {} };
vi.mock('./bridge', () => ({
  connectPageFrame: (_t: Window, h: BridgeHandlers) => { handlers = h; return fake; },
  pointLimiter: () => () => true,
}));
vi.mock('./pageSource', () => ({
  fetchPage: () => Promise.resolve('<article data-page="plain" data-title="T"><section id="a" data-label="A"><h2>A</h2></section><section id="b" data-label="B"><h2>B</h2></section></article>'),
}));
const acts: Array<[string, Record<string, unknown>]> = [];
vi.mock('../connection/connection', () => ({
  connection: {
    pageLog: () => {},
    act: (name: string, p: Record<string, unknown>) => { acts.push([name, p]); },
  },
}));

import { PageFrame, VIEW_SETTLE_MS } from './PageFrame';
import { useAgents, useConversation } from '../store/slices';
import { useViewReport } from '../app/viewReport';

const PAGE: Component = { type: 'page', page: 'p-point001', version: 1, title: 'T', text: '## A' };
const frame = () => document.querySelector('iframe');
const clears = () => fake.post.mock.calls.filter((c) => (c as unknown[])[0] && ((c as unknown[])[0] as { t: string }).t === 'point-clear').length;

function setPage(p: Partial<PagePosition> | null) {
  const page = p ? { id: 'p-point001', version: 1, title: 'T', at: null, step: 0, steps: 2, status: 'live', ...p } : undefined;
  useAgents.setState({ data: { agents: {}, scratchpad: page ? { page } : {} }, version: 1 } as never);
}
function speak(n: number) {
  useConversation.setState((s) => ({ ...s, data: { ...s.data, speaking: { text: `sentence ${n}`, n } } }) as never);
}

async function ready() {
  render(<PageFrame obj={PAGE} fallback={<pre>plain form</pre>} />);
  await waitFor(() => expect(frame()).not.toBeNull());
  await act(async () => { frame()!.dispatchEvent(new Event('load')); });
  fake.ready = true;
  await act(async () => { handlers.onReady?.('2', ['a', 'b']); });
}

beforeEach(() => {
  handlers = {};
  fake.ready = false;
  fake.post.mockClear();
  acts.length = 0;
  setPage({ at: 'a', pointed: null });
});

afterEach(() => vi.useRealTimers());

test('a tap goes to the Mac as the page and the id only', async () => {
  await ready();
  await act(async () => { handlers.onPoint?.('b', 'tap'); });
  expect(acts).toEqual([['page.point', { page: 'p-point001', id: 'b', how: 'tap' }]]);
});

test('the outline outlasts the next sentence and clears when the Mac lets the pointing go', async () => {
  await ready();
  await act(async () => { handlers.onPoint?.('b', 'tap'); });
  await act(async () => { setPage({ at: 'a', pointed: 'b' }); });
  await act(async () => { speak(7); });
  await act(async () => { speak(8); });           // the same reply carries on
  expect(clears()).toBe(0);
  await act(async () => { setPage({ at: 'a', pointed: null }); });   // the user's turn carried it
  expect(clears()).toBe(1);
});

const facet = () => useViewReport.getState().facets['scratchpad.view']?.value ?? null;
const settle = () => act(async () => { vi.advanceTimersByTime(VIEW_SETTLE_MS + 10); });

test('a hand scroll away from the step is the viewing facet; back on the step it goes', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  await ready();
  await act(async () => { handlers.onView?.('a'); });
  await settle();
  expect(facet()).toBeNull();                      // where the voice has it: not news
  await act(async () => { handlers.onView?.('b'); });
  await settle();
  expect(facet()).toBe('viewing b');
  await act(async () => { setPage({ at: 'b', pointed: null }); });
  expect(facet()).toBeNull();
  expect(acts).toEqual([]);                        // nothing about scrolling reaches an act
});

test('anchors the voice scroll only passes on its way are never reported', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  await ready();
  setPage({ at: 'a', pointed: null });
  await act(async () => { handlers.onView?.('b'); });         // passing b…
  await act(async () => { vi.advanceTimersByTime(100); });
  expect(facet()).toBeNull();
  await act(async () => { handlers.onView?.('a'); });         // …and coming to rest on the step
  await settle();
  expect(facet()).toBeNull();
});
