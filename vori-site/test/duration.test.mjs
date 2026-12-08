/**
 * Reading a motion token back out of the stylesheet.
 *
 * The cases that matter are the minified ones: the source of truth is written
 * in `ms` and the built CSS is free to say `s`. Both have to come back as the
 * same number of milliseconds, because the whole defect this replaces was a
 * value that read correctly in development and by a factor of a thousand out
 * in the deployed build.
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import { cssMilliseconds, durationToken } from '../src/lib/duration.mjs'

test('milliseconds and seconds are the same duration', () => {
  assert.equal(cssMilliseconds('2000ms', 0), 2000)
  assert.equal(cssMilliseconds('2s', 0), 2000)
  assert.equal(cssMilliseconds('640ms', 0), 640)
  assert.equal(cssMilliseconds('.64s', 0), 640)
  assert.equal(cssMilliseconds('0.12s', 0), 120)
  assert.equal(cssMilliseconds('2.4s', 0), 2400)
})

test('the value a computed style hands back may be padded', () => {
  assert.equal(cssMilliseconds(' 2s ', 0), 2000)
  assert.equal(cssMilliseconds('2S', 0), 2000)
})

test('a unitless number is milliseconds, as the old reads assumed', () => {
  assert.equal(cssMilliseconds('2000', 0), 2000)
})

test('nothing usable falls back rather than guessing', () => {
  for (const value of ['', '   ', undefined, null, 'inherit', 'calc(2s * 2)', '2sec', '0s', '-2s']) {
    assert.equal(cssMilliseconds(value, 2000), 2000, `${value} should have fallen back`)
  }
})

test('durationToken reads a token off a style object', () => {
  const style = { getPropertyValue: (token) => (token === '--loop-showcase' ? '2s' : '') }
  assert.equal(durationToken(style, '--loop-showcase', 999), 2000)
  assert.equal(durationToken(style, '--loop-missing', 999), 999)
})
