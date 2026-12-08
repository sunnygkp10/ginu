/**
 * The cold-start race (blank-first-screen bug): `useWired` is false both
 * before any hello has ever arrived and after one arrives naming a server
 * that genuinely lacks a slice — two different facts that used to render
 * identically. On a remote client (a phone across the relay) the gap
 * before the first hello is wide enough to see, and what showed was
 * "conversation — not wired to a backend yet", which reads as a broken or
 * blank first screen rather than "loading". This pins the user-visible
 * fix: nothing until a hello lands, real content the instant it does, with
 * no navigation required to reveal it.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import {
  useAgents, useAgentsLive, useConversation, useNotices, useProjects, useSession, useStreams,
} from '../../store/slices';
import { useFocused } from '../../store/focused';
import { useView } from '../../store/view';
import { useWiredStore } from '../../store/wired';
import { HomeScreen } from './HomeScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const BASE_SESSION = useSession.getState().data;
const BASE_CONVERSATION = useConversation.getState().data;

afterEach(() => {
  useWiredStore.setState({
    ready: false, slices: new Set(), acts: null, streams: new Set(), queries: null, server: null,
  });
  useSession.getState().apply(BASE_SESSION, -1);
  useConversation.getState().apply(BASE_CONVERSATION, -1);
  useView.setState({ streamsRegisterCollapsed: true });
  vi.clearAllMocks();
});

describe('HomeScreen — before the first hello lands', () => {
  test('shows nothing yet, never the "not wired" message meant for a server that lacks the feature', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    expect(screen.queryByText(/not wired to a backend yet/)).not.toBeInTheDocument();
  });

  test('renders real content the instant hello lands — no navigation required', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    expect(screen.queryByText('Start conversation')).not.toBeInTheDocument();

    // The hello: the same two writes `Connection.handle('hello', …)` makes,
    // in the same order, with nothing else (no route change, no tap) in
    // between.
    act(() => {
      useSession.getState().apply({ ...BASE_SESSION, landing: true }, 1);
      useConversation.getState().apply(BASE_CONVERSATION, 1);
      useWiredStore.getState().setFromHello({ conversation: 1, session: 1 });
    });

    expect(screen.getByText('Start conversation')).toBeInTheDocument();
    expect(screen.queryByText(/not wired to a backend yet/)).not.toBeInTheDocument();
  });
});

/**
 * The streams block above the orbits used to dominate the overview — every
 * closed stream stayed on
 * screen at reduced opacity forever, and the block was always open. Three
 * fixes, all user-visible: a `done` stream never renders here at all (its
 * file and slug are untouched — decision 0035, `work stream own` puts it
 * back), the block is collapsed on first paint and names how many rows are
 * live while it is, and a per-row control closes a stream without leaving
 * this screen.
 */
