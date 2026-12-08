/**
 * The output layout the serving contract expects (§10.1, §10.3 item 2, FR-40,
 * task 1.2).
 *
 *   dist/index.html            the root
 *   dist/{page}/index.html     every clean URL
 *   dist/404.html              served for any unknown path, with status 404
 *   dist/_assets/…             hashed, so it can be cached for a year
 *
 * The check is here rather than in a reviewer's head because the serving rules
 * server-platform writes (clean URLs, the two cache headers) are written
 * against this shape, and a generator that quietly changes it breaks them
 * silently.
 */

import { existsSync, statSync } from 'node:fs'
import path from 'node:path'

import { htmlFiles, walk } from './lib/scan.mjs'

export const NAME = 'output-layout'

const HASHED = /\.[A-Za-z0-9_-]{8,}\.[a-z0-9]+$/

export function run({ outDir, requireNotFound = true, requireAssets = true } = {}) {
  const violations = []
  const fail = (message, rel = '') => violations.push({ rel, message })

  if (!existsSync(outDir)) {
    fail(`${outDir} was not produced`)
    return { name: NAME, violations, stale: [] }
  }

  if (!existsSync(path.join(outDir, 'index.html'))) fail('index.html is missing', 'index.html')
  if (requireNotFound && !existsSync(path.join(outDir, '404.html'))) {
    fail('404.html is missing; every unknown path is served from it', '404.html')
  }

  for (const file of htmlFiles(outDir)) {
    const rel = file.rel.split(path.sep).join('/')
    if (rel === 'index.html' || rel === '404.html') continue
    if (rel.endsWith('/index.html')) continue
    fail(`is not a clean URL; every page is {page}/index.html`, rel)
  }

  const assetsDir = path.join(outDir, '_assets')
  if (requireAssets) {
    if (!existsSync(assetsDir) || !statSync(assetsDir).isDirectory()) {
      fail('_assets/ was not produced; assets must be hashed and cacheable', '_assets')
    } else {
      const assets = [...walk(assetsDir)]
      if (assets.length === 0) fail('_assets/ is empty', '_assets')
      for (const asset of assets) {
        const name = path.basename(asset)
        if (!HASHED.test(name)) {
          fail('is not content-hashed, and is cached for a year', `_assets/${name}`)
        }
      }
    }
  }

  return { name: NAME, violations, stale: [] }
}
