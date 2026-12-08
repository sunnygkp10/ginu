/**
 * The build. `pnpm --dir vori-site build` runs this and nothing else.
 *
 *   1. the source checks — no host literal, nothing typed that is data, no
 *      literal font size (tasks 1.6, 1.8, 1.9);
 *   2. the tokens — an unresolved {entity_name} or {origin} fails here, before
 *      anything is written (task 1.4);
 *   3. the manifest — read once, validated whole, and an unreachable one fails
 *      the build so the previous deploy stays up (task 1.10);
 *   4. two builds from one source: the site, then the holding page (task 1.11);
 *   5. robots.txt, the sitemap and the headers file, keyed on {origin} (1.7);
 *   6. the output checks — the clean-URL layout, the no-JavaScript default,
 *      and the two outputs staying apart (tasks 1.2, 1.3, 1.11).
 *
 * Every step fails loudly. None of them warns.
 */

import { spawnSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import path from 'node:path'

import * as outputLayout from './check-output-layout.mjs'
import * as twoOutputs from './check-two-outputs.mjs'
import * as unexpectedScript from './check-unexpected-script.mjs'
import * as pagePolicy from './check-page-policy.mjs'
import { emit } from './emit-serving-files.mjs'
import { reportAll } from './lib/report.mjs'
import { PACKAGE_ROOT } from './lib/scan.mjs'
import { runSourceLints } from './lint.mjs'

const lintOnly = process.argv.includes('--lint-only')

const SITE_DIR = path.join(PACKAGE_ROOT, 'dist')
const APEX_DIR = path.join(PACKAGE_ROOT, 'dist-apex')
const ASTRO_BIN = path.join(PACKAGE_ROOT, 'node_modules/astro/astro.js')

function die(message) {
  console.error(`\nvori-site build failed: ${message}\n`)
  process.exit(1)
}

// 1. Source checks.
console.log('source checks')
if (!reportAll(runSourceLints())) die('the source checks did not pass')
if (lintOnly) process.exit(0)

// 2. Tokens. Importing the module resolves them; a required one that does not
//    resolve throws here, and nothing has been written yet.
let entity
try {
  entity = await import('../src/lib/entity.mjs')
} catch (error) {
  die(error.message)
}
console.log(`\norigin  ${entity.origin}${entity.isIndexable ? '' : '  (noindex: not the apex)'}`)

// 3. Manifest. Fetched or read once here and handed to both builds as a file,
//    so the network is touched at most once and both outputs see the same data.
let manifest
try {
  manifest = await import('../src/lib/manifest.mjs')
  const source = manifest.manifestSource()
  process.env.VORI_SITE_MANIFEST_ORIGIN = source
  const document = await manifest.loadManifest(source)
  process.env.VORI_SITE_FIXTURE = manifest.isFixture(source) ? '1' : '0'
  const cacheDir = path.join(PACKAGE_ROOT, 'node_modules/.cache/vori-site')
  mkdirSync(cacheDir, { recursive: true })
  const resolved = path.join(cacheDir, 'manifest.json')
  writeFileSync(resolved, JSON.stringify(document, null, 2))
  process.env.VORI_SITE_MANIFEST = resolved
  console.log(
    `manifest  ${document.versions.length} version(s) from ${source}` +
      (manifest.isFixture(source) ? '  (the checked-in fixture: gate row W9)' : ''),
  )
} catch (error) {
  die(error.message)
}

// 4. Two builds from one source.
function astroBuild(target) {
  const label = target === 'apex' ? 'holding page' : 'site'
  console.log(`\nbuilding the ${label}`)
  const result = spawnSync(process.execPath, [ASTRO_BIN, 'build'], {
    cwd: PACKAGE_ROOT,
    stdio: 'inherit',
    env: { ...process.env, VORI_SITE_TARGET: target },
  })
  if (result.status !== 0) die(`astro build (${label}) exited ${result.status}`)
}

astroBuild('site')
astroBuild('apex')

// 5. robots.txt, the sitemap, the headers file.
const siteFiles = emit({ outDir: SITE_DIR, origin: entity.origin, isIndexable: entity.isIndexable })
const apexFiles = emit({ outDir: APEX_DIR, origin: entity.apexOrigin, isIndexable: true })
console.log(`\ndist/      ${siteFiles.join(', ')}`)
console.log(`dist-apex/ ${apexFiles.join(', ')}`)

// 6. Output checks.
console.log('\noutput checks')
const ok = reportAll([
  pagePolicy.run({ outDir: SITE_DIR }),
  { ...pagePolicy.run({ outDir: APEX_DIR }), name: 'page-policy (dist-apex)' },
  { ...outputLayout.run({ outDir: SITE_DIR }), name: 'output-layout (dist)' },
  {
    ...outputLayout.run({ outDir: APEX_DIR, requireNotFound: false }),
    name: 'output-layout (dist-apex)',
  },
  {
    ...unexpectedScript.run({ outDir: SITE_DIR, target: 'site' }),
    name: 'unexpected-script (dist)',
  },
  {
    ...unexpectedScript.run({ outDir: APEX_DIR, target: 'apex' }),
    name: 'unexpected-script (dist-apex)',
  },
  twoOutputs.run({ siteDir: SITE_DIR, apexDir: APEX_DIR }),
])
if (!ok) die('the output checks did not pass')

console.log('\nbuilt dist/ and dist-apex/')
