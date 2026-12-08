/**
 * The five tokens and their omission rules (§9.3, task 1.4). Never a blank,
 * never a dash, never "TBC".
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import {
  TokenError,
  providerFrom,
  providerLinesFrom,
  requireOriginIn,
  resolveIn,
} from '../src/lib/entity.mjs'

const BETA = { origin: 'https://beta.vori.dev', apex_origin: 'https://vori.dev' }

test('an unresolved {entity_name} fails, rather than rendering nothing', () => {
  assert.throws(() => providerFrom({ ...BETA }), TokenError)
  assert.throws(() => providerFrom({ ...BETA, entity_name: '   ' }), TokenError)
})

test('an unresolved {origin} fails, and so does one with a path on it', () => {
  assert.throws(() => requireOriginIn({}, 'origin'), TokenError)
  assert.throws(() => requireOriginIn({ origin: 'beta.example' }, 'origin'), TokenError)
  assert.throws(() => requireOriginIn({ origin: 'https://example.test/site' }, 'origin'), TokenError)
  assert.equal(requireOriginIn({ origin: 'https://example.test' }, 'origin'), 'https://example.test')
})

test('whitespace is not a value', () => {
  assert.equal(resolveIn({ a: '  ' }, 'a'), null)
  assert.equal(resolveIn({ a: ' x ' }, 'a'), 'x')
  assert.equal(resolveIn({}, 'a'), null)
})

test('the beta form: name, status in brackets, and no address line', () => {
  const lines = providerLinesFrom(
    providerFrom({
      ...BETA,
      entity_name: 'vori',
      entity_status: 'registration in progress',
      support_email: 'hello@example.test',
    }),
  )
  assert.deepEqual(lines, ['vori (registration in progress) · hello@example.test'])
})

test('an empty {entity_status} drops its brackets with it', () => {
  const lines = providerLinesFrom(
    providerFrom({ ...BETA, entity_name: 'Example', support_email: 'hello@example.test' }),
  )
  assert.deepEqual(lines, ['Example · hello@example.test'])
})

test('an unresolved {support_email} drops its segment, not the line', () => {
  const lines = providerLinesFrom(providerFrom({ ...BETA, entity_name: 'Example' }))
  assert.deepEqual(lines, ['Example'])
})

test('resolving the address adds its line, and nothing else changes', () => {
  const before = providerLinesFrom(
    providerFrom({ ...BETA, entity_name: 'Example', support_email: 'hello@example.test' }),
  )
  const after = providerLinesFrom(
    providerFrom({
      ...BETA,
      entity_name: 'Example',
      support_email: 'hello@example.test',
      registered_address: '1 Example Way, London',
    }),
  )
  assert.deepEqual(after, [...before, '1 Example Way, London'])
})

test('the company-number line renders only when it has something to say', () => {
  const base = { ...BETA, entity_name: 'Example' }
  assert.equal(providerLinesFrom(providerFrom(base)).length, 1)
  assert.deepEqual(providerLinesFrom(providerFrom({ ...base, vat_number: 'GB123' })), [
    'Example',
    'VAT number GB123',
  ])
  assert.deepEqual(
    providerLinesFrom(
      providerFrom({
        ...base,
        company_number: '12345678',
        registered_in: 'England and Wales',
        vat_number: 'GB123',
      }),
    ),
    ['Example', 'Company number 12345678, registered in England and Wales · VAT number GB123'],
  )
})

test('no line is ever a blank, a dash or a placeholder', () => {
  const lines = providerLinesFrom(
    providerFrom({ ...BETA, entity_name: 'Example', entity_status: '', registered_address: '' }),
  )
  for (const line of lines) {
    assert.notEqual(line.trim(), '')
    assert.doesNotMatch(line, /—|--|TBC|TBD|N\/A/i)
  }
})