describe('HomeScreen — the owned-work register', () => {
  const wire = (streams: any[], acts: string[] = ['stream_done']) => {
    act(() => {
      // NOT `landing: true` — the landing state replaces the overview
      // entirely, and the register lives in the overview body.
      useSession.getState().apply({ ...BASE_SESSION, landing: false }, 1);
      useConversation.getState().apply(BASE_CONVERSATION, 1);
      useProjects.getState().apply(
        { products: [], projects: [], active: '', streams } as any, 1);
      useWiredStore.getState().setFromHello(
        { conversation: 1, session: 1, projects: 1, agents: 1 }, acts);
    });
  };

  const row = (name: string, state: string, slug = name) => ({
    slug, name, kind: 'loose', project: '', state,
    done: null, remaining: null, unresolved: false,
    done_when: '', touched_at: 0, done_at: 0,
  });

  const expand = () => fireEvent.click(screen.getByRole('button', { name: /streams/ }));

  test('a done stream never renders here, folded or not', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wire([row('finished thing', 'done'), row('live thing', 'owned')]);
    expand();

    // breaking StreamsRegisterPane's `state === 'owned' || state === 'parked'`
    // filter back to the old `state !== 'parked'` reading would print this
    expect(screen.queryByText('finished thing')).not.toBeInTheDocument();
    expect(screen.getByText('live thing')).toBeInTheDocument();
  });

  test('the incognito banner renders after the streams section, not above it', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wire([row('live thing', 'owned')]);
    act(() => { useSession.getState().apply({ ...BASE_SESSION, landing: false, incognito: true } as any, 2); });
    const toggle = screen.getByRole('button', { name: /streams/ });
    const banner = screen.getByTestId('incognito-banner');
    // DOCUMENT_POSITION_FOLLOWING: the banner comes after the streams header
    expect(toggle.compareDocumentPosition(banner) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test('a register of only closed streams shows nothing at all', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wire([row('finished thing', 'done')]);

    expect(screen.queryByText('finished thing')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /streams/ })).not.toBeInTheDocument();
  });

  test('collapsed on first paint, naming how many rows are live', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wire([row('c-parked', 'parked'), row('b-live', 'owned'), row('a-closed', 'done')]);

    const toggle = screen.getByRole('button', { name: /streams/ });
    // only the owned row counts: done is closed, parked is backlog
    expect(toggle).toHaveTextContent('streams · 1');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByText('b-live')).not.toBeInTheDocument();
    expect(screen.queryByText('c-parked')).not.toBeInTheDocument();
  });

  test('expanding lists owned only, parked sits behind one line, and the toggle persists through the shared view store', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wire([row('c-parked', 'parked'), row('d-parked', 'parked'), row('a-owned', 'owned')]);
    expect(useView.getState().streamsRegisterCollapsed).toBe(true);

    expand();

    expect(useView.getState().streamsRegisterCollapsed).toBe(false);
    expect(screen.getAllByText(/^(owned|parked)$/).map((n) => n.textContent)).toEqual(['owned']);
    expect(screen.queryByText('c-parked')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /2 parked/ }));
    expect(screen.getByText('c-parked')).toBeInTheDocument();
    expect(screen.getByText('d-parked')).toBeInTheDocument();
  });

  test('a register of only parked streams still shows, counting zero owned', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wire([row('c-parked', 'parked')]);
    expect(screen.getByRole('button', { name: /streams/ })).toHaveTextContent('streams · 0');
  });

  test('a register change pushed on the streams slice updates the count without a reload', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wire([row('a', 'owned'), row('b', 'owned')]);
    expect(screen.getByRole('button', { name: /streams/ })).toHaveTextContent('streams · 2');
    act(() => {
      useProjects.getState().apply(
        { products: [], projects: [], active: '', streams: [row('a', 'owned'), row('b', 'parked')] } as any, 2);
    });
    expect(screen.getByRole('button', { name: /streams/ })).toHaveTextContent('streams · 1');
  });

  test('the remove control closes the row through stream_done, by slug — and never navigates the row', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wire([row('write the beach report', 'owned', 'write-the-beach-report')]);
    expand();

    fireEvent.click(screen.getByRole('button', { name: 'remove write the beach report from the register' }));

    expect(connection.act).toHaveBeenCalledWith(
      'stream_done', { name: 'write-the-beach-report' }, expect.any(Function));
    expect(screen.getByRole('button', { name: 'remove write the beach report from the register' })).toHaveAttribute('aria-busy', 'true');
  });

  test('a server that does not serve stream_done still shows the register, but not the remove control', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    // an explicit empty acts list (not the old-server `undefined` case) —
    // the row itself must never depend on the remove control being wired
    wire([row('live thing', 'owned')], []);
    expand();

    expect(screen.getByText('live thing')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /remove live thing/ })).not.toBeInTheDocument();
  });
});

/**
 * VS Code design §2.3 (T7, T35): Home's "Turn on voice" banner. It must never
 * dereference `/health`'s `local_audio` unguarded — `undefined` (an old
 * engine, or the first poll still pending) and `true` both read as "say
 * nothing", exactly like `false` reads as "show it". `attached_external`
 * (a session started from a terminal) suppresses it regardless. Since T35
 * the confirm starts audio in the running engine: no restart, no lane count.
 */
