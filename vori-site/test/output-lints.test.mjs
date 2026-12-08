import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import * as layout from '../scripts/check-output-layout.mjs'
import * as outputs from '../scripts/check-two-outputs.mjs'

test('output-layout refuses a planted non-clean URL and an unhashed asset', () => {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'vori-output-'))
  try {
    mkdirSync(path.join(dir, '_assets'))
    for (const file of ['index.html', '404.html', 'pricing.html', '_assets/style.css']) writeFileSync(path.join(dir, file), '')
    const result = layout.run({outDir: dir})
    assert.ok(result.violations.some(v => v.rel === 'pricing.html'))
    assert.ok(result.violations.some(v => v.rel === '_assets/style.css'))
  } finally { rmSync(dir, {recursive: true, force: true}) }
})

test('two-outputs refuses a planted beta page on the apex and duplicated root content', () => {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'vori-outputs-'))
  const siteDir = path.join(dir, 'site')
  const apexDir = path.join(dir, 'apex')
  try {
    for (const root of [siteDir, apexDir]) {
      mkdirSync(path.join(root, 'pricing'), {recursive: true})
      writeFileSync(path.join(root, 'index.html'), '<h1>Duplicated site</h1>')
      writeFileSync(path.join(root, 'pricing/index.html'), '<h1>Pricing</h1>')
    }
    const result = outputs.run({siteDir, apexDir})
    assert.ok(result.violations.some(v => /one screen/.test(v.message)))
    assert.ok(result.violations.some(v => /root document/.test(v.message)))
    assert.ok(result.violations.some(v => v.rel === 'pricing/index.html'))
  } finally { rmSync(dir, {recursive: true, force: true}) }
})
