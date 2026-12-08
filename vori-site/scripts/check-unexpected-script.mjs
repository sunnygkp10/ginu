/**
 * Visual rework contract: one self-hosted module entry per site route for the
 * shared menu and conditional page behaviours. No inline scripts, handlers or
 * third-party runtime. The separate apex holding page has no script allowance.
 * JSON-LD is data and remains allowed anywhere. Inspect built HTML so incidental
 * hydration and generator output obey the same boundary as hand-written code.
 */

import { readFileSync } from 'node:fs'
import path from 'node:path'

import { PACKAGE_ROOT, htmlFiles } from './lib/scan.mjs'

export const NAME = 'unexpected-script'

const ALLOW_FILE = path.join(PACKAGE_ROOT, 'scripts/allow/scripts.json')

const EVENT_ATTRIBUTE =
  /\son(?:click|load|error|submit|change|input|focus|blur|scroll|mouse[a-z]+|key[a-z]+|touch[a-z]+|pointer[a-z]+)\s*=/i

export function allowedPages(target, allowFile = ALLOW_FILE) {
  const document = JSON.parse(readFileSync(allowFile, 'utf8'))
  return document[target] ?? {}
}

function maxFor(allowed, rel) {
  const entry = rel in allowed ? allowed[rel] : allowed['*']
  return typeof entry === 'object' && entry !== null ? (entry.max ?? 1) : 1
}

export function run({ outDir, target = 'site', allowFile = ALLOW_FILE } = {}) {
  const allowed = allowedPages(target, allowFile)
  const violations = []

  for (const file of htmlFiles(outDir)) {
    const tags = [...file.text.matchAll(/<script\b[^>]*>/gi)].map((match) => match[0])
    const code = tags.filter((tag) => !/type\s*=\s*["']application\/ld\+json["']/i.test(tag))

    if (code.length > 0 && !(file.rel in allowed || '*' in allowed)) {
      violations.push({
        rel: file.rel,
        message: `ships ${code.length} script tag(s); this page has no script allowance (${Object.keys(allowed).join(', ') || 'none'})`,
        text: code[0],
      })
    } else {
      const max = maxFor(allowed, file.rel)
      if (code.length > max) {
        violations.push({
          rel: file.rel,
          message: `ships ${code.length} script tags; the allowance is ${max}`,
          text: code[max],
        })
      }
    }

    for (const tag of code) {
      if (!/\bsrc=["']\/[^/][^"']*["']/i.test(tag) || !/\btype=["']module["']/i.test(tag)) {
        violations.push({ rel: file.rel, message: 'code must be one self-hosted external module; inline and third-party scripts are forbidden', text: tag })
      }
    }

    if (EVENT_ATTRIBUTE.test(file.text)) {
      violations.push({
        rel: file.rel,
        message: 'carries an inline event handler, which is JavaScript by another name',
        text: EVENT_ATTRIBUTE.exec(file.text)[0].trim(),
      })
    }

    if (/href\s*=\s*["']javascript:/i.test(file.text)) {
      violations.push({ rel: file.rel, message: 'carries a javascript: URL', text: 'javascript:' })
    }
  }

  return { name: NAME, violations, stale: [] }
}
