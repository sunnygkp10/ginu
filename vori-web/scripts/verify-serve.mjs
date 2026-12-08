#!/usr/bin/env node
/**
 * Shared UI-verify helper: serve THIS worktree's vori-web on a spare port
 * with NO backend, and drive the real screens by injecting state through
 * vite's module graph.
 *
 * Why it exists. http://localhost:5173 serves whichever checkout started it
 * (not your branch), and the backend's Origin allowlist
 * (vori/config.py STATE_ALLOW_DEV_ORIGIN) admits only that origin, so a
 * verify step cannot see its own branch against the live app. This helper
 * never touches 5173 and never talks to a backend: every socket and API
 * call is blocked, the app boots disconnected, and the screens are fed
 * fixture data exactly as the connection layer would feed them.
 *
 *   import { withVerifyApp, injectState } from './verify-serve.mjs';
 *   await withVerifyApp({ worktree: '/path/to/worktree', route: '/work' }, async ({ page, origin }) => {
 *     await injectState(page, {
 *       acts: ['stream_done'],
 *       slices: { streams: { /* the slice's data *\/ } },
 *     });
 *     await page.screenshot({ path: 'work.png' });
 *   });
 *
 * `withVerifyApp` owns the dev server and ONE headless browser and closes
 * both in a `finally`, even when your callback throws.
 *
 * node_modules: a fresh worktree has none. The helper links one from an
 * existing install (VORI_WEB_NODE_MODULES, else the first install it finds
 * under ~/code/ginu or ~/.vori/worktrees) and removes the link when
 * it is done. It never runs pnpm.
 */
import { existsSync, lstatSync, readdirSync, symlinkSync, unlinkSync } from 'node:fs';
import { createRequire } from 'node:module';
import { createServer as createNetServer } from 'node:net';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

/** The one port this helper must never use or disturb. */
export const LIVE_DEV_PORT = 5173;

const hasVite = (nm) => existsSync(join(nm, 'vite', 'package.json'));

/** Where an existing install lives, or null. Pure lookup, no side effects. */
export function findNodeModules(env = process.env, home = homedir()) {
  const candidates = [];
  if (env.VORI_WEB_NODE_MODULES) candidates.push(env.VORI_WEB_NODE_MODULES);
  candidates.push(join(home, 'code', 'ginu', 'vori-web', 'node_modules'));
  const wt = join(home, '.vori', 'worktrees');
  if (existsSync(wt)) {
    for (const d of readdirSync(wt)) candidates.push(join(wt, d, 'vori-web', 'node_modules'));
  }
  return candidates.find(hasVite) ?? null;
}

/** A free TCP port that is not the live dev server's. */
export function freePort() {
  return new Promise((ok, fail) => {
    const s = createNetServer();
    s.once('error', fail);
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => (port === LIVE_DEV_PORT ? freePort().then(ok, fail) : ok(port)));
    });
  });
}

/**
 * Start vite for `<worktree>/vori-web` on a spare port. Returns
 * `{ origin, port, close }`. Refuses port 5173 outright.
 */
export async function serveWorktree({ worktree, port } = {}) {
  if (!worktree) throw new Error('serveWorktree: worktree is required');
  const webDir = resolve(worktree, 'vori-web');
  if (!existsSync(join(webDir, 'package.json'))) throw new Error(`no vori-web in ${worktree}`);
  if (port === LIVE_DEV_PORT) throw new Error('refusing port 5173: that is the live dev server');

  let linked = null;
  const nm = join(webDir, 'node_modules');
  const present = (() => { try { lstatSync(nm); return existsSync(nm); } catch { return false; } })();
  if (!present) {
    const from = findNodeModules();
    if (!from) throw new Error('no node_modules to link: set VORI_WEB_NODE_MODULES to an existing vori-web install');
    try { unlinkSync(nm); } catch { /* a dangling link from an earlier run */ }
    symlinkSync(from, nm, 'dir');
    linked = nm;
  }

  const chosen = port ?? await freePort();
  const req = createRequire(join(webDir, 'package.json'));
  const vite = await import(pathToFileURL(req.resolve('vite')).href);
  const server = await vite.createServer({
    root: webDir,
    configFile: join(webDir, 'vite.config.ts'),
    logLevel: 'error',
    server: { host: '127.0.0.1', port: chosen, strictPort: true, proxy: {} },
  });
  await server.listen();
  return {
    origin: `http://127.0.0.1:${chosen}`,
    port: chosen,
    close: async () => {
      try { await server.close(); } finally {
        if (linked) { try { unlinkSync(linked); } catch { /* already gone */ } }
      }
    },
  };
}

