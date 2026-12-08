#!/usr/bin/env node
/**
 * The launch film's screen captures:
 * open each `film-*` fixture state at the right size and save a PNG to the
 * output folder.
 *
 *   desktop  1440 x 900 window, 2x  (2880 x 1800 file)
 *   phone     390 x 844 window, 3x  (1170 x 2532 file)
 *
 * Usage: node scripts/film-captures.mjs [--base http://localhost:5173] [id ...]
 *
 * Needs a dev server (fixtures are compiled out of production builds — the
 * server on :8765 serves a prebuilt bundle and would show none of this).
 * Start one on a spare port: `vite --port 5199`, then `--base http://localhost:5199`.
 *
 * It REFUSES to save a frame whose app header lacks the Ginu logo, or whose
 * theme is not Light Iris: a capture of the wrong brand or the wrong theme is
 * worse than none, and the film is built from these as real UI.
 */

import { chromium } from 'playwright';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import QRCode from 'qrcode';

const OUT = new URL('../out/film-captures/', import.meta.url).pathname;

const args = process.argv.slice(2);
const baseAt = args.indexOf('--base');
const BASE = baseAt >= 0 ? args[baseAt + 1] : 'http://localhost:5173';
const wanted = args.filter((a, i) => !a.startsWith('--') && i !== baseAt + 1);

const DESKTOP = { width: 1440, height: 900, scale: 2 };
const PHONE = { width: 390, height: 844, scale: 3 };

/**
 * `steps` run after the page settles and before the shot. `wait` is for a
 * state that animates (the lit words follow a real clock from page load).
 * `shots` lets one state yield more than one frame.
 */
