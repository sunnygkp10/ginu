/**
 * htmlpad tasks 1.6 and 2.7 — the page frame. The sandbox attribute and
 * the in-document CSP are the security boundary and are pinned as whole
 * strings: what matters is as much what is ABSENT (every `allow-*` token
 * but `allow-scripts`, any script source but the kit's nonce) as what is
 * present. A change to either must fail here and be argued for.
 */

import { render, waitFor } from '@testing-library/react';
import { act } from 'react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import type { Component } from 'vori-types';

// A plain function, not vi.fn: with a spy, the rejected promise in the
// fetch-failure test surfaced as that test's own error even though the
// frame handles it; a plain function does not.
type Impl = (id: string, version: number) => Promise<string>;
const calls: Array<[string, number]> = [];
let impl: Impl = () => new Promise(() => {});
const fetchPage = {
  mockResolvedValue: (html: string) => { impl = () => Promise.resolve(html); },
  mockReturnValue: (p: Promise<string>) => { impl = () => p; },
  mockImplementation: (f: Impl) => { impl = f; },
  mockReset: () => { calls.length = 0; impl = () => new Promise(() => {}); },
};
vi.mock('./pageSource', () => ({
  fetchPage: (id: string, v: number) => { calls.push([id, v]); return impl(id, v); },
}));

import {
  FETCH_DEADLINE_MS, LOAD_DEADLINE_MS, PageFrame, SANDBOX, cspFor, mintNonce, navigatingElements,
  pageDocFor, pagePreamble,
} from './PageFrame';
import { KIT_JS } from './kitScript';

const PAGE: Component = {
  type: 'page', page: 'p-0123abcd', version: 1, title: 'Review: token refresh',
  text: '# Review: token refresh\n\n## Summary',
};
const FRAGMENT = '<article data-page="plain" data-title="T"><section id="a" data-label="A"><h2>A</h2></section></article>';

const frame = () => document.querySelector('iframe') as HTMLIFrameElement | null;
const plain = () => document.querySelector('[data-testid="plain"]');

function mount() {
  return render(<PageFrame obj={PAGE} fallback={<pre data-testid="plain">plain form</pre>} />);
}

