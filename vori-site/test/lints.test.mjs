/**
 * Every lint in this package, proved by planting the violation it exists to
 * catch. A lint with no proof that it fires is not a lint, it is a comment.
 */

import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'

import * as hostLiteral from '../scripts/lint-host-literal.mjs'
import * as sourceHygiene from '../scripts/lint-source-hygiene.mjs'
import * as type from '../scripts/lint-type.mjs'
import * as motion from '../scripts/lint-motion.mjs'
import { PACKAGE_ROOT, plantedTree } from './helpers.mjs'

/** Runs one lint over a throwaway tree, then removes it. */
function lint(module, files, { allow } = {}) {
  const tree = plantedTree(files)
  try {
    let allowFile
    if (allow !== undefined) {
      allowFile = path.join(tree.dir, 'allow.txt')
      writeFileSync(allowFile, allow)
    }
    return module.run({ base: tree.dir, roots: ['src'], allowFile })
  } finally {
    tree.cleanup()
  }
}

test('host-literal: a planted host fails, and names the line', () => {
  const result = lint(hostLiteral, {
    'src/pages/planted.astro': '---\n---\n<a href="https://beta.vori.dev/pricing">Pricing</a>\n',
  })
  assert.equal(result.violations.length, 1)
  assert.equal(result.violations[0].rel, 'src/pages/planted.astro')
  assert.equal(result.violations[0].line, 3)
})

test('host-literal: the apex host is caught too, with no scheme in front of it', () => {
  const result = lint(hostLiteral, { 'src/pages/planted.astro': '<p>Find it at vori.dev</p>\n' })
  assert.equal(result.violations.length, 1)
})

test('host-literal: a URL built from {origin} passes', () => {
  const result = lint(hostLiteral, {
    'src/pages/clean.astro': "---\nimport { absoluteUrl } from '../lib/urls.mjs'\n---\n",
  })
  assert.deepEqual(result.violations, [])
})

test('host-literal: the allow file excuses one line, by line', () => {
  const files = {
    'src/legal/privacy/v1.md': 'The site at beta.vori.dev is operated by the provider.\n',
  }
  assert.equal(lint(hostLiteral, files).violations.length, 1)
  assert.deepEqual(
    lint(hostLiteral, files, { allow: 'src/legal/privacy/v1.md:1  # the notice names the site\n' })
      .violations,
    [],
  )
})

test('host-literal: an allow entry that no longer matches is a failure', () => {
  const result = lint(
    hostLiteral,
    { 'src/pages/clean.astro': '<p>Nothing to see.</p>\n' },
    { allow: 'src/pages/clean.astro:1\n' },
  )
  assert.deepEqual(result.violations, [])
  assert.deepEqual(result.stale, ['src/pages/clean.astro:1'])
})

const HYGIENE_CASES = [
  ['version-string', 'src/pages/planted.astro', '<p>Download 0.4.1 for your Mac.</p>\n'],
  ['corporate-suffix', 'src/pages/planted.astro', '<p>Operated by vori Limited.</p>\n'],
  ['postal-address', 'src/pages/planted.astro', '<p>12 Example Street, London</p>\n'],
  ['postal-address', 'src/pages/planted.astro', '<p>London SW1A 2AA</p>\n'],
  ['release-date', 'src/pages/planted.astro', '<p>Released 2026-08-28.</p>\n'],
  ['release-date', 'src/pages/planted.astro', '<p>Released 28 August 2026.</p>\n'],
  ['platform-availability', 'src/pages/planted.astro', '<p>Apple silicon only.</p>\n'],
  ['platform-availability', 'src/pages/planted.astro', '<p>Windows, coming soon.</p>\n'],
  ['platform-availability', 'src/pages/planted.astro', '<p>Needs macOS 14 or later.</p>\n'],
]

for (const [rule, file, contents] of HYGIENE_CASES) {
  test(`source-hygiene: ${rule} — ${contents.trim()}`, () => {
    const result = lint(sourceHygiene, { [file]: contents })
    assert.equal(result.violations.length, 1, `expected one ${rule} violation`)
    assert.equal(result.violations[0].rule, rule)
  })
}

test('source-hygiene: the legal documents keep their own version and effective-date lines', () => {
  const result = lint(sourceHygiene, {
    'src/legal/terms/v1.md': '---\nversion: 1.0.0\neffective: 2026-09-14\n---\n\nClause one.\n',
  })
  assert.deepEqual(result.violations, [])
})

test('source-hygiene: a version elsewhere in a legal document is still refused', () => {
  const result = lint(sourceHygiene, {
    'src/legal/terms/v1.md': '---\nversion: 1.0.0\n---\n\nThis applies to build 0.4.1.\n',
  })
  assert.equal(result.violations.length, 1)
  assert.equal(result.violations[0].line, 5)
})

test('source-hygiene: a clean page passes', () => {
  const result = lint(sourceHygiene, {
    'src/pages/clean.astro': '<p>The size is shown before the download starts.</p>\n',
  })
  assert.deepEqual(result.violations, [])
})

test('font-size: a literal size outside the scale file fails', () => {
  const result = lint(type, {
    'src/pages/planted.astro': '<style>\n  h1 {\n    font-size: 13px;\n  }\n</style>\n',
  })
  assert.equal(result.violations.length, 1)
  assert.equal(result.violations[0].line, 3)
})

