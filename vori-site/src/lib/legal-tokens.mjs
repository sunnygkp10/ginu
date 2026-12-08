/**
 * The legal documents' tokens, and the rule for a token that cannot be filled.
 *
 * Split out of `legal.mjs` because that module uses `import.meta.glob`, which
 * only exists under Vite — this half is plain Node, so `test/legal.test.mjs`
 * can prove the omission rule instead of trusting it.
 *
 * A token resolves from one of two places:
 *
 *   entity.json        the provider's own identity (design §9.3)
 *   legal-facts.json   what a running service does — the activity table
 *
 * An empty value in `legal-facts.json` means the fact is NOT established. It
 * must never render as a blank, a dash or "TBC" (design §9.3), and it must not
 * be guessed: `resolveBody` drops the line instead.
 */
import { entity, providerLines } from './entity.mjs'
import facts from '../../legal-facts.json' with { type: 'json' }

/** Every token a legal source may use. A name that is not here never resolves. */
export const legalTokenValues = {
  provider_block: providerLines().join('\n\n'),
  support_email: entity.supportEmail,
  ...Object.fromEntries(Object.entries(facts).filter(([name]) => !name.startsWith('_'))),
}

/** The token names, for the test that refuses a typo in a source file. */
export const legalTokenNames = Object.keys(legalTokenValues)

/**
 * Substitute the tokens that resolve, and omit what cannot be told truthfully.
 *
 * A *line* carrying a token with no value is dropped from its block; a block is
 * dropped only when nothing is left of it. That is the original whole-block
 * behaviour for every block that is a single line, and it is what lets one
 * unknown fact cost one bullet instead of a whole row.
 *
 * Pure, so it can be tested and red-proved. `values` is only ever passed by the
 * test.
 */
export function resolveBody(source, values = legalTokenValues) {
  const resolves = line => [...line.matchAll(/\{(\w+)\}/g)].every(([, key]) => String(values[key] ?? '').trim() !== '')
  const fill = line => line.replace(/\{(\w+)\}/g, (_, key) => String(values[key]))
  return source
    .split(/\n\n+/)
    .map(block => {
      if (/^- /.test(block)) return block.split('\n').filter(resolves).map(fill).join('\n')
      return resolves(block) ? fill(block) : ''
    })
    .filter(block => block.trim())
    .join('\n\n')
}

/**
 * What may not survive in a source that is in force: a square-bracket
 * placeholder (a bracket that is not the label of a Markdown link), a drafting
 * note, or the operator's personal name. Returns the problems, empty when the
 * source is publishable. Pure, so the test can red-prove it.
 */
export function unpublishable(source) {
  const problems = []
  if (/\[(?![^\]\n]*\]\()/.test(source)) problems.push('a square-bracket placeholder')
  if (/DRAFT NOTE/.test(source)) problems.push('a DRAFT NOTE')
  if (/the user/.test(source)) problems.push('the operator\'s personal name')
  return problems
}