const CAPTURES = [
  { id: 'c3-tasks-running', fixture: 'film-tasks-running', route: '/tasks', size: DESKTOP },
  { id: 'c4-tasks-done', fixture: 'film-tasks-done', route: '/tasks', size: DESKTOP },
  { id: 'c5-attention-bell', fixture: 'film-attention', route: '/tasks', size: DESKTOP, wait: 600 },
  { id: 'c6-home-thinking', fixture: 'film-home-thinking', route: '/', size: DESKTOP },
  { id: 'c7-home-speaking', fixture: 'film-home-speaking', route: '/', size: DESKTOP, wait: 1700 },
  { id: 'c8-home-listening', fixture: 'film-home-listening', route: '/', size: DESKTOP },
  { id: 'c9-home-speaking-again', fixture: 'film-home-speaking-again', route: '/', size: DESKTOP, wait: 900 },
  { id: 'c9-tasks-new-card', fixture: 'film-tasks-new-card', route: '/tasks', size: DESKTOP },
  {
    id: 'c10-memory-tree', fixture: 'film-memory', route: '/memory', size: DESKTOP,
    shots: [
      { name: 'c10-memory-tree' },
      {
        name: 'c10-memory-note',
        // the decisions topic, then the refund-threshold note read in full
        steps: async (page) => {
          await page.getByRole('button', { name: /^Decisions/ }).click();
          await page.getByRole('heading', { name: /Refund scorer threshold stays at 0.8/ }).waitFor();
          await page.locator('article', { hasText: 'Refund scorer threshold stays at 0.8' })
            .getByRole('button', { name: /Read note/ }).click();
          await page.getByText('Reason: raising it sooner').waitFor();
        },
      },
    ],
  },
  {
    id: 'c11-settings-engine', fixture: 'film-settings-engine', route: '/settings/engine', size: DESKTOP,
    shots: [
      { name: 'c11-settings-engine' },
      // the cropped frame the shot list asks for: the engine rows only
      { name: 'c11-settings-engine-rows', clip: 'section[aria-label="CLI access"]' },
    ],
  },
  {
    id: 'c12-phone-remote', fixture: 'film-phone-remote', route: '/', size: PHONE, wait: 900,
    shots: [
      // Home on the phone. The app's phone header carries NO connected badge
      // (removed, see TopBar.tsx PhoneHeader) — nothing is invented.
      { name: 'c12-phone-remote' },
      // The one real connected indicator on a phone: the "Remote session ·
      // time left · Disconnect" row on the More tab (RemoteSessionControls,
      // variant row). The More page's header is its title, not the lockup, so
      // the logo check is waived for this one frame — theme and crash checks
      // still run, and the frame is shown with the bottom tab bar.
      {
        name: 'c12-phone-remote-connected-row', brandExempt: true,
        steps: async (page) => {
          await page.getByRole('link', { name: /^More$/ }).or(page.getByRole('button', { name: /^More$/ })).first().click();
          await page.getByText('Remote session', { exact: true }).first().waitFor();
        },
      },
    ],
  },
  // the same remote-connected session at desktop size: here the header DOES carry
  // the app's connected indicator (pulsing dot on the disconnect control + time left)
  { id: 'c12-phone-remote-desktop', fixture: 'film-phone-remote', route: '/', size: DESKTOP, wait: 900 },
  // Film B shot 2 — the Mac after "open remote": Home's scratchpad "pair a
  // phone" card, the app's own qr renderer plus the passcode. Invented relay
  // host (.example), token and passcode (fixtures/film.ts FILM_REMOTE).
  { id: 'c13-mac-remote-pairing', fixture: 'film-remote-open', route: '/', size: DESKTOP, wait: 900 },
  // Film B shot 4 — the phone before pairing, the REAL PairGate. Opened at
  // /r/<invented token>, it asks for the passcode; one frame empty, one typed.
  // The gate is its own page (face + wordmark, not the app header's lockup),
  // so the lockup check is waived for these frames; theme and crash checks run.
  {
    id: 'c15-phone-passcode', fixture: 'film-remote-passcode', route: '/', size: PHONE, wait: 900,
    ready: 'input[aria-label="passcode"]',
    shots: [
      { name: 'c15-phone-passcode', brandExempt: true },
      {
        name: 'c15-phone-passcode-typed', brandExempt: true,
        steps: async (page) => {
          await page.getByLabel('passcode').pressSequentially('528146', { delay: 40 });
        },
      },
    ],
  },
  // Film B shot 4 — the phone's QR scanner. A capture cannot have a real
  // camera, so this is STAGED: the real PairGate -> LandingScreen -> QrScanner
  // runs against Chromium's fake camera, fed one invented frame (a dark desk,
  // a bright screen, the invented pairing QR sliding in from the right edge,
  // still cut off so jsQR cannot lock and the page stays on the scanner).
  // Say "staged" wherever this frame is credited.
  {
    id: 'c14-phone-scanner', fixture: 'film-remote-scanner', route: '/', size: PHONE, wait: 900,
    camera: true, ready: 'button',
    shots: [
      {
        name: 'c14-phone-scanner', brandExempt: true,
        steps: async (page) => {
          await page.getByRole('button', { name: 'Connect' }).click();
          await page.waitForFunction(() => {
            const v = document.querySelector('video');
            return !!v && v.videoWidth > 0 && getComputedStyle(v).opacity === '1';
          }, null, { timeout: 15000 });
          await page.waitForTimeout(800);
          if (new URL(page.url()).pathname !== '/') throw new Error('scanner decoded the staged frame and navigated away');
        },
      },
    ],
  },
];

/** The one invented camera frame, as a y4m for Chromium's fake capture device. */
async function stagedCameraFrame() {
  const dir = mkdtempSync(`${tmpdir()}/film-camera-`);
  const url = 'https://relay.example/r/fT3k9XpLq2WvRm8NdYb4HsJc7ZaE1uGo';
  await QRCode.toFile(`${dir}/qr.png`, url, { width: 260, margin: 3 });
  const y4m = `${dir}/frame.y4m`;
  execFileSync('ffmpeg', [
    '-v', 'error', '-y',
    '-f', 'lavfi', '-i', 'color=c=0x25232b:s=720x720:r=15:d=1',
    '-loop', '1', '-framerate', '15', '-t', '1', '-i', `${dir}/qr.png`,
    '-filter_complex',
    '[0]drawbox=x=250:y=120:w=600:h=480:color=0xf1eff6:t=fill[bg];[bg][1]overlay=x=540:y=230',
    '-pix_fmt', 'yuv420p', y4m,
  ]);
  return y4m;
}

