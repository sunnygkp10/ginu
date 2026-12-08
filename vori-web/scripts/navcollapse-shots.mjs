// Prototype screenshots of the NavSplit collapse control. usage: node scripts/navcollapse-shots.mjs <tag> <outdir>
import { withVerifyApp, injectState } from './verify-serve.mjs';
import { resolve } from 'node:path';
const [tag, out] = process.argv.slice(2);
const worktree = resolve(import.meta.dirname, '..', '..');
const pages = [['settings', '/settings/appearance'], ['extensions', '/extensions/agents']];
for (const [name, route] of pages) {
  for (const w of [1440, 820]) {
    for (const [tn, theme] of [['light', 'light-iris'], ['dark', 'dark-iris']]) {
      for (const state of ['expanded', 'collapsed']) {
        await withVerifyApp({ worktree, route, viewport: { width: w, height: 900 } }, async ({ page }) => {
          await page.evaluate(([n, s]) => localStorage.setItem(`vori.navsplit.${n}`, JSON.stringify({ w: 220, collapsed: s === 'collapsed' })), [name, state]);
          await page.reload();
          await injectState(page, { slices: { session: { models_ready: true }, extensions: { agents: [], skills: [], triggers: [], integrations: [], surfaces: [], vocabulary: {}, packs: [], counts: {}, policy: {}, workflows: [] } } });
          await page.evaluate(async (theme) => {
            const { useLive } = await import('/src/store/live.ts');
            const { useWiredStore } = await import('/src/store/wired.ts');
            const { useView } = await import('/src/store/view.ts');
            const force = () => { useLive.getState().setConn('live'); useWiredStore.setState({ ready: true }); }; force(); setInterval(force, 100);
            useWiredStore.setState({ ready: true });
            useView.getState().set({ theme, zoom: 1 });
          }, theme);
          await page.waitForFunction(() => !/starting Ginu|warming up/.test(document.body.innerText), null, { timeout: 15000 });
          await page.waitForTimeout(900);
          await page.screenshot({ path: `${out}/${tag}-${name}-${w}-${tn}-${state}.png` });
        });
      }
    }
  }
}
