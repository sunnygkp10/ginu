/**
 * The Settings… menu item (§11.1, row 6.6): the shell shows/focuses the
 * window and emits `vori://open-settings` with nowhere of its own to
 * navigate to — the page is the only party that knows what `/settings`
 * means. Before this, nothing in `vori-web/src` listened for the event at
 * all, so choosing the item did nothing.
 */
import { act, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { App } from './App';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';
import { useStage } from '../attention/stage';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn(), bindTransport: vi.fn() },
  initConnection: vi.fn(),
}));

// `useIsDesktop` reads its media query once at import, so a test cannot
// steer it with matchMedia; this is the width the file runs at (desktop unless a test says phone).
const width = vi.hoisted(() => ({ desktop: true }));
vi.mock('./useBreakpoint', () => ({ useIsDesktop: () => width.desktop }));

vi.mock('../screens/memory/MemoryScreen', () => ({
  MemoryScreen: () => <div data-testid="memory-screen" />,
}));

vi.mock('../screens/home/HomeScreen', () => ({
  HomeScreen: () => <div data-testid="home-screen" />,
}));

function fakeTauriEvent() {
  const handlers = new Map<string, (event: { payload?: unknown }) => void>();
  return {
    api: {
      listen: vi.fn((name: string, cb: (event: { payload?: unknown }) => void) => {
        handlers.set(name, cb);
      }),
      emit: vi.fn(),
    },
    fire: (name: string) => handlers.get(name)?.({}),
  };
}

beforeEach(() => {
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
  width.desktop = true;
  delete (window as unknown as { __TAURI__?: unknown }).__TAURI__;
  vi.restoreAllMocks();
});

describe('the Settings… menu item navigates the page (§11.1, row 6.6)', () => {
  test('vori://open-settings navigates to /settings', async () => {
    const tauri = fakeTauriEvent();
    (window as unknown as { __TAURI__?: unknown }).__TAURI__ = { event: tauri.api };

    render(<MemoryRouter initialEntries={['/']}><App /></MemoryRouter>);
    expect(screen.queryAllByText(/Choose your theme/)).toHaveLength(0);

    await act(async () => { tauri.fire('vori://open-settings'); });

    // `/settings` (no group) lands on the first group, Appearance. The
    // crossfade can keep the outgoing section's node around briefly, so
    // this checks presence rather than a single instance.
    expect(screen.queryAllByText(/Choose your theme/).length).toBeGreaterThan(0);
  });

  test('a plain browser tab (no __TAURI__) never throws wiring the listener', () => {
    expect(() =>
      render(<MemoryRouter initialEntries={['/']}><App /></MemoryRouter>),
    ).not.toThrow();
  });
});

describe('a remote client with an unfinished host never renders onboarding', () => {
  const BASE_SESSION = useSession.getState().data;

  function setURL(url: string) {
    (window as unknown as { happyDOM: { setURL(url: string): void } }).happyDOM.setURL(url);
  }

  function seedOnboardingStep(step: string) {
    useSession.getState().apply({
      ...BASE_SESSION,
      onboarding: {
        step, steps: {}, prereqs: [], clis: [], engine: '',
        agreement: { version: '', accepted_at: '' },
        scan: { state: 'idle', groups: [], roots: [] },
        import: { state: 'idle', done: 0, total: 0, errors: [] },
        imports: [],
      },
    } as never, 1);
  }

  afterEach(() => {
    useSession.getState().apply(BASE_SESSION, -1);
    setURL('http://localhost:3000/');
    localStorage.clear();
  });

  test('local client with a step outstanding shows onboarding, exactly as before', () => {
    setURL('http://localhost:3000/');
    seedOnboardingStep('engine');

    render(<MemoryRouter initialEntries={['/']}><App /></MemoryRouter>);

    expect(screen.getByRole('button', { name: /^continue$/i })).toBeInTheDocument();
    expect(screen.queryByText(/still setting up/i)).not.toBeInTheDocument();
  });

  test('remote client with a step outstanding shows the setup-unfinished message, not onboarding', () => {
    setURL('https://remote.ginu.ai/r');
    localStorage.setItem('vori.credential', 'cred');
    seedOnboardingStep('engine');

    render(<MemoryRouter initialEntries={['/']}><App /></MemoryRouter>);

    expect(screen.getByText(/still setting up/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^continue$/i })).not.toBeInTheDocument();
  });

  test('remote client with no step outstanding renders the normal app', () => {
    setURL('https://remote.ginu.ai/r');
    localStorage.setItem('vori.credential', 'cred');
    // No onboarding field at all — the ordinary post-setup state.

    render(<MemoryRouter initialEntries={['/']}><App /></MemoryRouter>);

    expect(screen.queryByText(/still setting up/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^continue$/i })).not.toBeInTheDocument();
  });
});

