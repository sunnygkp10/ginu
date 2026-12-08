/**
 * One scale file, and no literal size anywhere else (task 1.9).
 *
 * This site does not inherit a type scale from anywhere — design §11 says it
 * inherits nothing, and the visual pass owns the typeface, the ramp and the
 * role names. What survives that is the one property worth keeping: text is
 * sized by naming the role it plays, and every size lives in one file, so the
 * whole site moves together.
 *
 * src/styles/type.css is that file. It may carry literal sizes. Everywhere
 * else, size text with a role class (class="t-lede") or with the custom
 * property (font-size: var(--text-lede)), and the role must exist in the scale
 * file. The list of roles is read out of the scale file, so renaming a role is
 * one edit and the lint follows.
 *
 * The scale file itself is held to its own promise: one base, one ratio. Every
 * `--step-n` must equal base × ratio^n to three decimals, and every
 * `--text-<role>` must be built from steps — a fixed step, or a clamp between
 * two steps with a viewport term in the middle. A role typed as `1.375rem` is
 * a one-off size wearing a role's name, and it fails here.
 */

import { readFileSync } from 'node:fs'
import path from 'node:path'

import { PACKAGE_ROOT, SOURCE_ROOTS, textFiles } from './lib/scan.mjs'

export const NAME = 'font-size'

export const SCALE_FILE = path.join('src', 'styles', 'type.css')

/** The role names the scale file defines: --text-<role>. */
export function roles(base = PACKAGE_ROOT) {
  const text = readFileSync(path.join(base, SCALE_FILE), 'utf8')
  const found = new Set()
  for (const match of text.matchAll(/--text-([a-z0-9-]+)\s*:/g)) found.add(match[1])
  if (found.size === 0) {
    throw new Error(`${SCALE_FILE} defines no --text-* role; the scale file cannot be empty.`)
  }
  return found
}

const STEP = /^var\(\s*--step-(-?\d+)\s*\)$/
const VIEWPORT = /^-?\d*\.?\d+(vw|vi|svw|dvw)$/

/**
 * Checks the scale file against its own base and ratio. Returns violations in
 * the same shape as the source scan, so one report covers both.
 */
export function checkScale(text, rel = SCALE_FILE) {
  const violations = []
  const lines = text.split('\n')
  const add = (index, message) => violations.push({ rel, line: index + 1, text: lines[index].trim(), message })

  const base = /--type-base\s*:\s*([\d.]+)rem/.exec(text)
  const ratio = /--type-ratio\s*:\s*([\d.]+)/.exec(text)
  if (!base || !ratio) {
    add(0, 'the scale file must declare --type-base (in rem) and --type-ratio')
    return violations
  }
  const steps = new Set()
  lines.forEach((line, index) => {
    const step = /--step-(-?\d+)\s*:\s*([\d.]+)rem/.exec(line)
    if (step) {
      const n = Number(step[1])
      const expected = Number(base[1]) * Number(ratio[1]) ** n
      if (Math.abs(Number(step[2]) - expected) > 0.0015) {
        add(index, `--step-${n} is ${step[2]}rem but base × ratio^${n} is ${expected.toFixed(3)}rem`)
      }
      steps.add(n)
      return
    }
    const role = /--text-([a-z0-9-]+)\s*:\s*([^;]+);/.exec(line)
    if (!role) return
    const value = role[2].trim()
    const fixed = STEP.exec(value)
    if (fixed) {
      if (!steps.has(Number(fixed[1]))) add(index, `--text-${role[1]} uses --step-${fixed[1]}, which is not defined above it`)
      return
    }
    const fluid = /^clamp\(\s*(var\([^)]*\)|[^,]+),\s*([^,]+),\s*(var\([^)]*\)|[^,)]+)\s*\)$/.exec(value)
    if (fluid) {
      const [low, middle, high] = [fluid[1], fluid[2], fluid[3]].map((part) => part.trim())
      const lowStep = STEP.exec(low), highStep = STEP.exec(high)
      if (!lowStep || !highStep) add(index, `--text-${role[1]} must clamp between two steps`)
      else if (Number(lowStep[1]) >= Number(highStep[1])) add(index, `--text-${role[1]} clamps from a higher step to a lower one`)
      if (!VIEWPORT.test(middle)) add(index, `--text-${role[1]}: the middle of a fluid role is a viewport term, not a size`)
      return
    }
    add(index, `--text-${role[1]} is a one-off size; build it from steps (var(--step-n) or clamp(var(--step-a), Nvw, var(--step-b)))`)
  })
  return violations
}

export function run({ base = PACKAGE_ROOT, roots = SOURCE_ROOTS, scaleFile = SCALE_FILE } = {}) {
  const known = roles(base)
  const violations = checkScale(readFileSync(path.join(base, scaleFile), 'utf8'), scaleFile)

  const add = (file, index, message, text) =>
    violations.push({ rel: file.rel, line: index + 1, text: text.trim(), message })

  for (const file of textFiles(roots, base)) {
    const isScale = file.rel === scaleFile

    file.lines.forEach((line, index) => {
      for (const match of line.matchAll(/font-size\s*:\s*([^;}\n]+)/gi)) {
        const value = match[1].trim()
        const role = /^var\(\s*--text-([a-z0-9-]+)\s*\)$/i.exec(value)
        if (role) {
          if (!known.has(role[1])) {
            add(file, index, `--text-${role[1]} is not a role in ${scaleFile}`, line)
          }
          continue
        }
        if (isScale) continue
        add(
          file,
          index,
          `a literal font size outside ${scaleFile}; name a role instead (font-size: var(--text-…) or class="t-…")`,
          line,
        )
      }

      if (!isScale && /--(text|step)-[a-z0-9-]+\s*:/i.test(line)) {
        add(file, index, `a type role is defined outside ${scaleFile}`, line)
      }

      if (!isScale && /var\(\s*--step-/.test(line)) {
        add(file, index, 'a raw scale step is used outside the scale file; name a role instead', line)
      }

      if (/\bfontSize\b/.test(line)) {
        add(file, index, 'fontSize in a style object; name a role instead', line)
      }

      if (/\btext-\[/.test(line)) {
        add(file, index, 'an arbitrary text-size utility; name a role instead', line)
      }

      if (!isScale && /\bfont\s*:\s*[^;}\n]*\d/.test(line)) {
        add(file, index, 'the font shorthand carries a size; name a role instead', line)
      }
    })
  }

  return { name: NAME, violations, stale: [] }
}
