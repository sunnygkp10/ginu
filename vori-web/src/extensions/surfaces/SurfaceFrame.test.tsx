/**
 * extensions/22 — the surface sandbox. Two of these assertions are the
 * security boundary itself and are pinned deliberately: the `sandbox`
 * attribute is compared as a whole string, not searched for tokens, because
 * what matters is as much what is ABSENT (`allow-same-origin`,
 * `allow-scripts`, `allow-forms`, `allow-modals`, `allow-top-navigation`)
 * as what is present; and the in-document CSP is checked verbatim. A change
 * to either should fail here and be argued for, never land quietly.
 */

import { render, screen } from '@testing-library/react';
import { act } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Component } from 'vori-types';
import { ROLE_CLASS } from '../../app/type';
import { CSP, LOAD_DEADLINE_MS, SANDBOX, SurfaceFrame, srcDocFor } from './SurfaceFrame';

const surface = (doc: string): Component => ({
  type: 'surface',
  surface: 'ticket-report',
  title: 'Ticket Report',
  text: 'headline: Overnight',
  doc,
});

const DOC = '<style>h1 { color: var(--fg); }</style>\n<h1>Overnight</h1>';

function frame() {
  return document.querySelector('iframe') as HTMLIFrameElement | null;
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();   // the deadline test stubs an iframe's load event
});

describe('SurfaceFrame', () => {
  test('the sandbox attribute is exactly the two popup tokens', () => {
    render(<SurfaceFrame obj={surface(DOC)} fallback={<pre>plain</pre>} />);
    expect(frame()?.getAttribute('sandbox')).toBe('allow-popups allow-popups-to-escape-sandbox');
    expect(SANDBOX).toBe('allow-popups allow-popups-to-escape-sandbox');
  });

  test('nothing that would let a surface reach the app is granted', () => {
    render(<SurfaceFrame obj={surface(DOC)} fallback={<pre>plain</pre>} />);
    const sandbox = frame()?.getAttribute('sandbox') ?? '';
    for (const token of ['allow-same-origin', 'allow-scripts', 'allow-forms',
      'allow-modals', 'allow-top-navigation', 'allow-downloads',
      'allow-pointer-lock', 'allow-presentation']) {
      expect(sandbox).not.toContain(token);
    }
  });

  test('the document carries the CSP meta tag, verbatim', () => {
    render(<SurfaceFrame obj={surface(DOC)} fallback={<pre>plain</pre>} />);
    const doc = frame()?.getAttribute('srcdoc') ?? '';
    expect(doc).toContain(
      `<meta http-equiv="Content-Security-Policy" content="${CSP}">`,
    );
    expect(CSP).toBe("default-src 'none'; style-src 'unsafe-inline'; img-src data:");
  });

  test('links open a new tab rather than navigating the frame', () => {
    render(<SurfaceFrame obj={surface(DOC)} fallback={<pre>plain</pre>} />);
    expect(frame()?.getAttribute('srcdoc') ?? '').toContain('<base target="_blank">');
  });

  test('the trusted preamble comes before the surface\'s own style', () => {
    const doc = srcDocFor(DOC, null);
    const csp = doc.indexOf('Content-Security-Policy');
    const preamble = doc.indexOf('.text-body');
    const own = doc.indexOf('h1 { color: var(--fg); }');
    expect(csp).toBeGreaterThan(-1);
    expect(preamble).toBeGreaterThan(csp);
    expect(own).toBeGreaterThan(preamble);
  });

  test('the preamble defines the six type roles and the colour tokens', () => {
    const doc = srcDocFor(DOC, null);
    for (const [role, cls] of Object.entries(ROLE_CLASS)) {
      expect(doc).toContain(`.${cls} { font-size: var(--fs-${role}); }`);
    }
    // the surface's markup is passed through untouched — Python already
    // filled, escaped and scrubbed it
    expect(doc).toContain('<h1>Overnight</h1>');
  });

  test('an empty document falls back to the plain form', () => {
    render(<SurfaceFrame obj={surface('   ')} fallback={<pre>plain</pre>} />);
    expect(screen.getByText('plain')).toBeInTheDocument();
    expect(frame()).toBeNull();
  });

  test('a frame that never loads falls back to the plain form on the deadline', () => {
    // The condition being simulated is precisely "the load event never
    // arrives" — a frame the browser never finished. happy-dom loads a
    // srcdoc frame perfectly well (the test below relies on that), so the
    // failure has to be induced by swallowing the one event the host waits
    // for, rather than by feeding it a document it dislikes.
    const proto = window.HTMLIFrameElement.prototype;
    const real = proto.dispatchEvent;
    vi.spyOn(proto, 'dispatchEvent').mockImplementation(function (this: HTMLIFrameElement, e: Event) {
      return e.type === 'load' ? true : real.call(this, e);
    });
    vi.useFakeTimers();
    render(<SurfaceFrame obj={surface(DOC)} fallback={<pre>plain</pre>} />);
    expect(frame()).not.toBeNull();
    act(() => {
      vi.advanceTimersByTime(LOAD_DEADLINE_MS + 1);
    });
    expect(screen.getByText('plain')).toBeInTheDocument();
    expect(frame()).toBeNull();
  });

  test('a frame that loads in time keeps rendering', () => {
    vi.useFakeTimers();
    render(<SurfaceFrame obj={surface(DOC)} fallback={<pre>plain</pre>} />);
    act(() => {
      vi.advanceTimersByTime(LOAD_DEADLINE_MS + 1);
    });
    expect(frame()).not.toBeNull();
    expect(screen.queryByText('plain')).toBeNull();
  });
});
