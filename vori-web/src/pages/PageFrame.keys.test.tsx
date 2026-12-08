/**
 * Slide mode keys, host side. The kit's own arrow listener lives inside the
 * sandboxed frame and only hears keys once the frame has focus, so the host
 * forwards ← → as `{t:'step'}` through the bridge — no click first — unless
 * focus is somewhere that uses the arrows itself.
 */
import { render, waitFor } from '@testing-library/react';
import { act } from 'react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { Component } from 'vori-types';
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

import { PageFrame } from './PageFrame';

const PAGE: Component = { type: 'page', page: 'p-keys0001', version: 1, title: 'T', text: '## A' };
const frame = () => document.querySelector('iframe');
const steps = () => fake.post.mock.calls.map((c) => (c as unknown[])[0] as { t: string; d?: number }).filter((m) => m.t === 'step');

async function ready() {
  render(<PageFrame obj={PAGE} fallback={<pre>plain form</pre>} />);
  await waitFor(() => expect(frame()).not.toBeNull());
  await act(async () => { frame()!.dispatchEvent(new Event('load')); });
  fake.ready = true;
  await act(async () => { handlers.onReady?.('2', ['a', 'b']); });
}
const press = (key: string, target: Element | Window = window, init: KeyboardEventInit = {}) => {
  const e = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init });
  (target instanceof Window ? document.body : target).dispatchEvent(e);
  return e;
};

beforeEach(() => { handlers = {}; fake.ready = false; fake.post.mockClear(); });
afterEach(() => { document.body.innerHTML = ''; });

test('an arrow key turns the slide with no click in the frame first', async () => {
  await ready();
  press('ArrowRight');
  press('ArrowLeft');
  expect(steps()).toEqual([{ t: 'step', d: 1 }, { t: 'step', d: -1 }]);
});

test('typing in the composer keeps its arrows', async () => {
  await ready();
  for (const tag of ['textarea', 'input']) {
    const el = document.body.appendChild(document.createElement(tag));
    press('ArrowRight', el);
  }
  const ce = document.body.appendChild(document.createElement('div'));
  ce.setAttribute('contenteditable', 'true');
  Object.defineProperty(ce, 'isContentEditable', { value: true });
  press('ArrowLeft', ce);
  expect(steps()).toEqual([]);
});

test('a slider, and an overlay that owns the arrows, keep them', async () => {
  await ready();
  const s = document.body.appendChild(document.createElement('div'));
  s.setAttribute('role', 'slider');
  press('ArrowRight', s);
  expect(steps()).toEqual([]);
  s.remove();
  const o = document.body.appendChild(document.createElement('div'));
  o.setAttribute('data-owns-arrows', '');
  press('ArrowRight');
  expect(steps()).toEqual([]);
});

test('modified or already-handled keys, and a kit that is not ready, are left alone', async () => {
  await ready();
  press('ArrowRight', window, { metaKey: true });
  press('ArrowRight', window, { altKey: true });
  const handled = new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true });
  handled.preventDefault();
  document.body.dispatchEvent(handled);
  expect(steps()).toEqual([]);
  fake.ready = false;
  press('ArrowRight');
  expect(steps()).toEqual([]);
});
