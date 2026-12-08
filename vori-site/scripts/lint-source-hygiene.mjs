/**
 * Nothing typed that is data (§10.1, task 1.8).
 *
 * The source may not carry a version string, a company name, a postal address,
 * a release date or a platform-availability flag. Every one of those is data:
 * it comes from the manifest (§10.2) or from entity.json (§9.3), and a lookup
 * that fails to resolve refuses or omits its line rather than being typed in by
 * hand. The failure this prevents is a page that is true on the day it is
 * written and quietly false a month later.
 *
 * The legal documents are the one exception the design names: their own
 * version and effective-date lines are theirs to carry. That exemption is
 * scoped to src/legal/ and to lines that are actually about a version or an
 * effective date. Anything else goes in the allow file, by line.
 */

import path from 'node:path'

import { isAllowed, loadAllowFile, staleEntries } from './lib/allow.mjs'
import { PACKAGE_ROOT, SOURCE_ROOTS, textFiles } from './lib/scan.mjs'

export const NAME = 'source-hygiene'

const ALLOW_FILE = path.join(PACKAGE_ROOT, 'scripts/allow/source-hygiene.txt')

const MONTHS =
  'January|February|March|April|May|June|July|August|September|October|November|December'

export const RULES = [
  {
    id: 'version-string',
    pattern: /(?<![\d.])\d+\.\d+\.\d+(?!\.?\d)/,
    message: 'a version string is typed into the source; take it from the manifest',
    legalVersionLineExempt: true,
  },
  {
    id: 'corporate-suffix',
    // A suffix that follows a word on the line — "vori Limited", not a
    // sentence that happens to begin with "Limited".
    pattern: /\S[ \t]+(Ltd|Limited|Inc|Incorporated|LLC|LLP|PLC|GmbH|Pty|SARL|Corp)\b\.?/,
    message:
      'a corporate suffix is typed into the source; the provider is {entity_name} from entity.json',
  },
  {
    id: 'postal-address',
    pattern: new RegExp(
      [
        String.raw`\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b`,
        String.raw`\b\d+[A-Za-z]?,?\s+([A-Z][A-Za-z.'’-]*\s+){0,3}(Street|St\.|Road|Rd\.|Avenue|Ave\.|Lane|Ln\.|Drive|Dr\.|Way|Close|Court|Square|Place|Suite|Floor|Unit|Boulevard)\b`,
        String.raw`\bP\.?\s?O\.?\s?Box\b`,
      ].join('|'),
    ),
    message:
      'a postal address is typed into the source; it is {registered_address}, and it omits its line until it resolves',
  },
  {
    id: 'release-date',
    pattern: new RegExp(
      [
        String.raw`\b\d{4}-\d{2}-\d{2}\b`,
        String.raw`\b\d{1,2}\s+(${MONTHS})\s+\d{4}\b`,
        String.raw`\b(${MONTHS})\s+\d{1,2},\s*\d{4}\b`,
      ].join('|'),
    ),
    message: 'a date is typed into the source; release dates come from the manifest',
    legalVersionLineExempt: true,
  },
  {
    id: 'platform-availability',
    pattern: /\bApple silicon\b|\bIntel Mac\b|\bcoming soon\b|\bmacOS\s+\d|\bM[1-9]\s+(Mac|chip)\b/i,
    message:
      'platform availability or a hardware label is typed into the source; it is decided by the manifest',
  },
]

/** The legal documents' own version and effective-date lines. */
function isLegalVersionLine(rel, line) {
  const inLegal = rel.split(path.sep).includes('legal')
  if (!inLegal) return false
  return /\b(version|effective)\b/i.test(line)
}

export function run({ base = PACKAGE_ROOT, roots = SOURCE_ROOTS, allowFile = ALLOW_FILE } = {}) {
  const allow = loadAllowFile(allowFile)
  const violations = []

  for (const file of textFiles(roots, base)) {
    file.lines.forEach((line, index) => {
      const lineNumber = index + 1
      for (const rule of RULES) {
        if (!rule.pattern.test(line)) continue
        if (rule.legalVersionLineExempt && isLegalVersionLine(file.rel, line)) continue
        if (isAllowed(allow, file.rel, lineNumber)) return
        violations.push({
          rel: file.rel,
          line: lineNumber,
          text: line.trim(),
          rule: rule.id,
          message: rule.message,
        })
      }
    })
  }

  return { name: NAME, violations, stale: staleEntries(allow), allowFile }
}