mkdirSync(OUT, { recursive: true });

/** Refuse a frame that is not the product: logo in the header, Light Iris on the page. */
async function assertBrand(page, id, brandExempt = false) {
  const state = await page.evaluate(() => {
    const face = document.querySelector('[data-ginu-face]');
    const name = document.querySelector('[data-ginu-name]');
    const bar = face?.closest('header, [data-top-bar], nav, div');
    const rect = face?.getBoundingClientRect();
    const shown = (el) => {
      if (!el) return false;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
    };
    return {
      crashed: !!document.querySelector('[role="alert"]') && /could not render|hit an error/i.test(document.body.innerText),
      face: shown(face), name: shown(name), inBar: !!bar && !!rect && rect.top < 80,
      theme: document.documentElement.dataset.theme,
      bg: getComputedStyle(document.body).backgroundColor,
    };
  });
  const problems = [];
  if (state.crashed) problems.push('a screen crashed (error boundary is showing)');
  if (brandExempt) { /* logo check waived for this frame, see CAPTURES */ }
  else if (!state.face || !state.name) problems.push('the app header has no Ginu logo (face and name)');
  else if (!state.inBar) problems.push('the Ginu logo is not in the header');
  if (state.theme !== 'light-iris') problems.push(`theme is "${state.theme}", not light-iris`);
  if (problems.length) {
    throw new Error(`${id}: refusing to save — ${problems.join('; ')}`);
  }
}

const browser = await chromium.launch();
let cameraBrowser = null;
async function cameraChromium() {
  cameraBrowser ??= await chromium.launch({
    args: [
      '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream',
      `--use-file-for-fake-video-capture=${await stagedCameraFrame()}`,
    ],
  });
  return cameraBrowser;
}
let failed = false;
for (const cap of CAPTURES) {
  if (wanted.length && !wanted.some((w) => cap.id.startsWith(w))) continue;
  const { width, height, scale } = cap.size;
  const context = await (cap.camera ? await cameraChromium() : browser).newContext({
    viewport: { width, height }, deviceScaleFactor: scale, colorScheme: 'light',
  });
  // Light Iris, set before first paint exactly as the Appearance page stores it
  await context.addInitScript(() => {
    localStorage.setItem('vori.view.v1', JSON.stringify({ theme: 'light-iris' }));
    sessionStorage.setItem('vori.memory.tab', 'notes');
  });
  const page = await context.newPage();
  try {
    await page.goto(`${BASE}${cap.route}?fixture=${cap.fixture}`, { waitUntil: 'networkidle' });
    await page.waitForSelector(cap.ready ?? '[data-ginu-face]', { timeout: 15000 });
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(cap.wait ?? 700);
    for (const shot of cap.shots ?? [{ name: cap.id }]) {
      if (shot.steps) {
        await shot.steps(page);
        await page.waitForTimeout(500);
      }
      await assertBrand(page, shot.name, shot.brandExempt);
      const file = `${OUT}${shot.name}-${width}x${height}@${scale}x.png`;
      if (shot.clip) await page.locator(shot.clip).screenshot({ path: file });
      else await page.screenshot({ path: file });
      console.log(`saved ${file.replace(OUT, '')}`);
    }
  } catch (err) {
    failed = true;
    console.error(String(err.message ?? err).split('\n')[0]);
  } finally {
    await context.close();
  }
}
await browser.close();
await cameraBrowser?.close();
process.exit(failed ? 1 : 0);