beforeEach(() => fetchPage.mockReset());
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('PageFrame', () => {
  test('the sandbox attribute is exactly allow-scripts — nothing else, never same-origin', async () => {
    fetchPage.mockResolvedValue(FRAGMENT);
    mount();
    await waitFor(() => expect(frame()).not.toBeNull());
    expect(frame()!.getAttribute('sandbox')).toBe('allow-scripts');
    expect(SANDBOX).toBe('allow-scripts');
    expect(SANDBOX).not.toMatch(/same-origin|popups|forms|modals|top-navigation|downloads/);
  });

  test('the CSP is pinned verbatim, first in head: script only by the kit nonce', async () => {
    expect(cspFor('N0nce')).toBe("default-src 'none'; script-src 'nonce-N0nce'; "
      + "style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; "
      + "form-action 'none'");
    const scriptSrc = /script-src ([^;]*)/.exec(cspFor('x'))?.[1];
    expect(scriptSrc).toBe("'nonce-x'");          // no unsafe-*, no self, no scheme
    fetchPage.mockResolvedValue(FRAGMENT);
    mount();
    await waitFor(() => expect(frame()).not.toBeNull());
    const doc = frame()!.getAttribute('srcdoc') ?? '';
    const nonce = /script-src 'nonce-([^']+)'/.exec(doc)?.[1] ?? '';
    expect(nonce.length).toBeGreaterThanOrEqual(22);
    const head = doc.slice(doc.indexOf('<head>') + '<head>'.length).trimStart();
    expect(head.startsWith(`<meta http-equiv="Content-Security-Policy" content="${cspFor(nonce)}">`)).toBe(true);
    // the kit, and only the kit, carries the nonce, straight after the policy
    const afterCsp = head.slice(head.indexOf('>') + 1).trimStart();
    expect(afterCsp.startsWith(`<script nonce="${nonce}">${KIT_JS}</script>`)).toBe(true);
    expect(doc.split(`nonce="${nonce}"`).length - 1).toBe(1);
    expect(doc).toContain(FRAGMENT);
    expect(calls).toContainEqual(['p-0123abcd', 1]);
  });

  test('a nonce is fresh per mount', () => {
    const a = mintNonce();
    const b = mintNonce();
    expect(a).not.toBe(b);
    expect(atob(a)).toHaveLength(16);
  });

  test('the kit cannot close its own script element', () => {
    expect(KIT_JS).not.toMatch(/<\/script/i);
    expect(KIT_JS).not.toMatch(/<!--/);
  });

  test('the preamble and the page come before nothing of the app', () => {
    const doc = pageDocFor(FRAGMENT, null, 'n');
    // the fragment is the body, verbatim, after the policy, kit and preamble
    expect(doc.indexOf('Content-Security-Policy')).toBeLessThan(doc.indexOf('<script'));
    expect(doc.indexOf('</script>')).toBeLessThan(doc.indexOf('<style>'));
    expect(doc.indexOf('</style>')).toBeLessThan(doc.indexOf(FRAGMENT));
    // one script element: the kit's
    expect(doc.match(/<script/gi)).toHaveLength(1);
    expect(doc).not.toContain('<base');
  });

  test('the preamble resolves only document tokens, never app colours', () => {
    const host = document.createElement('div');
    host.style.setProperty('--doc-ink', 'sentinel-ink');
    host.style.setProperty('--font-prose', 'Charter, serif');
    host.style.setProperty('--fg', 'sentinel-fg');
    document.body.appendChild(host);
    const css = pagePreamble(host);
    host.remove();
    expect(css).toContain('--doc-ink: sentinel-ink;');
    expect(css).toContain('--font-prose: Charter, serif;');
    expect(css).not.toContain('--fg:');
    expect(css).not.toMatch(/font-size:\s*\d/);
  });

  test('a fragment that could navigate its frame is never mounted', async () => {
    // measured: a body <meta http-equiv=refresh> navigates a frame through
    // the nonce policy, and the kit dies with the document
    for (const [frag, el] of [
      ['<meta http-equiv="refresh" content="0;url=https://x.invalid">', 'meta'],
      ['<base href="https://x.invalid/">', 'base'],
      ['<a href="https://x.invalid">x</a>', 'a'],
      ['<svg><a href="https://x.invalid"><text>x</text></a></svg>', 'a'],
      ['<form action="https://x.invalid"><button>go</button></form>', 'form'],
      ['<iframe srcdoc="x"></iframe>', 'iframe'],
      ['<object data="x"></object>', 'object'],
      ['<embed src="x">', 'embed'],
      // rel=author: happy-dom's DOMParser, unlike a browser's, would fetch a stylesheet
      ['<link rel="author" href="https://x.invalid/a">', 'link'],
      ['<map><area href="https://x.invalid"></map>', 'area'],
    ] as const) {
      expect(navigatingElements(FRAGMENT.replace('<h2>A</h2>', `<h2>A</h2>${frag}`))).toContain(el);
    }
    expect(navigatingElements(FRAGMENT)).toEqual([]);
    // script is the nonce policy's to stop, not this list's
    expect(navigatingElements('<article><script>x()</script></article>')).toEqual([]);

    fetchPage.mockResolvedValue(FRAGMENT.replace('<h2>A</h2>', '<h2>A</h2><meta http-equiv="refresh" content="0">'));
    mount();
    await waitFor(() => expect(plain()).not.toBeNull());
    expect(frame()).toBeNull();
    expect(document.querySelector('[data-page-frame]')!.getAttribute('data-page-frame')).toBe('refused');
  });

  test('a fetch that fails shows the plain form and no frame', async () => {
    fetchPage.mockImplementation(() => Promise.reject(new Error('404')));
    mount();
    await waitFor(() => expect(plain()).not.toBeNull());
    expect(frame()).toBeNull();
  });

  test('a slow fetch shows the plain form at the deadline, and the page if it lands later', async () => {
    vi.useFakeTimers();
    let land: (html: string) => void = () => {};
    fetchPage.mockReturnValue(new Promise((resolve) => { land = resolve; }));
    mount();
    expect(plain()).toBeNull();          // within the deadline: nothing, no flash
    expect(frame()).toBeNull();
    await act(async () => { vi.advanceTimersByTime(FETCH_DEADLINE_MS + 1); });
    expect(plain()).not.toBeNull();
    expect(frame()).toBeNull();
    await act(async () => { land(FRAGMENT); });
    expect(frame()).not.toBeNull();
    expect(plain()).toBeNull();
  });

  test('a frame that never loads falls back to the plain form', async () => {
    // swallow the one event the host waits for (SurfaceFrame.test's method:
    // happy-dom loads a srcdoc frame fine, so the failure is induced)
    const proto = window.HTMLIFrameElement.prototype;
    const real = proto.dispatchEvent;
    vi.spyOn(proto, 'dispatchEvent').mockImplementation(function (this: HTMLIFrameElement, e: Event) {
      return e.type === 'load' ? true : real.call(this, e);
    });
    vi.useFakeTimers();
    fetchPage.mockResolvedValue(FRAGMENT);
    mount();
    await act(async () => {});
    expect(frame()).not.toBeNull();
    await act(async () => { vi.advanceTimersByTime(LOAD_DEADLINE_MS + 1); });
    expect(frame()).toBeNull();
    expect(plain()).not.toBeNull();
  });

  test('a frame that loads in time keeps rendering', async () => {
    vi.useFakeTimers();
    fetchPage.mockResolvedValue(FRAGMENT);
    mount();
    await act(async () => {});
    await act(async () => { vi.advanceTimersByTime(LOAD_DEADLINE_MS + 1); });
    expect(frame()).not.toBeNull();
    expect(plain()).toBeNull();
  });
});