describe('a session that dies mid-onboarding is not a hung button forever', () => {
  const BASE_SESSION = useSession.getState().data;

  function seedOnboardingStep(step: string) {
    useSession.getState().apply({
      ...BASE_SESSION,
      onboarding: {
        step, steps: {}, prereqs: [], clis: [], engine: '',
        agreement: { version: '', accepted_at: '' },
        scan: { state: 'idle', groups: [], roots: [] },
        import: { state: 'idle', done: 0, total: 0, errors: [] },
        imports: [],
      },
    } as never, 1);
  }

  afterEach(() => {
    useSession.getState().apply(BASE_SESSION, -1);
    useLive.getState().setConn('live');
  });

  test('onboarding used to have no recovery overlay at all when the connection went unreachable', () => {
    seedOnboardingStep('engine');
    useLive.getState().setConn('unreachable');

    render(<MemoryRouter initialEntries={['/']}><App /></MemoryRouter>);

    // The regression this guards: `App.tsx`'s onboarding branch used to
    // return `<OnboardingScreen />` alone, so a session that crashed while
    // a "Continue"/"accepting…" button was pending left the page looking
    // permanently stuck — nothing on screen ever said the session had
    // stopped. `UnreachableOverlay` is the same recovery surface every
    // other screen already gets.
    expect(screen.getByText(/unreachable/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^retry$/i })).toBeInTheDocument();
  });
});

describe('a path with no route lands on Home, never an empty screen', () => {
  // After pairing the phone sits at `/r` or `/r/<token>`; nothing routed
  // there, so <Routes> rendered nothing until Home was tapped.
  test.each(['/', '/r', '/r/abc123', '/no/such/place'])('%s renders Home content', async (path) => {
    render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>);
    await act(async () => {});
    expect(screen.queryAllByTestId('home-screen').length).toBeGreaterThan(0);
  });
});

describe('the phone-only hubs on desktop', () => {
  function Where() {
    return <div data-testid="where">{useLocation().pathname}</div>;
  }
  const mediaMatches = (desktop: boolean) => { width.desktop = desktop; };
  const visit = async (path: string) => {
    render(<MemoryRouter initialEntries={[path]}><Where /><App /></MemoryRouter>);
    await act(async () => {});
    return screen.getByTestId('where').textContent;
  };

  test.each([
    ['/live', '/agents'],
    ['/library', '/work/projects'],
    ['/more', '/settings/profile'],
  ])('desktop: %s lands on %s', async (from, to) => {
    mediaMatches(true);
    expect(await visit(from)).toBe(to);
  });

  test('desktop: /attention lands Home and opens the overlay', async () => {
    mediaMatches(true);
    useStage.setState({ panelOpen: false });
    expect(await visit('/attention')).toBe('/');
    expect(useStage.getState().panelOpen).toBe(true);
  });

  test.each(['/live', '/library', '/more', '/attention'])(
    'phone: %s stays put and shows its title', async (path) => {
      mediaMatches(false);
      useStage.setState({ panelOpen: false });
      expect(await visit(path)).toBe(path);
      // the title is the top bar's now (phoneChrome), not a heading of the page's own
      expect(screen.getAllByText(path.slice(1).replace(/^./, (c) => c.toUpperCase())).length)
        .toBeGreaterThan(0);
      expect(useStage.getState().panelOpen).toBe(false);
    });
});

describe('window.__ginuBack, the native shells\' hook', () => {
  function Where() { return <div data-testid="where">{useLocation().pathname}</div>; }
  const mount = async (path: string) => {
    width.desktop = false;
    render(<MemoryRouter initialEntries={[path]}><Where /><App /></MemoryRouter>);
    await act(async () => {});
  };

  test('on an inner page it goes back to the parent and says true', async () => {
    await mount('/agents');
    let went: boolean | undefined;
    act(() => { went = window.__ginuBack?.(); });
    expect(went).toBe(true);
    expect(screen.getByTestId('where').textContent).toBe('/live');
  });

  test('on Home it does nothing and says false, so Android backgrounds the app', async () => {
    await mount('/');
    let went: boolean | undefined;
    act(() => { went = window.__ginuBack?.(); });
    expect(went).toBe(false);
    expect(screen.getByTestId('where').textContent).toBe('/');
  });
});

describe('nothing is hidden on a phone (mobile nav v2 reverses R1)', () => {
  test.each([true, false])('/memory renders MemoryScreen, not Home (desktop=%s)', async (desktop) => {
    width.desktop = desktop;
    render(<MemoryRouter initialEntries={['/memory']}><App /></MemoryRouter>);
    await act(async () => {});
    expect(screen.queryAllByTestId('memory-screen').length).toBeGreaterThan(0);
    expect(screen.queryAllByTestId('home-screen').length).toBe(0);
  });
});
