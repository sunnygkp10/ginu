/**
 * Two outputs from one source, and they never mix (§10.1, §9.5, task 1.11).
 *
 * dist/ is the site, built for whichever host {origin} names. dist-apex/ is
 * the holding page, built for the apex. They go to different distributions, so
 * the failure worth preventing is concrete: the apex serving a page of the
 * beta site by accident, before the site is ready to be there.
 *
 * What is checked: the apex output holds exactly one page, that page is not
 * the site's root document, and no page of the site appears in it.
 */

import { readFileSync } from 'node:fs'
import path from 'node:path'

import { htmlFiles } from './lib/scan.mjs'

export const NAME = 'two-outputs'

export function run({ siteDir, apexDir } = {}) {
  const violations = []
  const fail = (message, rel = '') => violations.push({ rel, message })

  const sitePages = htmlFiles(siteDir).map((file) => file.rel.split(path.sep).join('/'))
  const apexPages = htmlFiles(apexDir).map((file) => file.rel.split(path.sep).join('/'))

  if (apexPages.length === 0) fail('the apex output has no page')
  if (apexPages.length > 1) {
    fail(`the holding page is one screen; the apex output holds ${apexPages.length} pages`)
  }
  if (apexPages.length === 1 && apexPages[0] !== 'index.html') {
    fail('the holding page must be the apex root document', apexPages[0])
  }

  for (const page of apexPages) {
    if (page === 'index.html') continue
    if (sitePages.includes(page)) fail('is a page of the site, in the apex output', page)
  }

  const siteRoot = path.join(siteDir, 'index.html')
  const apexRoot = path.join(apexDir, 'index.html')
  try {
    if (readFileSync(siteRoot).equals(readFileSync(apexRoot))) {
      fail('the apex output is serving the site’s own root document', 'index.html')
    }
  } catch (error) {
    fail(`could not compare the two root documents: ${error.message}`)
  }

  const site = path.resolve(siteDir)
  const apex = path.resolve(apexDir)
  if (site === apex || apex.startsWith(`${site}${path.sep}`) || site.startsWith(`${apex}${path.sep}`)) {
    fail('the two outputs are the same directory, or one is inside the other')
  }

  return { name: NAME, violations, stale: [] }
}
