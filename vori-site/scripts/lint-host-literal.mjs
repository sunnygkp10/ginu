/**
 * Rule 1: no host is ever written into the source (§10.7, task 1.6).
 *
 * Every absolute URL derives from {origin} in entity.json, so promoting the
 * beta host to the apex is a DNS change plus one rebuild and nothing else. A
 * literal host under src/ is a defect: it would survive the rebuild and point
 * at the wrong place, or worse, at the right place by accident today and the
 * wrong one tomorrow.
 *
 * The pattern is not typed here either — it is derived from the hosts in
 * entity.json, so it follows them. A reviewer's hand check is the same check:
 *
 *     grep -rn 'vori\.dev' vori-site/src/
 *
 * Exceptions are listed by line in scripts/allow/host-literals.txt. The design
 * permits them in one place only: the legal documents' own body text, where
 * the notice names the site as the provider's property.
 */

import { readFileSync } from 'node:fs'
import path from 'node:path'

import { isAllowed, loadAllowFile, staleEntries } from './lib/allow.mjs'
import { PACKAGE_ROOT, SOURCE_ROOTS, textFiles } from './lib/scan.mjs'

export const NAME = 'host-literal'

const ALLOW_FILE = path.join(PACKAGE_ROOT, 'scripts/allow/host-literals.txt')

function escape(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** Every host string the source must not contain, from entity.json. */
export function hostPatterns(base = PACKAGE_ROOT) {
  const entity = JSON.parse(readFileSync(path.join(base, 'entity.json'), 'utf8'))
  const hosts = new Set()
  for (const key of ['origin', 'apex_origin']) {
    const value = typeof entity[key] === 'string' ? entity[key].trim() : ''
    if (!value) continue
    let hostname
    try {
      hostname = new URL(value).hostname
    } catch {
      continue
    }
    hosts.add(hostname)
    const labels = hostname.split('.')
    if (labels.length >= 2) hosts.add(labels.slice(-2).join('.'))
  }
  return [...hosts].sort((a, b) => b.length - a.length)
}

export function run({ base = PACKAGE_ROOT, roots = SOURCE_ROOTS, allowFile = ALLOW_FILE } = {}) {
  const hosts = hostPatterns(base)
  const violations = []
  if (hosts.length === 0) {
    return { name: NAME, violations, stale: [], hosts }
  }

  const pattern = new RegExp(`(?:^|[^A-Za-z0-9.-])(${hosts.map(escape).join('|')})\\b`, 'i')
  const allow = loadAllowFile(allowFile)

  for (const file of textFiles(roots, base)) {
    file.lines.forEach((line, index) => {
      if (!pattern.test(line)) return
      const lineNumber = index + 1
      if (isAllowed(allow, file.rel, lineNumber)) return
      violations.push({
        rel: file.rel,
        line: lineNumber,
        text: line.trim(),
        message: `a host is written into the source; derive the URL from {origin} instead`,
      })
    })
  }

  return { name: NAME, violations, stale: staleEntries(allow), hosts, allowFile }
}
