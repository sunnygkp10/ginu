// docs/design/remote-ui-versioning.md A11: a bundle built for /ui/<id>/ must
// not reference the site root anywhere. The unit cases pin the scanner; the
// build case runs the real production build, so a leak in public/ or a
// string literal (which Vite does not rewrite) fails here.
import { mkdtempSync, readdirSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { build } from 'vite';
import { describe, expect, test } from 'vitest';
import { offendingFiles, rootReferences } from './rootRefs';

describe('rootReferences', () => {
  test('finds each leak form', () => {
    expect(rootReferences('<script src="/assets/main-x.js">')).toContain('"/assets/');
    expect(rootReferences("src: url('/fonts/a.woff2')")).toContain("'/fonts/");
    expect(rootReferences("addModule('/audio-capture-worklet.js')")).toContain('/audio-*-worklet.js');
  });
  test('passes prefixed and relative references', () => {
    expect(rootReferences('"/ui/0.4.0/assets/main-x.js"')).toEqual([]);
    expect(rootReferences("url('./a.woff2')")).toEqual([]);
    expect(rootReferences('`${base}audio-capture-worklet.js`')).toEqual([]);
  });
  test('offendingFiles ignores non-text outputs', () => {
    expect(offendingFiles({ 'a.woff2': '"/assets/', 'b.css': "url('/fonts/x')" })).toEqual({
      'b.css': ["'/fonts/"],
    });
  });
});

function readTree(dir: string, into: Record<string, string> = {}) {
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, e.name);
    if (e.isDirectory()) readTree(p, into);
    else if (/\.(html|css|js|mjs|webmanifest)$/.test(e.name)) into[p] = readFileSync(p, 'utf-8');
  }
  return into;
}

describe('a build under a path prefix', () => {
  test('--base=/ui/test/ leaves no root-absolute asset reference', async () => {
    const outDir = mkdtempSync(join(tmpdir(), 'vori-ui-'));
    process.env.VORI_UI_BUNDLE = 'test';
    try {
      await build({
        configFile: join(__dirname, '../../vite.config.ts'),
        mode: 'production',
        base: '/ui/test/',
        logLevel: 'silent',
        build: { outDir, emptyOutDir: true },
      });
    } finally {
      delete process.env.VORI_UI_BUNDLE;
    }
    const files = readTree(outDir);
    expect(Object.keys(files).length).toBeGreaterThan(3);
    expect(offendingFiles(files)).toEqual({});
    const html = Object.entries(files).find(([n]) => n.endsWith('index.html'))![1];
    expect(html).toContain('/ui/test/assets/');
    const js = Object.values(files).join('\n');
    expect(js).toContain('test'); // bundle id baked in
  }, 300_000);
});
