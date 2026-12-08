/**
 * The no-JavaScript default is a property of the built output, so it is proved
 * against a built output: a planted <script> on a page that is not one of the
 * two allowed one fails the check that the build runs (task 1.3).
 */

import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import * as unexpectedScript from '../scripts/check-unexpected-script.mjs'

function output(pages) {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'vori-site-dist-'))
  for (const [rel, html] of Object.entries(pages)) {
    const file = path.join(dir, rel)
    mkdirSync(path.dirname(file), { recursive: true })
    writeFileSync(file, html)
  }
  return dir
}

function check(pages, target = 'site') {
  const dir = output(pages)
  try {
    return unexpectedScript.run({ outDir: dir, target })
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

const PLAIN = '<!doctype html><html><body><p>A page.</p></body></html>'
const SCRIPTED = '<!doctype html><html><body><script type="module" src="/_assets/x.js"></script></body></html>'

test('every site page may load one self-hosted module for its shared menu', () => {
  assert.deepEqual(check({ 'pricing/index.html': SCRIPTED, 'index.html': SCRIPTED, 'guide/index.html': SCRIPTED }).violations, [])
})

test('a site page may carry its menu entry and Astro\'s own prefetch runtime', () => {
  assert.deepEqual(check({ 'index.html': SCRIPTED + SCRIPTED }).violations, [])
})

test('a page may not carry three entries', () => {
  assert.equal(check({ 'index.html': SCRIPTED + SCRIPTED + SCRIPTED }).violations.length, 1)
})

test('inline code and third-party modules are refused on every site route', () => {
  for (const script of ['<script>go()</script>', '<script type="module" src="https://elsewhere.test/x.js"></script>', '<script src="/_assets/x.js"></script>']) {
    assert.ok(check({ 'contact/index.html': script }).violations.length > 0)
  }
})

test('JSON-LD is data, not code, and passes anywhere', () => {
  const ld =
    '<!doctype html><html><head><script type="application/ld+json">{"@type":"WebSite"}</script></head></html>'
  assert.deepEqual(check({ 'privacy/index.html': ld }).violations, [])
})

test('an inline event handler is JavaScript by another name', () => {
  const inline = '<!doctype html><html><body><button onclick="go()">Go</button></body></html>'
  assert.equal(check({ 'privacy/index.html': inline }).violations.length, 1)
})

test('a javascript: URL fails', () => {
  const href = '<!doctype html><html><body><a href="javascript:void(0)">x</a></body></html>'
  assert.equal(check({ 'privacy/index.html': href }).violations.length, 1)
})

test('the holding page is allowed no script at all', () => {
  assert.equal(check({ 'index.html': SCRIPTED }, 'apex').violations.length, 1)
  assert.deepEqual(check({ 'index.html': PLAIN }, 'apex').violations, [])
})