describe('HomeScreen — the "Turn on voice" banner (VS Code design §2.3, T35)', () => {
  const wireLanding = () => {
    act(() => {
      useSession.getState().apply({ ...BASE_SESSION, landing: true }, 1);
      useConversation.getState().apply(BASE_CONVERSATION, 1);
      useWiredStore.getState().setFromHello({ conversation: 1, session: 1 });
    });
  };

  /** `health` stands in for the Rust `engine_health` command's answer —
   *  never a direct `fetch`, which is blocked cross-origin in the real app
   *  (`tauri://localhost` vs. the engine's un-CORS'd `127.0.0.1:8765`) and
   *  which the suite proves the hook no longer touches at all, below. */
  function fakeShell(overrides: { attached_external?: boolean; health?: unknown; turnOn?: () => Promise<unknown> } = {}) {
    const invoke = vi.fn((cmd: string) => {
      if (cmd === 'first_run_state') return Promise.resolve({ attached_external: overrides.attached_external ?? false });
      if (cmd === 'engine_health') return Promise.resolve(overrides.health ?? {});
      if (cmd === 'turn_on_voice' && overrides.turnOn) return overrides.turnOn();
      return Promise.resolve(undefined);
    });
    (window as unknown as { __TAURI__?: unknown }).__TAURI__ = {
      core: { invoke }, event: { listen: vi.fn(), emit: vi.fn() },
    };
    return invoke;
  }

  afterEach(() => {
    delete (window as unknown as { __TAURI__?: unknown }).__TAURI__;
    vi.unstubAllGlobals();
  });

  test('in a browser tab (no shell), the banner never renders and nothing is ever fetched', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireLanding();

    await new Promise((r) => setTimeout(r, 0));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.queryByText(/Voice is off/)).not.toBeInTheDocument();
  });

  test('local_audio undefined (an old engine with no /health field) shows nothing', async () => {
    const invoke = fakeShell({ health: {} });
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireLanding();

    await waitFor(() => expect(invoke).toHaveBeenCalledWith('engine_health'));
    expect(screen.queryByText(/Voice is off/)).not.toBeInTheDocument();
  });

  test('local_audio true shows nothing', async () => {
    const invoke = fakeShell({ health: { local_audio: true, lanes_live: 0 } });
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireLanding();

    await waitFor(() => expect(invoke).toHaveBeenCalledWith('engine_health'));
    expect(screen.queryByText(/Voice is off/)).not.toBeInTheDocument();
  });

  test('attached_external suppresses the banner even though local_audio is false', async () => {
    const invoke = fakeShell({ attached_external: true, health: { local_audio: false, lanes_live: 3 } });
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireLanding();

    await waitFor(() => expect(invoke).toHaveBeenCalledWith('engine_health'));
    await screen.findByText('Ready when you are.');
    expect(screen.queryByText(/Voice is off/)).not.toBeInTheDocument();
  });

  test('never fetches directly — the CORS gap this hook exists to route around', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    fakeShell({ health: { local_audio: false, lanes_live: 2 } });
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireLanding();

    await screen.findByRole('button', { name: 'Turn on voice' });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test('local_audio strictly false, this shell owning the child: the confirm says it opens the mic and stops nothing, then starts voice in place', async () => {
    const invoke = fakeShell({
      health: { local_audio: false, lanes_live: 2 },
      turnOn: () => Promise.resolve('voice is on (earphones mode)'),
    });
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireLanding();

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on voice' }));
    expect(await screen.findByText('This opens the microphone. Nothing running stops.')).toBeInTheDocument();
    expect(screen.queryByText(/will be interrupted/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'confirm' }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('turn_on_voice'));
    // Gone at once, without waiting for the next /health poll to read true.
    await waitFor(() => expect(screen.queryByText(/Voice is off/)).not.toBeInTheDocument());
  });

  test('a refusal keeps the banner and shows the engine\'s reason', async () => {
    fakeShell({
      health: { local_audio: false, lanes_live: 0 },
      turnOn: () => Promise.reject('this machine has no input device'),
    });
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireLanding();

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on voice' }));
    fireEvent.click(await screen.findByRole('button', { name: 'confirm' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('this machine has no input device');
    expect(screen.getByText(/Voice is off/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Turn on voice' })).toBeInTheDocument();
  });

  test('cancel drops back to the plain offer without restarting anything', async () => {
    const invoke = fakeShell({ health: { local_audio: false, lanes_live: 1 } });
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireLanding();

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on voice' }));
    fireEvent.click(await screen.findByRole('button', { name: 'cancel' }));

    expect(await screen.findByRole('button', { name: 'Turn on voice' })).toBeInTheDocument();
    expect(invoke).not.toHaveBeenCalledWith('turn_on_voice');
  });
});

/**
 * Phone Home payload, option 1: Home draws from two small projections —
 * `agents_live` for the instrument, `streams` for the register — so a relay
 * paints it in about a second instead of after the ~1 MB of `agents` and
 * `projects` it used to wait on. An older backend serves neither, and Home
 * must then read the full slices exactly as before (`useWired`).
 */
describe('HomeScreen — the projection slices', () => {
  const BASE_AGENTS = useAgents.getState().data;
  const BASE_LIVE = useAgentsLive.getState().data;
  afterEach(() => {
    useAgents.getState().apply(BASE_AGENTS, -1);
    useAgentsLive.getState().apply(BASE_LIVE, -1);
    useStreams.getState().apply({ streams: [] }, -1);
    useProjects.getState().apply({ products: [], projects: [], active: '' } as any, -1);
    useFocused.setState({ slice: '', key: '', record: null });
    useView.setState({ livingMark: 'orbital' } as any);
  });

  const rec = (label: string, status: string, extra: Record<string, unknown> = {}) =>
    ({ label, status, title: `title of ${label}`, task: `task text of ${label}`, ...extra }) as any;
  const stream = (name: string) => ({
    slug: name, name, kind: 'loose', project: '', state: 'owned',
    done: null, remaining: null, unresolved: false, done_when: '', touched_at: 0, done_at: 0,
  });

  const wire = (root: Record<string, number>) => {
    act(() => {
      useSession.getState().apply({ ...BASE_SESSION, landing: false }, 1);
      useConversation.getState().apply(BASE_CONVERSATION, 1);
      useWiredStore.getState().setFromHello({ conversation: 1, session: 1, ...root }, []);
    });
  };

  test('a backend with `agents_live` draws the instrument from it, not from `agents`', () => {
    useView.setState({ livingMark: 'rack' } as any);
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    act(() => {
      useAgentsLive.getState().apply({ agents: { lane: rec('lane', 'running') } }, 1);
      // a record only `agents` holds: if Home still read the full slice,
      // the rack would draw it
      useAgents.getState().apply(
        { agents: { lane: rec('lane', 'running'), stray: rec('stray', 'running') }, scratchpad: {} }, 1);
    });
    wire({ agents_live: 1, agents: 1, streams: 1, projects: 1 });
    expect(screen.getByText('title of lane')).toBeInTheDocument();
    expect(screen.queryByText('title of stray')).not.toBeInTheDocument();
  });

  test('…and draws it before `agents` has arrived at all', () => {
    useView.setState({ livingMark: 'rack' } as any);
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    act(() => {
      useAgentsLive.getState().apply({ agents: { lane: rec('lane', 'blocked') } }, 1);
    });
    wire({ agents_live: 1, agents: 7, streams: 1, projects: 1 });
    expect(screen.getByText('title of lane')).toBeInTheDocument();
  });

  test('an older backend (no `agents_live`) still draws from `agents`', () => {
    useView.setState({ livingMark: 'rack' } as any);
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    act(() => {
      useAgents.getState().apply({ agents: { lane: rec('lane', 'running') }, scratchpad: {} }, 1);
    });
    wire({ agents: 1, projects: 1 });
    expect(screen.getByText('title of lane')).toBeInTheDocument();
  });

  test('a backend with `streams` draws the register from it, not from `projects.streams`', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    act(() => {
      useStreams.getState().apply({ streams: [stream('from the slice')] } as any, 1);
      useProjects.getState().apply(
        { products: [], projects: [], active: '', streams: [stream('from projects')] } as any, 1);
    });
    wire({ agents_live: 1, agents: 1, streams: 1, projects: 1 });
    fireEvent.click(screen.getByRole('button', { name: /streams/ }));
    expect(screen.getByText('from the slice')).toBeInTheDocument();
    expect(screen.queryByText('from projects')).not.toBeInTheDocument();
  });

  test('a tapped live task opens from the projection while `agents` is still on its way', () => {
    render(<MemoryRouter initialEntries={['/?task=lane']}><HomeScreen /></MemoryRouter>);
    act(() => {
      useAgentsLive.getState().apply({ agents: { lane: rec('lane', 'running') } }, 1);
    });
    wire({ agents_live: 1, agents: 7, streams: 1, projects: 1 });
    expect(screen.getByText('task text of lane')).toBeInTheDocument();
  });

  test('a task that is not live opens from the part the Mac led with it', () => {
    render(<MemoryRouter initialEntries={['/?task=old']}><HomeScreen /></MemoryRouter>);
    wire({ agents_live: 1, agents: 7, streams: 1, projects: 1 });
    expect(screen.queryByText('task text of old')).not.toBeInTheDocument();
    act(() => { useFocused.getState().put('agents', 'old', rec('old', 'queued')); });
    expect(screen.getByText('task text of old')).toBeInTheDocument();
  });
});

/**
 * The service-notice banner mounts beside the voice-off banner, on every
 * Home state: outage severity only, and nothing at all without the slice.
 */
describe('HomeScreen — the outage banner', () => {
  const outage = {
    id: 'relay', severity: 'outage', title: 'Phone connections are down', body: 'Desktop is fine.',
    starts: '2020-01-01T00:00:00Z', ends: '2099-01-01T00:00:00Z',
  };
  const wireHome = (landing: boolean) => act(() => {
    useSession.getState().apply({ ...BASE_SESSION, landing }, 1);
    useConversation.getState().apply(BASE_CONVERSATION, 1);
    useWiredStore.getState().setFromHello({ conversation: 1, session: 1 });
  });
  const setNotices = (items: unknown[], dismissed: string[] = []) => act(() => {
    useNotices.getState().apply({ items: items as never, dismissed, checked_at: null }, 2);
  });

  afterEach(() => setNotices([]));

  test('shows on the landing state and on the conversation, for an outage only', () => {
    setNotices([outage]);
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireHome(true);
    expect(document.querySelector('[data-notice-banner]')).toHaveTextContent('Phone connections are down');
    act(() => { useSession.getState().apply({ ...BASE_SESSION, landing: false }, 2); });
    expect(document.querySelectorAll('[data-notice-banner]')).toHaveLength(1);
  });

  test('a warning, a dismissed outage and no slice at all each render nothing', () => {
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireHome(false);
    expect(document.querySelector('[data-notice-banner]')).toBeNull();
    setNotices([{ ...outage, severity: 'warning' }]);
    expect(document.querySelector('[data-notice-banner]')).toBeNull();
    setNotices([outage], ['relay']);
    expect(document.querySelector('[data-notice-banner]')).toBeNull();
  });

  test('close sends notice_dismiss; the ack is the slice coming back with the id closed', () => {
    setNotices([outage]);
    render(<MemoryRouter><HomeScreen /></MemoryRouter>);
    wireHome(false);
    fireEvent.click(screen.getByRole('button', { name: 'close outage notice' }));
    expect(connection.act).toHaveBeenCalledWith('notice_dismiss', { id: 'relay' }, expect.any(Function));
    setNotices([outage], ['relay']);
    expect(document.querySelector('[data-notice-banner]')).toBeNull();
  });
});
