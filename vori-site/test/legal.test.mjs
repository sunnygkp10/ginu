/**
 * The privacy notice's two refusal rules.
 *
 *   1. A token that cannot be filled is OMITTED, never blank and never guessed.
 *   2. No two rows of the activity table share one purpose-and-basis statement,
 *      and every row carries the items the design requires (§5.2 item 5).
 *
 * Both are asserted against the real sources, so a new row cannot quietly copy
 * the row above it and a mistyped token cannot silently delete a sentence.
 */
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { legalTokenNames, legalTokenValues, resolveBody, unpublishable } from '../src/lib/legal-tokens.mjs'

const legalRoot = path.join(path.dirname(new URL(import.meta.url).pathname), '..', 'src', 'legal')
const read = file => readFileSync(new URL(`../src/legal/${file}`, import.meta.url), 'utf8')
const sources = readdirSync(legalRoot).flatMap(kind => readdirSync(path.join(legalRoot, kind)).map(file => ({ kind, file: `${kind}/${file}`, source: read(`${kind}/${file}`) })))

test('every token in a legal source is a token that exists', () => {
  for (const { file, source } of sources) {
    for (const [, name] of source.matchAll(/\{(\w+)\}/g)) {
      assert.ok(legalTokenNames.includes(name), `${file} uses {${name}}, which resolves from nowhere and would silently delete its line`)
    }
  }
})

test('every token that exists is used by a legal source', () => {
  const used = new Set(sources.flatMap(({ source }) => [...source.matchAll(/\{(\w+)\}/g)].map(([, name]) => name)))
  for (const name of legalTokenNames) {
    assert.ok(used.has(name), `{${name}} is defined and never used — a fact nobody reads is a fact nobody keeps current`)
  }
})

test('an unresolved token deletes its line, not its neighbours and not the row', () => {
  const values = { known: 'a value', unknown: '' }
  const source = '## Heading\n\n- **Data:** {known}\n- **Transfers:** {unknown}\n- **Retention:** kept for a while\n\nA paragraph with {unknown} in it loses the whole paragraph because a paragraph cannot survive losing a line.'
  const out = resolveBody(source, values)
  assert.match(out, /## Heading/)
  assert.match(out, /\*\*Data:\*\* a value/)
  assert.match(out, /\*\*Retention:\*\* kept for a while/)
  assert.ok(!out.includes('Transfers'), 'the bullet whose token cannot be filled is gone')
  assert.ok(!out.includes('loses the whole paragraph'), 'a non-list block still drops whole, so a half sentence cannot ship')
  assert.ok(!/\{/.test(out), 'no token survives as a literal')
})

test('a value of null, undefined or whitespace is as unresolved as an empty string', () => {
  for (const value of [null, undefined, '', '   ']) {
    assert.ok(!resolveBody('- **A:** {x}', { x: value }).includes('**A:**'))
  }
  assert.match(resolveBody('- **A:** {x}', { x: 'set' }), /\*\*A:\*\* set/)
})

test('the activity table gives every row its own basis and its own items', () => {
  const privacyVersions = sources.filter(({ file }) => file.startsWith('privacy/'))
  assert.ok(privacyVersions.length, 'no privacy source found')
  for (const { file, source } of privacyVersions) checkActivityTable(file, source)
})

function checkActivityTable(file, privacy) {
  const rows = privacy.split(/^### /m).slice(1)
  assert.ok(rows.length >= 4, `${file}: the table has the activities that actually run`)

  const bases = rows.map(row => {
    const [, basis] = row.match(/^- \*\*Purpose and basis:\*\* (.+)$/m) || []
    assert.ok(basis, `a row has no purpose-and-basis line: ${row.split('\n')[0]}`)
    return basis
  })
  assert.equal(new Set(bases).size, bases.length, 'two rows share one basis statement')

  for (const row of rows) {
    for (const label of ['Data:', 'Recipients and processors:', 'Transfers:', 'Retention:', 'Required:']) {
      assert.ok(row.includes(`- **${label}**`), `${file}: ${row.split('\n')[0]} has no ${label} item`)
    }
  }
}

test('the rendered notice carries no placeholder and no label with nothing after it', () => {
  for (const { file, source } of sources) {
    const metadata = source.match(/^---\n([\s\S]*?)\n---\n([\s\S]*)$/)
    const body = resolveBody(metadata[2]).replace(/ \{#[^}]+\}/g, '')
    assert.ok(!/\{\w+\}/.test(body), `${file} renders a brace`)
    assert.ok(!/:\*\*\s*$/m.test(body), `${file} renders a label with nothing after it`)
    assert.ok(!/^- .*:\s*$/m.test(body), `${file} renders a bullet that trails off`)
  }
})

test('the facts file never invents a value for something unestablished', () => {
  const facts = JSON.parse(readFileSync(new URL('../legal-facts.json', import.meta.url), 'utf8'))
  for (const [name, value] of Object.entries(facts)) {
    if (name.startsWith('_')) continue
    assert.equal(typeof value, 'string', `${name} must be a string`)
    assert.ok(!/\bTBC\b|TODO|\bunknown number\b|\bnot yet\b|\d+ days? placeholders?/i.test(value), `${name} reads like a placeholder rather than a fact or an empty string`)
  }
  assert.ok(Object.values(legalTokenValues).some(value => value), 'the table resolved no facts at all')
})

const statusOf = source => source.match(/^status:\s*(\w+)/m)?.[1]

test('a source in force carries no placeholder, no drafting note and no personal name', () => {
  const effective = sources.filter(({ source }) => statusOf(source) === 'effective')
  assert.ok(effective.length, 'nothing is in force, so nothing was checked')
  for (const { file, source } of effective) {
    assert.deepEqual(unpublishable(source), [], `${file} is in force and not publishable`)
  }
})

test('the publishable check goes red on each thing it guards against', () => {
  assert.deepEqual(unpublishable('Fine, with [a link](/terms) in it.'), [])
  assert.equal(unpublishable('Representative: [EU REPRESENTATIVE: name]').length, 1)
  assert.equal(unpublishable('> **DRAFT NOTE.** remove me').length, 1)
  assert.equal(unpublishable('Run by the user Example.').length, 1)
})
