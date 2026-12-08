// Red-proofs for the help sync and its lint (in-app help design, T3–T5).
// Each test plants one failure in a copy of the real inputs and asserts the
// check names it; the last asserts the real, checked-in files pass.
// Run: node --test scripts/help.test.mjs (wired into pnpm lint).
import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { applyName, buildHelp, loadSource, OUTPUTS, rewriteLinks, serialise } from './sync-help-source.mjs';
import { declaredSurfaces, lintHelp } from './lint-help.mjs';

const source = await loadSource();
const fresh = () => ({ ...source, guideSource: structuredClone(source.guideSource) });
const surfaceKeys = declaredSurfaces();
const okPanels = () => {};
const copiesOf = (help) => [{ name: 'web', text: serialise(help) }, { name: 'seed', text: serialise(help) }];
const lint = (help, overrides = {}) =>
  lintHelp({ copies: copiesOf(help), guideSource: source.guideSource, validatePanelSources: okPanels, surfaceKeys, ...overrides });
const resign = (help) => {
  const { _generated, sha256, ...content } = help;
  return { _generated, sha256: buildShaOf(content), ...content };
};
const buildShaOf = (content) => createHash('sha256').update(JSON.stringify(content)).digest('hex');

test('the sync filter drops every app:omit item and keeps the rest', () => {
  const input = fresh();
  const quickstart = input.guideSource.find((a) => a.slug === 'quickstart');
  const kept = 'A plain step that must survive.';
  quickstart.steps = [{ md: 'SECRET planned step', app: 'omit', why: 'planned' }, kept];
  quickstart.notes = [{ md: 'SECRET site note', app: 'omit', why: 'site-only' }];
  quickstart.sections = [{ id: 'gone', title: 'Gone', body: ['SECRET section'], app: 'omit', why: 'planned' }, ...quickstart.sections];
  const help = buildHelp(input);
  const text = JSON.stringify(help);
  assert.ok(!text.includes('SECRET'), 'an omitted item reached the output');
  const article = help.articles.find((a) => a.slug === 'quickstart');
  assert.equal(article.blocks.find((b) => b.id === 'steps').md, `1. ${kept}`);
  assert.ok(!article.blocks.some((b) => b.id === 'notes'), 'an emptied block should vanish');
  assert.ok(!article.blocks.some((b) => b.id === 'gone'));
  assert.ok(help.omitted.planned >= 2 && help.omitted['site-only'] >= 1);
});

test('a planned or omitted article is dropped whole, and a surface pointing at it refuses', () => {
  const input = fresh();
  input.guideSource.find((a) => a.slug === 'shell').status = 'planned';
  assert.throws(() => buildHelp(input), /points at guide article 'shell'|'shell' has no guide article|info-panel surface 'shell'/);
  const input2 = fresh();
  input2.guideSource.find((a) => a.slug === 'reference').app = 'omit';
  input2.guideSource.find((a) => a.slug === 'reference').why = 'planned';
  assert.throws(() => buildHelp(input2), /points at guide article 'reference'/);
});

test('an info-panel surface no article explains fails the sync', () => {
  const input = fresh();
  for (const article of input.guideSource) article.panels = article.panels.filter((p) => p !== 'Scratchpad');
  assert.throws(() => buildHelp(input), /info-panel surface 'scratchpad' has no guide article/);
});

test('guide links become help links, or plain text when the target is gone', () => {
  const kept = new Map([['memory', new Set(['dreamer'])]]);
  const origin = 'https://example.test';
  assert.equal(rewriteLinks('[d](/guide/memory#dreamer)', { kept, origin }), '[d](/help/memory#dreamer)');
  assert.equal(rewriteLinks('[d](/guide/memory#nope)', { kept, origin }), 'd');
  assert.equal(rewriteLinks('[s](/guide/shell)', { kept, origin }), 's');
  assert.equal(rewriteLinks('[c](/contact)', { kept, origin }), '[c](https://example.test/contact)');
});

