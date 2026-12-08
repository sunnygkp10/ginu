#!/usr/bin/env node
/** Isolated Appearance review. Run with Vite on a separate strict port:
 * pnpm --filter vori-web dev --host 127.0.0.1 --port 5174 --strictPort
 * node vori-web/scripts/verify-appearance.mjs
 * Fresh Chromium contexts, built-in dev fixture, blocked backend traffic.
 * Nothing reads or writes the owner's browser, theme, session or scratchpad.
 */
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { chromium } from 'playwright';

const origin = process.env.APPEARANCE_PREVIEW_URL || 'http://127.0.0.1:5174';
assert.equal(new URL(origin).hostname, '127.0.0.1');
assert.notEqual(new URL(origin).port, '5173', 'The Engine preview is reserved');
const out = process.env.APPEARANCE_OUT || new URL('../../docs/screens/appearance-astra/', import.meta.url).pathname;
mkdirSync(out, { recursive: true });
const themes = ['light-iris', 'dark-teal', 'light-rose', 'dark-graphite'];
// the picker is a base (System, Light, Dark) plus an accent (src/themes/catalog.ts)
const titled = word => word[0].toUpperCase() + word.slice(1);
const parts = id => { const [mode, accent] = id.split('-'); return { base: titled(mode), accent: titled(accent) }; };
const choose = async (page, id) => {
  const { base, accent } = parts(id);
  await page.getByRole('radiogroup', { name: 'Base' }).getByRole('radio', { name: base, exact: true }).locator('..').click();
  await page.getByRole('radiogroup', { name: 'Accent' }).getByRole('radio', { name: accent, exact: true }).locator('..').click();
};
const isChosen = async (page, id) => {
  const { base, accent } = parts(id);
  return (await page.getByRole('radiogroup', { name: 'Base' }).getByRole('radio', { name: base, exact: true }).isChecked())
    && (await page.getByRole('radiogroup', { name: 'Accent' }).getByRole('radio', { name: accent, exact: true }).isChecked());
};
const results = [];
const errors = [];
const browser = await chromium.launch();

async function seed(page) {
  await page.evaluate(async () => {
    const { useAgents, useProjects, usePermissions, useAttention } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { fixtureState } = await import('/src/fixtures/states.ts');
    const base = fixtureState('agent_crashed').slices.agents.agents['auth-refactor'];
    const agents = {};
    const now = Date.now() / 1000;
    for (const [label, status, task] of [
      ['reading-list', 'queued', 'Organise the reading list'],
      ['search-index', 'running', 'Build the local search index'],
      ['export-format', 'blocked', 'Choose an export format'],
      ['keyboard-help', 'finished', 'Document the keyboard shortcuts'],
      ['link-check', 'failed', 'Check saved links'],
    ]) agents[label] = { ...base, label, status, task, summary: task, harvest_note: '',
      dirty_files: 0, commits: status === 'finished' ? 2 : 0, branch: `task/${label}`,
      spawned_at: now - 600, updated_at: now - 60, queued_at: now - 1000,
      seen_at: 0, question: status === 'blocked' ? 'Markdown or plain text?' : '' };
    useAgents.getState().apply({ agents, scratchpad: {} }, 2);
    useProjects.getState().apply({ projects: [], products: [], active: '' }, 2);
    usePermissions.getState().apply({ pending: [], standing_grants: [], server_grants: [], tool_grants: [], mode: 'ask' }, 2);
    useAttention.getState().apply({ queue: [], awaiting_answer: false, pending_consent: {}, pacing: {} }, 2);
    useWiredStore.getState().setFromHello(
      { session: 1, conversation: 1, agents: 1, projects: 1, permissions: 1, attention: 1 },
      ['say', 'mic_mute', 'speaker_mute', 'navigate_report'], ['level'],
    );
  });
}

async function shot(page, file) {
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: `${out}/${file}.png`, animations: 'disabled' });
}

async function noOverflow(page) {
  const overflow = await page.evaluate(() => {
    const root = document.documentElement;
    const bad = [...document.querySelectorAll('fieldset, section, label')].filter(el => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && (r.right > innerWidth + 1 || r.left < -1 || el.scrollWidth > el.clientWidth + 2);
    });
    return { document: root.scrollWidth > innerWidth, elements: bad.map(el => el.textContent.trim().slice(0, 60)) };
  });
  assert.deepEqual(overflow, { document: false, elements: [] }, JSON.stringify(overflow));
}

