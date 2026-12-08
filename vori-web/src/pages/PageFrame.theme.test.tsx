/**
 * A theme change re-themes an open page in place. Rebuilding the srcdoc
 * reloads the frame and loses the slide, the highlight and the scroll, so the
 * host sends the freshly resolved tokens through the bridge instead and the
 * kit swaps them into its tokens stylesheet.
 */
import { render, waitFor } from '@testing-library/react';
import { act } from 'react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { Component } from 'vori-types';
import type { BridgeHandlers } from './bridge';
import { validHostMsg } from './bridge';
import { useView } from '../store/view';

let handlers: BridgeHandlers = {};
const fake = { ready: false, dropped: 0, post: vi.fn(() => fake.ready), close: () => {} };
vi.mock('./bridge', async (orig) => ({
  ...(await orig<typeof import('./bridge')>()),
  connectPageFrame: (_t: Window, h: BridgeHandlers) => { handlers = h; return fake; },
  pointLimiter: () => () => true,
}));
vi.mock('./pageSource', () => ({
  fetchPage: () => Promise.resolve('<article data-page="plain" data-title="T"><section id="a" data-label="A"><h2>A</h2></section></article>'),
}));
vi.mock('../connection/connection', () => ({ connection: { pageLog: () => {}, act: () => {} } }));

import { PageFrame } from './PageFrame';
import { KIT_JS } from './kitScript';

const PAGE: Component = { type: 'page', page: 'p-theme001', version: 1, title: 'T', text: '## A' };
const frame = () => document.querySelector('iframe');
const themeMsgs = () => fake.post.mock.calls
  .map((c) => (c as unknown[])[0] as { t: string; css?: string }).filter((m) => m.t === 'theme');

/** jsdom does not inherit custom properties, so the host's resolved tokens are
 *  stood in for: `paint` is "the theme the document now has". */
let heading = 'sentinel-warm';
const realGCS = window.getComputedStyle.bind(window);
function paint(accent: string) { heading = accent; }

beforeEach(() => {
  vi.spyOn(window, 'getComputedStyle').mockImplementation((el: Element, pseudo?: string | null) => {
    const real = realGCS(el, pseudo);
    return new Proxy(real, { get: (t, k) => (k === 'getPropertyValue'
      ? (n: string) => (n === '--doc-heading' ? heading : t.getPropertyValue(n)) : Reflect.get(t, k)) });
  });
  handlers = {}; fake.ready = false; fake.post.mockClear(); useView.setState({ resolvedTheme: 'dark-rose' }); paint('sentinel-warm');
});
afterEach(() => { document.body.innerHTML = ''; vi.restoreAllMocks(); });

async function open() {
  render(<PageFrame obj={PAGE} fallback={<pre>plain form</pre>} />);
  await waitFor(() => expect(frame()).not.toBeNull());
  await act(async () => { frame()!.dispatchEvent(new Event('load')); });
  fake.ready = true;
  await act(async () => { handlers.onReady?.('2', ['a']); });
}

test('a theme change sends the new tokens to the live frame and does not reload it', async () => {
  await open();
  const before = frame()!;
  const srcBefore = before.getAttribute('srcdoc');
  fake.post.mockClear();
  paint('sentinel-cool');
  await act(async () => { useView.setState({ resolvedTheme: 'dark-sky' }); });
  expect(frame()).toBe(before);                       // same element: no remount, no reload
  expect(frame()!.getAttribute('srcdoc')).toBe(srcBefore);
  const sent = themeMsgs();
  expect(sent).toHaveLength(1);
  expect(sent[0].css).toContain('--doc-heading: sentinel-cool;');
  expect(sent[0].css).not.toContain('sentinel-warm');
});

test('a theme that moved while the frame was loading is sent when the kit says ready', async () => {
  render(<PageFrame obj={PAGE} fallback={<pre>plain form</pre>} />);
  await waitFor(() => expect(frame()).not.toBeNull());
  await act(async () => { frame()!.dispatchEvent(new Event('load')); });
  paint('sentinel-cool');
  await act(async () => { useView.setState({ resolvedTheme: 'dark-sky' }); });
  expect(themeMsgs()).toHaveLength(0);                // kit not ready: nothing posted
  fake.ready = true;
  await act(async () => { handlers.onReady?.('2', ['a']); });
  expect(themeMsgs().at(-1)?.css).toContain('sentinel-cool');
});

test('the host vocabulary admits a token block and nothing else under `theme`', () => {
  expect(validHostMsg({ t: 'theme', css: ':root {\n  --doc-ink: sentinel-ink;\n}' })).toBe(true);
  expect(validHostMsg({ t: 'theme', css: 'body{display:none}' })).toBe(false);
  expect(validHostMsg({ t: 'theme', css: ':root{}'.padEnd(40_000, ' ') })).toBe(false);
  expect(validHostMsg({ t: 'theme', css: 5 as unknown as string })).toBe(false);
});

test('the kit swaps the token block in place and ignores anything that is not one', () => {
  // run the real kit against a real document, with a stand-in port
  const style = document.createElement('style');
  style.id = 'vori-tokens';
  style.textContent = ':root { --doc-heading: old; }';
  document.head.appendChild(style);
  let onmessage: ((e: { data: unknown }) => void) | null = null;
  const port = { set onmessage(f: typeof onmessage) { onmessage = f; }, postMessage: () => {} };
  const listeners: Array<(e: unknown) => void> = [];
  const realAdd = window.addEventListener.bind(window);
  vi.spyOn(window, 'addEventListener').mockImplementation(((t: string, f: (e: unknown) => void, o?: unknown) => {
    if (t === 'message') listeners.push(f); else realAdd(t, f as EventListener, o as AddEventListenerOptions);
  }) as typeof window.addEventListener);
  vi.spyOn(window, 'setInterval').mockReturnValue(0 as unknown as ReturnType<typeof setInterval>);
  new Function(KIT_JS)();
  listeners[0]({ source: window.parent, data: { t: 'hello' }, ports: [port] });
  onmessage!({ data: { t: 'theme', css: ':root { --doc-heading: new; }' } });
  expect(style.textContent).toBe(':root { --doc-heading: new; }');
  onmessage!({ data: { t: 'theme', css: 'body { display: none }' } });
  expect(style.textContent).toBe(':root { --doc-heading: new; }');
  vi.restoreAllMocks();
});