test('font-size: naming a role passes, and naming one that does not exist fails', () => {
  assert.deepEqual(
    lint(type, { 'src/pages/ok.astro': '<style>h1 { font-size: var(--text-lede); }</style>\n' })
      .violations,
    [],
  )
  assert.equal(
    lint(type, { 'src/pages/bad.astro': '<style>h1 { font-size: var(--text-nope); }</style>\n' })
      .violations.length,
    1,
  )
})

test('font-size: a role defined outside the scale file fails', () => {
  const result = lint(type, { 'src/styles/extra.css': ':root { --text-huge: 4rem; }\n' })
  assert.equal(result.violations.length, 1)
})

test('font-size: fontSize in a style object, and an arbitrary utility, both fail', () => {
  assert.equal(
    lint(type, { 'src/pages/a.astro': 'const style = { fontSize: 13 }\n' }).violations.length,
    1,
  )
  assert.equal(
    lint(type, { 'src/pages/b.astro': '<h1 class="text-[13px]">Hello</h1>\n' }).violations.length,
    1,
  )
})

test('font-size: the scale file itself may carry literal sizes', () => {
  assert.deepEqual(lint(type, {}).violations, [])
})

test('font-size: the scale file must obey its own base and ratio', () => {
  const scale = ':root {\n --type-base: 1rem;\n --type-ratio: 1.125;\n --step-0: 1rem;\n --step-1: 1.2rem;\n --text-prose: var(--step-0);\n}\n'
  const result = type.checkScale(scale, 'src/styles/type.css')
  assert.equal(result.length, 1)
  assert.match(result[0].message, /--step-1 is 1.2rem but base × ratio\^1 is 1.125rem/)
})

test('font-size: a role that is not built from steps fails, and a fluid role between two steps passes', () => {
  const head = ':root {\n --type-base: 1rem;\n --type-ratio: 1.125;\n --step-1: 1.125rem;\n --step-3: 1.424rem;\n'
  const good = head + ' --text-lede: clamp(var(--step-1), 1.5vw, var(--step-3));\n}\n'
  assert.deepEqual(type.checkScale(good), [])
  const oneOff = head + ' --text-lede: 1.375rem;\n}\n'
  assert.equal(type.checkScale(oneOff).length, 1)
  const backwards = head + ' --text-lede: clamp(var(--step-3), 1.5vw, var(--step-1));\n}\n'
  assert.match(type.checkScale(backwards)[0].message, /higher step to a lower one/)
  const sized = head + ' --text-lede: clamp(var(--step-1), 1.25rem, var(--step-3));\n}\n'
  assert.match(type.checkScale(sized)[0].message, /viewport term/)
})

test('font-size: a raw step used outside the scale file fails', () => {
  const result = lint(type, { 'src/pages/planted.astro': '<style>h1 { font-size: var(--step-4); }</style>\n' })
  assert.ok(result.violations.some((v) => /raw scale step/.test(v.message)))
})

test('font-size: the real scale file passes its own check', () => {
  assert.deepEqual(type.checkScale(readFileSync(path.join(PACKAGE_ROOT, 'src/styles/type.css'), 'utf8')), [])
})

test('motion: a literal duration in a transition or animation outside the motion file fails', () => {
  const result = lint(motion, {
    'src/pages/planted.astro': '<style>\n.a { transition: color 220ms ease; }\n.b { animation: spin 3s linear infinite; }\n.c { animation-duration: .4s; }\n</style>\n',
  })
  assert.deepEqual(result.violations.map((v) => v.line), [2, 3, 4])
})

test('motion: a token passes, a delay may be literal, and an unknown token fails', () => {
  assert.deepEqual(
    lint(motion, { 'src/pages/ok.css': '.a { transition: color var(--dur-control) var(--ease-out); animation: spin var(--loop-turn) linear infinite; animation-delay: -.7s; }\n' }).violations,
    [],
  )
  assert.equal(lint(motion, { 'src/pages/bad.css': '.a { transition: color var(--dur-nope); }\n' }).violations.length, 1)
})

test('motion: a token defined outside the motion file fails', () => {
  assert.equal(lint(motion, { 'src/styles/extra.css': ':root { --dur-mine: 500ms; }\n' }).violations.length, 1)
})

test('motion: the motion file itself may carry literal durations', () => {
  assert.deepEqual(lint(motion, {}).violations, [])
})

test('motion: reading a duration token as a bare number fails, however it is spelled', () => {
  // The line that strobed the homepage showcase, and its two near relatives.
  const planted = {
    'src/scripts/planted.ts': "const delay = parseFloat(getComputedStyle(root).getPropertyValue('--loop-showcase')) || 2000\n",
    'src/scripts/planted-int.ts': "const wait = parseInt(style.getPropertyValue('--dur-arrival'))\n",
    'src/scripts/planted-number.ts': "const beat = Number(style.getPropertyValue('--loop-breath'))\n",
  }
  const result = lint(motion, planted)
  assert.equal(result.violations.length, 3)
  assert.deepEqual(result.violations.map((violation) => violation.rel).sort(), Object.keys(planted).sort())
})

test('motion: the same read through the duration helper passes', () => {
  const result = lint(motion, {
    'src/scripts/clean.ts': "import { durationToken } from '../lib/duration.mjs'\nconst delay = durationToken(getComputedStyle(root), '--loop-showcase', 2000)\n",
  })
  assert.deepEqual(result.violations, [])
})