test('the product name follows entity.json in prose, and nowhere it is typed', () => {
  const cases = [
    ['vori talks through Claude Code.', 'Nova talks through Claude Code.'],
    ['Open vori like any other app; vori’s memory, and quit vori.', 'Open Nova like any other app; Nova’s memory, and quit Nova.'],
    ['**vori** checks, (vori) too', '**Nova** checks, (Nova) too'],
    ['Type `vori --help` or `/remote off` in vori.', 'Type `vori --help` or `/remote off` in Nova.'],
    ['Data under ~/.vori and /usr/vori/x, at vori.dev, in vori-web.', 'Data under ~/.vori and /usr/vori/x, at vori.dev, in vori-web.'],
    ['[site](https://beta.vori.dev/guide) by vori', '[site](https://beta.vori.dev/guide) by Nova'],
    ['Survivor, voring, avori: none of these.', 'Survivor, voring, avori: none of these.'],
  ];
  for (const [input, expected] of cases) assert.equal(applyName(input, 'Nova'), expected, input);
  const input = fresh();
  // the checked-in guide already says Ginu in prose; plant the old name so the rename has something to follow
  input.guideSource = JSON.parse(JSON.stringify(input.guideSource).replace(/\bGinu\b/g, 'vori'));
  input.entity = { ...input.entity, entity_name: 'Nova' };
  const help = buildHelp(input);
  const quickstart = help.articles.find((a) => a.slug === 'quickstart');
  assert.match(quickstart.blocks.find((b) => b.id === 'steps').md, /Nova checks what it needs/);
  assert.equal(help.meta.name, 'Nova');
  assert.ok(!/(^|[\s(*])vori(?![\w/@-]|\.\w)/m.test(JSON.stringify(help.articles).replace(/`[^`]*`/g, '')), 'a prose vori survived the rename');
});

test('lint: the real build is clean', () => {
  assert.deepEqual(lint(buildHelp(fresh())), []);
});

test('lint: two copies that differ fail (drift)', () => {
  const help = buildHelp(fresh());
  const failures = lintHelp({ copies: [{ name: 'web', text: serialise(help) }, { name: 'seed', text: serialise(help).replace('Scratchpad', 'Scratchpaf') }], guideSource: source.guideSource, validatePanelSources: okPanels, surfaceKeys });
  assert.ok(failures.some((f) => /seed differs from web/.test(f)), failures.join('\n'));
  assert.ok(failures.some((f) => /seed: sha256 does not match/.test(f)), failures.join('\n'));
});

test('lint: a leaked marker fails', () => {
  const help = buildHelp(fresh());
  const leaked = source.guideSource.find((a) => a.slug === 'quickstart').steps.find((s) => typeof s === 'object');
  help.articles[0].blocks[1].md += `\n9. ${applyName(leaked.md, help.meta.name)}`;
  assert.ok(lint(resign(help)).some((f) => /app:'omit' item leaked/.test(f)));
});

test('lint: a dangling help link fails', () => {
  const help = buildHelp(fresh());
  help.articles[0].blocks[0].md += ' [x](/help/nowhere) [y](/help/memory#nope) [z](/guide/memory)';
  const failures = lint(resign(help));
  assert.ok(failures.some((f) => /\/help\/nowhere, which is not/.test(f)));
  assert.ok(failures.some((f) => /\/help\/memory#nope, which has no such block/.test(f)));
  assert.ok(failures.some((f) => /a \/guide link survived/.test(f)));
});

test('lint: an unmapped InfoSurface fails, and so does a stray one', () => {
  const help = buildHelp(fresh());
  delete help.surfaces.scratchpad;
  help.surfaces['not-a-surface'] = { title: 'x', panel: 'x', articles: [] };
  const failures = lint(resign(help));
  assert.ok(failures.some((f) => /InfoSurface 'scratchpad' has no help surfaces entry/.test(f)));
  assert.ok(failures.some((f) => /names 'not-a-surface', which is not an InfoSurface/.test(f)));
});

test('lint: site furniture, an unmarked partial and an oversize article fail', () => {
  const help = buildHelp(fresh());
  help.articles[1].diagram = ['a', 'b'];
  help.articles[2].blocks[0].md += 'x'.repeat(20000);
  const guideSource = structuredClone(source.guideSource);
  guideSource.find((a) => a.slug === 'shell').status = 'partial';
  const failures = lint(resign(help), { guideSource });
  assert.ok(failures.some((f) => /\.diagram survived the sync/.test(f)));
  assert.ok(failures.some((f) => /over the \d+-byte article budget/.test(f)));
  assert.ok(failures.some((f) => /shell: status 'partial' but nothing in it is marked/.test(f)));
});

test('lint: a guide panel missing from the copy file fails', () => {
  const failures = lint(buildHelp(fresh()), { validatePanelSources: () => { throw new Error('Guide source missing info panel: Nope'); } });
  assert.deepEqual(failures, ['Guide source missing info panel: Nope']);
});

test('the generated copies are what the sync produces now', () => {
  const expected = serialise(buildHelp(fresh()));
  for (const file of OUTPUTS) assert.equal(readFileSync(file, 'utf8'), expected, file);
});
