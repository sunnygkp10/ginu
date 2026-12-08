/**
 * The frontend guard ON-31 names (onboarding design §10.4): every route
 * renders inside an `ErrorBoundary`, and a stale or missing backend must
 * never turn into a caught crash — a guard at the read site (a nullish
 * fallback, `useWired` disabling a control) is the whole of
 * `frontend-must-tolerate-old-backend`, and this is the test that would
 * have caught the Engine settings incident the boundary's own docstring
 * describes.
 *
 * Three independent perturbations, each isolating one axis a real old or
 * half-booted backend can present:
 *
 *  - `defaults` — every slice at its `createSliceStore` factory default,
 *    the wired store untouched (pristine: `ready: false`) — the app a
 *    fraction of a second after mount, before `hello` has arrived.
 *  - `empty-slices` — every slice's data replaced by `{}` via
 *    `applyPatch`, same untouched wired store. A slice that arrived with
 *    none of its fields (or a screen reading a field with no fallback).
 *  - `acts-null` — slice data back at defaults, but the wired store is
 *    `ready: true` with `acts: null` — a live connection to a server
 *    old enough to send no capability list at all
 *    (`frontend-must-tolerate-old-backend`'s "an older backend"), so
 *    every act-gated control renders as if wired (useWired's own
 *    documented reading of `acts === null`) and any code that reads
 *    `acts.has(...)` directly, bypassing that hook, would throw here.
 *
 * No caught error survives any of the three, for any route — the assertion
 * names the route and the case so a failure says exactly what broke.
 */

import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { App } from './App';
import { AREAS } from '../extensions/areas';
import { ErrorBoundary } from '../components/ErrorBoundary';
import { applyPatch, sliceStores } from '../store/slices';
import { useWiredStore } from '../store/wired';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn(), bindTransport: vi.fn() },
  initConnection: vi.fn(),
}));

/** Every slice's true factory default, snapshotted before any test in
 *  this file touches a store — the `defaults` case restores exactly this. */
const SLICE_DEFAULTS = Object.fromEntries(
  Object.entries(sliceStores).map(([name, store]) => [name, store.getState().data]),
) as Record<string, unknown>;

const PRISTINE_WIRED = { ready: false, slices: new Set<string>(), acts: null, streams: new Set<string>(), queries: null, server: null };

function concretePath(path: string): string {
  // dynamic segments only need to resolve to *some* route, not a real
  // record — every screen below already has to tolerate an id that
  // matches nothing (a stale bookmark, a deleted record)
  return path.replace(/:[^/]+/g, 'x');
}

const STATIC_ROUTES = [
  '/',
  '/agents', '/agents/x',
  '/tasks',
  '/work/projects', '/work/projects/x',
  '/memory',
  '/extensions', '/extensions/settings', '/extensions/vocabulary',
  '/extensions/triggers/x/runs',
  '/extensions/x',
  '/shell', '/shell/x',
  '/settings', '/settings/appearance', '/settings/data',
  '/about/x',
  '/gate',
];

const AREA_ROUTES = AREAS.flatMap((area) => area.routes).map((r) => concretePath(r.path));

const ROUTES = [...new Set([...STATIC_ROUTES, ...AREA_ROUTES])];

type Case = 'defaults' | 'empty-slices' | 'acts-null';
const CASES: Case[] = ['defaults', 'empty-slices', 'acts-null'];

function applyCase(kind: Case): void {
  for (const [name, store] of Object.entries(sliceStores)) {
    if (kind === 'empty-slices') {
      applyPatch(name, {}, 1);
    } else {
      store.getState().apply(SLICE_DEFAULTS[name] as never, kind === 'acts-null' ? 1 : -1);
    }
  }
  if (kind === 'acts-null') {
    useWiredStore.setState({
      ready: true,
      slices: new Set(Object.keys(sliceStores)),
      acts: null,
      streams: new Set(),
      queries: null,
      server: null,
    });
  } else {
    useWiredStore.setState(PRISTINE_WIRED);
  }
}

beforeEach(() => {
  // matchMedia and the resize/intersection observers a full App mount
  // reaches through NavSplit, TopBar and friends — happy-dom ships none
  // of the three, and a route rendering has nothing to do with any of
  // them being real.
  window.matchMedia ??= ((query: string) => ({
    matches: false, media: query, onchange: null,
    addListener: () => {}, removeListener: () => {},
    addEventListener: () => {}, removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
  window.IntersectionObserver ??= Stub as unknown as typeof IntersectionObserver;
  Element.prototype.scrollIntoView ??= () => {};
});

afterEach(() => {
  for (const [name, store] of Object.entries(sliceStores)) {
    store.getState().apply(SLICE_DEFAULTS[name] as never, -1);
  }
  useWiredStore.setState(PRISTINE_WIRED);
  vi.restoreAllMocks();
});

describe('emptyState — every route survives a stale or half-booted backend', () => {
  for (const kind of CASES) {
    for (const route of ROUTES) {
      test(`${route} (${kind})`, () => {
        applyCase(kind);
        const caught: { surface: string; error: Error }[] = [];
        const spy = vi
          .spyOn(ErrorBoundary.prototype, 'componentDidCatch')
          .mockImplementation(function (this: ErrorBoundary, error: Error) {
            caught.push({ surface: this.props.surface, error });
          });

        const { unmount } = render(
          <MemoryRouter initialEntries={[route]}><App /></MemoryRouter>,
        );
        unmount();
        spy.mockRestore();

        expect(
          caught,
          `route ${route} (${kind}) caught: ${caught.map((c) => `${c.surface}: ${c.error.message}`).join('; ')}`,
        ).toEqual([]);
      });
    }
  }
});
