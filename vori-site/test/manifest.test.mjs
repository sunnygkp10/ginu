/**
 * The manifest reader (§10.2, decision 0035, task 1.10). The property under
 * test is refusal: a field that does not resolve names itself and stops the
 * build, and an unreachable manifest stops it too, so the previous deploy
 * stays up.
 */

import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import {
  ManifestError,
  formatSize,
  latestFor,
  loadManifest,
  platformRelease,
  releases,
} from '../src/lib/manifest.mjs'

const FIXTURE = fileURLToPath(new URL('../fixtures/manifest.json', import.meta.url))
const EMPTY = fileURLToPath(new URL('../fixtures/manifest-empty.json', import.meta.url))

function temporaryManifest(document) {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'vori-site-manifest-'))
  const file = path.join(dir, 'manifest.json')
  writeFileSync(file, JSON.stringify(document))
  return { file, cleanup: () => rmSync(dir, { recursive: true, force: true }) }
}

const ONE_GOOD_VERSION = {
  version: '1.0.0',
  released: '2026-09-01',
  notes: 'notes/1.0.0.md',
  platforms: {
    mac: {
      url: 'https://example.test/vori.dmg',
      sha256: 'a'.repeat(64),
      size_bytes: 84500000,
      min_os: '14.0',
      hardware: 'Apple silicon',
    },
  },
}

test('the fixture resolves every field the site needs, per platform per version', async () => {
  const entry = await latestFor('mac', FIXTURE)
  for (const field of [
    'version',
    'url',
    'sha256',
    'sizeBytes',
    'size',
    'minOs',
    'hardware',
    'released',
    'notes',
  ]) {
    assert.ok(entry[field], `${field} did not resolve`)
  }
})

test('versions come back newest first', async () => {
  const versions = await releases(FIXTURE)
  assert.ok(versions.length >= 2)
  assert.deepEqual(
    versions.map((version) => version.version),
    [...versions.map((version) => version.version)].sort().reverse(),
  )
})

test('a platform absent from a version resolves to nothing, not a placeholder', async () => {
  const entry = await platformRelease('0.3.0', 'windows', FIXTURE)
  assert.equal(entry, null)
})

test('a missing field refuses, and names the field', async () => {
  for (const field of ['url', 'sha256', 'size_bytes', 'min_os', 'hardware']) {
    const broken = structuredClone(ONE_GOOD_VERSION)
    delete broken.platforms.mac[field]
    const { file, cleanup } = temporaryManifest({ versions: [broken] })
    try {
      await assert.rejects(loadManifest(file), (error) => {
        assert.ok(error instanceof ManifestError)
        assert.match(error.message, new RegExp(`platforms\\.mac\\.${field} is missing`))
        assert.match(error.message, /refuses rather than substituting a default/)
        return true
      })
    } finally {
      cleanup()
    }
  }
})

test('a missing release date or notes pointer refuses too', async () => {
  for (const field of ['released', 'notes']) {
    const broken = structuredClone(ONE_GOOD_VERSION)
    delete broken[field]
    const { file, cleanup } = temporaryManifest({ versions: [broken] })
    try {
      await assert.rejects(loadManifest(file), new RegExp(`versions\\[0\\]\\.${field} is missing`))
    } finally {
      cleanup()
    }
  }
})

test('a platform the site does not know is refused rather than ignored', async () => {
  const broken = structuredClone(ONE_GOOD_VERSION)
  broken.platforms.toaster = { ...broken.platforms.mac }
  const { file, cleanup } = temporaryManifest({ versions: [broken] })
  try {
    await assert.rejects(loadManifest(file), /toaster is not a platform this site knows/)
  } finally {
    cleanup()
  }
})

test('an unreachable manifest fails, so the previous deploy stays up', async () => {
  await assert.rejects(
    loadManifest('http://127.0.0.1:1/manifest.json'),
    /is unreachable[\s\S]*previous deploy stays up/,
  )
})

test('a manifest that is not JSON fails', async () => {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'vori-site-manifest-'))
  const file = path.join(dir, 'manifest.json')
  writeFileSync(file, 'not json')
  try {
    await assert.rejects(loadManifest(file), /is not valid JSON/)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('a manifest with no released version is valid, and says so by being empty', async () => {
  assert.deepEqual(await releases(EMPTY), [])
  assert.equal(await latestFor('mac', EMPTY), null)
})

test('the size token reads the way a reader reads it', () => {
  assert.equal(formatSize(84500000), '85 MB')
  assert.equal(formatSize(2400000), '2.4 MB')
  assert.equal(formatSize(3200000000), '3.2 GB')
})
