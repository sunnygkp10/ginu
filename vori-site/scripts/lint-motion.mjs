/**
 * One motion file, and no literal duration anywhere else.
 *
 * Every transition and animation on the site runs on a token from
 * src/styles/motion.css — an exit, a control, a reveal, an arrival, or one of
 * the named loops — so the whole site speeds up or slows down together and
 * exits stay faster than entrances by construction. A literal `220ms` in a
 * component is how two rounds of building end up with eleven different
 * timings; this check makes that a build failure instead of a review note.
 *
 * Delays (`animation-delay`, `transition-delay`) are phase offsets, not
 * durations, and may be literal. Scripts that animate by requestAnimationFrame
 * are not CSS and are outside this check.
 */

import { readFileSync } from 'node:fs'
import path from 'node:path'

import { PACKAGE_ROOT, SOURCE_ROOTS, textFiles } from './lib/scan.mjs'

export const NAME = 'motion'

export const MOTION_FILE = path.join('src', 'styles', 'motion.css')

const TIME = /(?<![\w.-])-?\d*\.?\d+m?s\b/i
const DECLARATION = /\b(transition|animation)(-duration)?\s*:\s*([^;}\n]+)/gi

/**
 * A script reading a duration token back out of the stylesheet, by number.
 * `parseFloat('2s')` is 2, and the built CSS says `2s` where the source said
 * `2000ms` — so this reads correctly under `astro dev` and is wrong by a
 * factor of a thousand in every deployed build. It cost the homepage showcase
 * a two-millisecond carousel. src/lib/duration.mjs is the only correct way.
 */
const NUMERIC_READ = /\b(parseFloat|parseInt|Number)\s*\(/
const TOKEN_NAME = /--(dur|loop)-[a-z0-9-]+/i
const DURATION_HELPER = path.join('src', 'lib', 'duration.mjs')

/** The duration tokens the motion file defines: --dur-<name> and --loop-<name>. */
export function tokens(base = PACKAGE_ROOT) {
  const text = readFileSync(path.join(base, MOTION_FILE), 'utf8')
  const found = new Set()
  for (const match of text.matchAll(/--(dur|loop)-([a-z0-9-]+)\s*:/g)) found.add(`${match[1]}-${match[2]}`)
  if (found.size === 0) throw new Error(`${MOTION_FILE} defines no duration token; the motion file cannot be empty.`)
  return found
}

export function run({ base = PACKAGE_ROOT, roots = SOURCE_ROOTS, motionFile = MOTION_FILE } = {}) {
  const known = tokens(base)
  const violations = []
  const add = (file, index, message, text) => violations.push({ rel: file.rel, line: index + 1, text: text.trim(), message })

  for (const file of textFiles(roots, base)) {
    const isMotion = file.rel === motionFile
    file.lines.forEach((line, index) => {
      for (const match of line.matchAll(DECLARATION)) {
        const value = match[3]
        for (const token of value.matchAll(/var\(\s*--(dur|loop)-([a-z0-9-]+)\s*\)/g)) {
          const name = `${token[1]}-${token[2]}`
          if (!known.has(name)) add(file, index, `--${name} is not a token in ${motionFile}`, line)
        }
        if (isMotion) continue
        if (TIME.test(value)) {
          add(file, index, `a literal duration outside ${motionFile}; use a token (var(--dur-…) or var(--loop-…))`, line)
        }
      }
      if (!isMotion && /--(dur|loop)-[a-z0-9-]+\s*:/i.test(line)) {
        add(file, index, `a duration token is defined outside ${motionFile}`, line)
      }
      if (file.rel !== DURATION_HELPER && NUMERIC_READ.test(line) && TOKEN_NAME.test(line)) {
        add(file, index, `a duration token read as a bare number; the built CSS says 2s where ${motionFile} says 2000ms, so use durationToken() from ${DURATION_HELPER}`, line)
      }
    })
  }

  return { name: NAME, violations, stale: [] }
}
