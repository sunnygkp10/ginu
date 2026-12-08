/**
 * The theme is one setting on the install. Each "client" here is its own
 * module graph (its own view store, slice store and localStorage-backed
 * state) talking to one fake backend that stores the value and pushes the
 * settings slice to everyone — the same shape as the real act + slice push.
 */
import { afterEach, describe, expect, test, vi } from 'vitest';

const nativeMatchMedia = window.matchMedia;

interface Backend {
  theme: string | null;
  supported: boolean;
  clients: Client[];
  acts: string[];
}
interface Client {
  view: typeof import('./view').useView;
  settings: typeof import('./slices').useSettings;
  stop: () => void;
  dark: boolean;
}

function stubMatchMedia(prefersDark: boolean) {
  window.matchMedia = ((query: string) => ({
    matches: prefersDark, media: query, onchange: null,
    addListener: () => {}, removeListener: () => {},
    addEventListener: () => {}, removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

function push(backend: Backend) {
  for (const c of backend.clients) {
    stubMatchMedia(c.dark); // each device resolves against its own OS
    const data = backend.supported ? { appearance: { theme: backend.theme } } : {};
    c.settings.getState().apply(data as never, (c.settings.getState().version ?? 0) + 1);
  }
}

async function connect(backend: Backend, opts: { dark: boolean; local?: string; remote?: boolean }): Promise<Client> {
  vi.resetModules();
  localStorage.clear();
  if (opts.local) localStorage.setItem('vori.view.v1', JSON.stringify({ theme: opts.local }));
  stubMatchMedia(opts.dark);
  vi.doMock('../remote/connect', () => ({ isRemoteClient: () => opts.remote === true }));
  vi.doMock('../connection/connection', () => ({
    connection: {
      act: (name: string, params: { theme: string }, cb?: (ok: boolean, why: string) => void) => {
        backend.acts.push(name);
        backend.theme = params.theme;
        push(backend);
        cb?.(true, '');
      },
    },
  }));
  const { useView } = await import('./view');
  const { useSettings } = await import('./slices');
  const { startThemeSync } = await import('./themeSync');
  const client = { view: useView, settings: useSettings, stop: () => {}, dark: opts.dark } as Client;
  backend.clients.push(client);
  client.stop = startThemeSync();
  // first state push on connect
  useSettings.getState().apply((backend.supported ? { appearance: { theme: backend.theme } } : {}) as never, 1);
  return client;
}

function newBackend(over: Partial<Backend> = {}): Backend {
  return { theme: null, supported: true, clients: [], acts: [], ...over };
}

afterEach(() => {
  vi.doUnmock('../connection/connection');
  vi.doUnmock('../remote/connect');
  window.matchMedia = nativeMatchMedia;
  localStorage.clear();
});

describe('one theme for the install', () => {
  test('a change on one client reaches the other live', async () => {
    const backend = newBackend();
    const desktop = await connect(backend, { dark: true });
    const phone = await connect(backend, { dark: true, remote: true });
    expect(phone.view.getState().theme).toBe('system:iris');

    desktop.view.getState().set({ theme: 'dark-rose' });

    expect(backend.theme).toBe('dark-rose');
    expect(phone.view.getState().theme).toBe('dark-rose');
    expect(phone.view.getState().resolvedTheme).toBe('dark-rose');
    expect(document.documentElement.dataset.theme).toBe('dark-rose');
  });

  test('a client connecting later adopts what is stored, and does not send it back', async () => {
    const backend = newBackend({ theme: 'dark-teal' });
    const phone = await connect(backend, { dark: true, remote: true });
    expect(phone.view.getState().theme).toBe('dark-teal');
    expect(backend.acts).toEqual([]);
  });

  test('a restart keeps it: a fresh client on the same stored value shows it', async () => {
    const backend = newBackend();
    const first = await connect(backend, { dark: true });
    first.view.getState().set({ theme: 'light-teal' });
    first.stop();
    backend.clients = [];
    const second = await connect(backend, { dark: true });
    expect(second.view.getState().theme).toBe('light-teal');
  });

  test('follow-system shares the family; each device resolves light/dark from its own OS', async () => {
    const backend = newBackend();
    const mac = await connect(backend, { dark: false });
    const phone = await connect(backend, { dark: true, remote: true });

    stubMatchMedia(false);
    mac.view.getState().set({ theme: 'system:rose' });

    expect(backend.theme).toBe('system:rose');
    expect(phone.view.getState().theme).toBe('system:rose');
    expect(mac.view.getState().resolvedTheme).toBe('light-rose');
    expect(phone.view.getState().resolvedTheme).toBe('dark-rose');
  });

  test('the desktop seeds an empty install with its existing local choice; a phone does not', async () => {
    const backend = newBackend();
    await connect(backend, { dark: true, local: 'dark-iris', remote: false });
    expect(backend.theme).toBe('dark-iris');

    const empty = newBackend();
    const phone = await connect(empty, { dark: true, local: 'dark-teal', remote: true });
    expect(empty.theme).toBeNull();
    expect(phone.view.getState().theme).toBe('dark-teal');
  });

  test('an older backend with no setting leaves the frontend local, without errors', async () => {
    const backend = newBackend({ supported: false });
    const client = await connect(backend, { dark: true, local: 'cobalt' });
    expect(client.view.getState().theme).toBe('dark-sky');
    client.view.getState().set({ theme: 'light-ember' });
    expect(client.view.getState().theme).toBe('light-ember');
    expect(JSON.parse(localStorage.getItem('vori.view.v1') ?? '{}').theme).toBe('light-ember');
    expect(backend.acts).toEqual([]);
  });

  test('a new client against a backend that still stores "cherry" shows dark-rose and writes it back once', async () => {
    const backend = newBackend({ theme: 'cherry' });
    const phone = await connect(backend, { dark: true, remote: true });
    expect(phone.view.getState().theme).toBe('dark-rose');
    expect(phone.view.getState().resolvedTheme).toBe('dark-rose');
    expect(backend.theme).toBe('dark-rose');
    expect(backend.acts).toEqual(['appearance_set_theme']);
    // later settings frames do not send it again
    push(backend);
    push(backend);
    expect(backend.acts).toEqual(['appearance_set_theme']);
  });

  test('a backend that keeps echoing the retired id is answered once, not on every frame', async () => {
    const backend = newBackend({ theme: 'follow:tide' });
    const sent: string[] = [];
    const client = await connect(backend, { dark: true, remote: true });
    // an old backend ignores the write: the stored value stays retired
    backend.theme = 'follow:tide';
    sent.push(...backend.acts);
    push(backend);
    push(backend);
    expect(backend.acts).toEqual(sent);
    expect(client.view.getState().theme).toBe('system:teal');
  });
});
