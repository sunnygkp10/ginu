import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { LIVE_DEV_PORT, findNodeModules, freePort, serveWorktree } from './verify-serve.mjs';

test('never serves on the live dev port, however it is asked', async () => {
  await assert.rejects(() => serveWorktree({ worktree: join(import.meta.dirname, '..', '..'), port: LIVE_DEV_PORT }), /5173/);
  for (let i = 0; i < 5; i++) assert.notEqual(await freePort(), LIVE_DEV_PORT);
});

test('refuses a directory that is not a worktree with vori-web', async () => {
  await assert.rejects(() => serveWorktree({ worktree: mkdtempSync(join(tmpdir(), 'vs-')) }), /no vori-web/);
});

test('finds an install from VORI_WEB_NODE_MODULES, and none when there is none', () => {
  const nm = mkdtempSync(join(tmpdir(), 'vs-nm-'));
  mkdirSync(join(nm, 'vite'));
  writeFileSync(join(nm, 'vite', 'package.json'), '{}');
  assert.equal(findNodeModules({ VORI_WEB_NODE_MODULES: nm }, mkdtempSync(join(tmpdir(), 'vs-home-'))), nm);
  assert.equal(findNodeModules({}, mkdtempSync(join(tmpdir(), 'vs-home-'))), null);
});