async function contrast(page) {
  return page.evaluate(() => {
    const css = getComputedStyle(document.documentElement);
    const value = name => css.getPropertyValue(`--${name}`).trim();
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 1;
    const ctx = canvas.getContext('2d');
    const rgb = (color, base) => {
      ctx.clearRect(0, 0, 1, 1);
      if (base) { ctx.fillStyle = base; ctx.fillRect(0, 0, 1, 1); }
      ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1);
      return Array.from(ctx.getImageData(0, 0, 1, 1).data).slice(0, 3);
    };
    const luminance = color => color.map(c => c / 255).map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4)
      .reduce((sum, c, i) => sum + c * [.2126, .7152, .0722][i], 0);
    const ratio = (a, b) => { const x = luminance(a), y = luminance(b); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05); };
    const surfaces = ['bg', 'bg-raised', 'bg-sunken', 'bg-hover', 'bg-hover-raised'].map(name => [name, rgb(value(name))]);
    surfaces.push(['accent-bg', rgb(value('accent-bg'), value('bg'))]);
    let minText = Infinity, minPair = '';
    for (const token of ['fg', 'fg-muted', 'fg-faint', 'accent', 'listening', 'thinking', 'speaking', 'muted', 'ok', 'error']) {
      for (const [surface, color] of surfaces) {
        const score = ratio(rgb(value(token)), color);
        if (score < minText) { minText = score; minPair = `${token} / ${surface}`; }
      }
    }
    const minFocus = Math.min(...surfaces.map(([, bg]) => ratio(rgb(value('border-focus')), bg)));
    return { minText: +minText.toFixed(2), minPair, minFocus: +minFocus.toFixed(2) };
  });
}

