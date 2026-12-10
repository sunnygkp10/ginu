/**
 * The engine's per-launch key, as a page holds it (vori/state/launch_key.py).
 *
 * The engine on this machine answers its socket and its private routes only
 * for a caller that has the key. The desktop shell reads it for the page; the
 * VS Code panel is handed it in its address (`#key=`). A browser tab asks the
 * engine for a visit: the engine opens the person's own browser on a link with
 * a one-time code (`#code=`), and the tab that asked hears about it through
 * localStorage. After a restart, the pass kept there earns the next key.
 *
 * A leaf module: no imports, because the capture page uses it too.
 */

const PASS = 'vori.enginePass';
const DESKTOP_HOST = '127.0.0.1:8765';

interface Pass { id: string; secret: string }
type Claim = { code: string } | { key: string };

let key = '';
let claim: Claim | null = null;
let asked = false;
let inFlight: Promise<boolean> | null = null;
const listeners = new Set<() => void>();

const tauri = () => (window as unknown as { __TAURI__?: {
  core?: { invoke: (cmd: string) => Promise<unknown> };
} }).__TAURI__?.core;

const onThisMachine = () =>
  location.hostname === '127.0.0.1' || location.hostname === 'localhost';

function readFragment(): void {
  const m = /^#(key|code)=([\w-]+)$/.exec(location.hash);
  if (!m) return;
  history.replaceState(history.state, '', location.pathname + location.search);
  if (m[1] === 'code') { claim = { code: m[2] }; return; }
  key = m[2];
  claim = { key };
  void refreshKey(); // for a pass: this key ends with the engine
}

/** `url` with the key on it, when it is this page's own engine. */
export function withKey(url: string): string {
  if (!key) return url;
  const { host } = new URL(url, location.href);
  if (host !== location.host && !(tauri() && host === DESKTOP_HOST)) return url;
  return `${url}${url.includes('?') ? '&' : '?'}key=${key}`;
}

/** Ask for a key again. True when there is a new one worth trying. */
export function refreshKey(): Promise<boolean> {
  inFlight ??= refresh().catch(() => false).finally(() => { inFlight = null; });
  return inFlight;
}

/** Called when another tab's visit to the engine got this one its key. */
export function onKey(cb: () => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

async function refresh(): Promise<boolean> {
  const core = tauri();
  if (core) return take(await core.invoke('launch_key'));
  if (!onThisMachine()) return false;
  if (claim) {
    const body = claim;
    claim = null;
    const got = await post('claim', { ...body });
    if (got) {
      localStorage.setItem(PASS, JSON.stringify({ id: got.id, secret: got.secret }));
      return take(got.key);
    }
  }
  const challenge = await post('nonce', {});
  if (!challenge) return false; // not running, or not an engine that wants a key
  const pass = readPass();
  if (pass) {
    const nonce = String(challenge.nonce);
    const got = await post('resume', { id: pass.id, nonce, mac: await hmac(pass.secret, nonce) });
    if (got) return take(got.key);
  }
  if (!asked && window.top === window && document.visibilityState === 'visible') {
    asked = true;
    await post('open', { path: location.pathname + location.search });
  }
  return false;
}

function take(next: unknown): boolean {
  if (typeof next !== 'string' || !next || next === key) return false;
  key = next;
  return true;
}

async function post(verb: string, body: object): Promise<Record<string, unknown> | null> {
  const r = await fetch(`/key/${verb}`, { method: 'POST', body: JSON.stringify(body) });
  return r.ok ? await r.json() as Record<string, unknown> : null;
}

function readPass(): Pass | null {
  try {
    const p = JSON.parse(localStorage.getItem(PASS) ?? 'null') as Partial<Pass> | null;
    return p && typeof p.id === 'string' && typeof p.secret === 'string' ? p as Pass : null;
  } catch {
    return null;
  }
}

async function hmac(secret: string, text: string): Promise<string> {
  const enc = new TextEncoder();
  const k = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = new Uint8Array(await crypto.subtle.sign('HMAC', k, enc.encode(text)));
  return Array.from(sig, (b) => b.toString(16).padStart(2, '0')).join('');
}

window.addEventListener('storage', ({ key: item, newValue }) => {
  if (item !== PASS || !newValue) return;
  void refreshKey().then((ok) => { if (ok) listeners.forEach((cb) => cb()); });
});
readFragment();