/**
 * Feed the running page the way the connection layer would: a `hello`
 * (every slice at version 0, so the screens treat them as present), then
 * `apply(data, 1)` on each slice you pass. `acts`/`queries` open the
 * controls that depend on the server advertising them.
 */
export async function injectState(page, { slices = {}, acts, queries, streams, features, server } = {}) {
  await page.evaluate(async (arg) => {
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { sliceStores } = await import('/src/store/slices.ts');
    const root = Object.fromEntries(Object.keys(sliceStores).map((k) => [k, 0]));
    useWiredStore.getState().setFromHello(root, arg.acts, arg.streams, arg.server, arg.queries, arg.features);
    for (const [name, data] of Object.entries(arg.slices)) {
      if (!sliceStores[name]) throw new Error(`no slice called ${name}`);
      sliceStores[name].getState().apply(data, 1);
    }
  }, { slices, acts, queries, streams, features, server });
}

/**
 * Open the app at `route` in a headless browser whose sockets and API
 * calls are all blocked. `fixture` (optional) is passed as `?fixture=` for
 * a registered fixture. Returns `{ browser, page, origin, close }`.
 */
export async function openVerifyApp({ worktree, route = '/', port, viewport = { width: 1440, height: 900 }, fixture } = {}) {
  const served = await serveWorktree({ worktree, port });
  let browser;
  try {
    const req = createRequire(join(resolve(worktree, 'vori-web'), 'package.json'));
    const pw = await import(pathToFileURL(req.resolve('playwright')).href);
    const chromium = pw.chromium ?? pw.default.chromium;
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport });
    await page.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
    await page.route(/\/(api\/|lease-check|attach|scratch-img|page\/)/, (r) => r.abort());
    const sep = route.includes('?') ? '&' : '?';
    await page.goto(`${served.origin}${route}${fixture ? `${sep}fixture=${encodeURIComponent(fixture)}` : ''}`);
    return {
      browser, page, origin: served.origin,
      close: async () => {
        try { await browser.close(); } finally { await served.close(); }
      },
    };
  } catch (e) {
    try { await browser?.close(); } finally { await served.close(); }
    throw e;
  }
}

/** The usual entry: open, run your callback, close everything in a finally. */
export async function withVerifyApp(opts, fn) {
  const app = await openVerifyApp(opts);
  try {
    return await fn(app);
  } finally {
    await app.close();
  }
}

// CLI: node vori-web/scripts/verify-serve.mjs --worktree <path> [--route /work] [--shot out.png]
// Boots, loads the route with no backend, optionally screenshots, closes.
if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  const arg = (n, d) => { const i = process.argv.indexOf(`--${n}`); return i > 0 ? process.argv[i + 1] : d; };
  const worktree = resolve(arg('worktree', process.cwd()));
  await withVerifyApp({ worktree, route: arg('route', '/') }, async ({ page, origin }) => {
    await page.waitForLoadState('domcontentloaded');
    console.log(`served ${worktree} at ${origin} (no backend); title: ${await page.title()}`);
    if (arg('shot')) await page.screenshot({ path: resolve(arg('shot')) });
  });
}