try {
  for (const theme of themes) {
    for (const [device, width, height] of [['desktop', 1500, 1080], ['phone', 390, 844]]) {
      const context = await browser.newContext({ viewport: { width, height }, isMobile: device === 'phone', hasTouch: device === 'phone' });
      await context.routeWebSocket('**/*', () => {});
      await context.route('**/*', route => {
        const url = new URL(route.request().url());
        if (url.origin !== origin || /^\/(api|ws|audio|attach|lease-check)(\/|$)/.test(url.pathname)) return route.abort();
        return route.continue();
      });
      await context.addInitScript(({ theme }) => {
        if (!localStorage.getItem('vori.view.v1')) localStorage.setItem('vori.view.v1', JSON.stringify({ theme, zoom: 1, livingMark: 'orbital' }));
      }, { theme });
      const page = await context.newPage();
      page.on('pageerror', error => errors.push(error.message));
      page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
      await page.goto(`${origin}/settings/appearance?fixture=voice-idle`);
      await page.getByRole('heading', { name: 'Make yourself at home.' }).waitFor();
      await seed(page);
      await page.getByRole('radiogroup', { name: 'Base' }).waitFor();
      assert.equal(await isChosen(page, theme), true);
      await noOverflow(page);
      const ratios = await contrast(page);
      assert.ok(ratios.minText >= 4.5, `${theme}: ${JSON.stringify(ratios)}`);
      assert.ok(ratios.minFocus >= 3, `${theme}: focus contrast`);
      await shot(page, `${theme}-${device}-appearance`);
      await page.getByRole('heading', { name: 'Text size', exact: true }).evaluate(el => el.scrollIntoView({ block: 'start' }));
      await shot(page, `${theme}-${device}-controls`);
      await page.getByRole('heading', { name: 'Motion', exact: true }).evaluate(el => el.scrollIntoView({ block: 'start' }));
      await shot(page, `${theme}-${device}-reference`);

      // Every base and accent combination selects and persists.
      for (const id of ['dark-iris', 'light-iris', 'dark-ember', 'light-sky', 'dark-rose', 'light-graphite']) {
        await choose(page, id);
        assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), id);
        assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem('vori.view.v1')).theme), id);
      }
      await choose(page, theme);
      await page.getByRole('radio', { name: 'Rack', exact: true }).locator('..').click();
      for (const percent of [85, 100, 115, 130, 150]) {
        await page.getByRole('radio', { name: `${percent}%`, exact: true }).locator('..').click();
        await noOverflow(page);
        assert.equal(await page.evaluate(() => document.documentElement.style.getPropertyValue('--type-scale')), String(percent / 100));
      }
      await shot(page, `${theme}-${device}-large-text`);
      await page.setViewportSize({ width: device === 'phone' ? 320 : 1024, height });
      await noOverflow(page);
      await page.setViewportSize({ width, height });
      await page.reload();
      await page.getByRole('radio', { name: '150%', exact: true }).waitFor();
      assert.ok(await page.getByRole('radio', { name: '150%', exact: true }).isChecked());
      assert.ok(await page.getByRole('radio', { name: 'Rack', exact: true }).isChecked());
      assert.ok(await isChosen(page, theme));
      await page.getByRole('radio', { name: '100%', exact: true }).locator('..').click();
      await page.getByRole('radio', { name: 'Orbital', exact: true }).locator('..').click();
      await choose(page, 'dark-iris');
      await page.getByRole('radiogroup', { name: 'Accent' }).getByRole('radio', { name: 'Iris', exact: true }).focus();
      await page.keyboard.press('ArrowRight');
      assert.ok(await page.getByRole('radiogroup', { name: 'Accent' }).getByRole('radio', { name: 'Sky', exact: true }).isChecked());
      await choose(page, theme);
      await page.emulateMedia({ reducedMotion: 'reduce' });
      await page.getByText('Reduced motion on', { exact: true }).waitFor();
      assert.ok(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches));
      const moving = await page.getByRole('radio', { name: 'Sky', exact: true }).locator('..').evaluate(el => getComputedStyle(el).transitionProperty);
      assert.ok(!moving.includes('transform'), 'Reduced motion must remove movement');
      const slider = page.getByRole('slider', { name: 'Text size' });
      assert.equal(await slider.getAttribute('step'), '0.01');
      await slider.focus();
      await page.keyboard.press('ArrowRight');
      assert.equal(await slider.inputValue(), '1.01');
      assert.equal(await page.evaluate(() => document.documentElement.style.getPropertyValue('--type-scale')), '1.01');
      await page.keyboard.press('Home');
      assert.equal(await slider.inputValue(), '0.85');
      await page.keyboard.press('End');
      assert.equal(await slider.inputValue(), '1.3');
      await page.keyboard.press('Home');
      for (let i = 0; i < 15; i++) await page.keyboard.press('ArrowRight');
      assert.equal(await slider.inputValue(), '1');
      assert.equal(await page.getByText('Frosted overlays').count(), 0);
      await page.getByRole('radio', { name: 'Orbital', exact: true }).focus();
      await page.keyboard.press('ArrowRight');
      assert.ok(await page.getByRole('radio', { name: 'Rack', exact: true }).isChecked());
      await page.getByRole('radio', { name: 'Orbital', exact: true }).locator('..').click();
      await page.getByRole('button', { name: 'about Appearance', exact: true }).click();
      await page.getByRole('dialog').waitFor();
      await shot(page, `${theme}-${device}-help`);
      await page.keyboard.press('Escape');
      await page.emulateMedia({ reducedMotion: 'no-preference' });
      await page.getByText('Reduced motion off', { exact: true }).waitFor();

      for (const [surface, path] of [['home', '/'], ['tasks', '/tasks']]) {
        await page.goto(`${origin}${path}?fixture=voice-idle`);
        await page.locator('main').waitFor();
        await seed(page);
        if (surface === 'tasks') await page.getByText('search-index', { exact: true }).first().waitFor();
        else await page.getByText('how far along is the auth refactor?', { exact: true }).waitFor();
        await shot(page, `${theme}-${device}-${surface}`);
      }
      results.push({ theme, device, ...ratios, checks: 'selection, persistence, text size slider, both marks, keyboard, system motion, help, Home, Tasks' });
      await context.close();
      console.log(`${theme} ${device}: passed`);
    }
  }
  assert.deepEqual(errors, [], 'Browser errors');
  writeFileSync(`${out}/verification.json`, JSON.stringify({ results, errors }, null, 2) + '\n');
} finally {
  await browser.close();
}
