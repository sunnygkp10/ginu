import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type Mod = typeof import('./launchKey');
const PASS = 'vori.enginePass';

/** A fresh copy of the module on a page at `path`, against a fake engine. */
async function page(path: string, engine: Record<string, (body: Record<string, unknown>) => unknown>) {
  vi.resetModules();
  history.replaceState(null, '', path);
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    const verb = String(url).replace('/key/', '');
    calls.push(verb);
    const out = engine[verb]?.(JSON.parse(String(init.body)));
    return { ok: !!out, json: async () => out } as Response;
  }));
  const mod: Mod = await import('./launchKey');
  return { mod, calls };
}

beforeEach(() => localStorage.clear());
afterEach(() => {
  vi.unstubAllGlobals();
  delete (window as unknown as Record<string, unknown>).__TAURI__;
  history.replaceState(null, '', '/');
});

describe('the launch key', () => {
  it('with no key, addresses are left as they were', async () => {
    const { mod } = await page('/', {});
    expect(mod.withKey('/scratch-img/a')).toBe('/scratch-img/a');
  });

  it('comes from the desktop shell, and goes on the engine\'s address only', async () => {
    (window as unknown as Record<string, unknown>).__TAURI__ =
      { core: { invoke: async (cmd: string) => (cmd === 'launch_key' ? 'K1' : null) } };
    const { mod, calls } = await page('/', {});
    expect(await mod.refreshKey()).toBe(true);
    expect(mod.withKey('ws://127.0.0.1:8765/ws')).toBe('ws://127.0.0.1:8765/ws?key=K1');
    expect(mod.withKey('ws://otherbox:8765/ws')).toBe('ws://otherbox:8765/ws');
    expect(await mod.refreshKey()).toBe(false); // unchanged: nothing new to try
    expect(calls).toEqual([]);
  });

  it('comes from the VS Code panel\'s address, which is cleaned at once', async () => {
    const { mod } = await page('/ide/new?host=vscode#key=K2', {
      claim: (b) => (b.key === 'K2' ? { key: 'K2', id: 'i', secret: 's' } : null),
    });
    expect(location.href).not.toContain('K2');
    expect(mod.withKey('/page/a/1')).toBe('/page/a/1?key=K2');
    expect(mod.withKey('/x?y=1')).toBe('/x?y=1&key=K2');
    await vi.waitFor(() => expect(localStorage.getItem(PASS)).toContain('"i"'));
  });

  it('a one-time code is traded for the key and a pass', async () => {
    const { mod } = await page('/agents#code=C1', {
      claim: (b) => (b.code === 'C1' ? { key: 'K3', id: 'i', secret: 's' } : null),
    });
    expect(location.hash).toBe('');
    expect(await mod.refreshKey()).toBe(true);
    expect(mod.withKey('/a')).toBe('/a?key=K3');
    expect(JSON.parse(localStorage.getItem(PASS)!)).toEqual({ id: 'i', secret: 's' });
  });

  it('a pass earns the next launch\'s key without being sent', async () => {
    localStorage.setItem(PASS, JSON.stringify({ id: 'i', secret: 'sec' }));
    let sent: Record<string, unknown> = {};
    const { mod, calls } = await page('/', {
      nonce: () => ({ nonce: 'N' }),
      resume: (b) => { sent = b; return { key: 'K4' }; },
    });
    expect(await mod.refreshKey()).toBe(true);
    // hmac_sha256("sec", "N")
    expect(sent).toEqual({ id: 'i', nonce: 'N', mac: 'ac83ad29c9475a89b9983a73016bde66ce2b88e27081d650c385b97e4bd31cc7' });
    expect(calls).toEqual(['nonce', 'resume']);
  });

  it('a tab with nothing asks the engine once, and hears back through storage', async () => {
    let held = false;
    const { mod, calls } = await page('/agents?a=1', {
      nonce: () => ({ nonce: 'N' }),
      open: (b) => (b.path === '/agents?a=1' ? { ok: true } : null),
      resume: () => (held ? { key: 'K5' } : null),
    });
    expect(await mod.refreshKey()).toBe(false);
    expect(await mod.refreshKey()).toBe(false);
    expect(calls.filter((c) => c === 'open')).toHaveLength(1);
    const heard = vi.fn();
    mod.onKey(heard);
    held = true;
    const value = JSON.stringify({ id: 'i', secret: 's' });
    localStorage.setItem(PASS, value);
    window.dispatchEvent(new StorageEvent('storage', { key: PASS, newValue: value }));
    await vi.waitFor(() => expect(heard).toHaveBeenCalledOnce());
    expect(mod.withKey('/a')).toBe('/a?key=K5');
  });

  it('asks for nothing when there is no engine that wants a key', async () => {
    const { mod, calls } = await page('/', {});
    expect(await mod.refreshKey()).toBe(false);
    expect(calls).toEqual(['nonce']);
  });
});
