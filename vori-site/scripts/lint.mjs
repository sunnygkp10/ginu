/**
 * Every check that reads the source. `scripts/build.mjs` runs this first and
 * stops if it fails, so a defect never reaches an output directory.
 *
 *   node scripts/lint.mjs
 */

import * as hostLiteral from './lint-host-literal.mjs'
import * as sourceHygiene from './lint-source-hygiene.mjs'
import * as type from './lint-type.mjs'
import * as motion from './lint-motion.mjs'

export function runSourceLints(options = {}) {
  return [hostLiteral.run(options), sourceHygiene.run(options), type.run(options), motion.run(options)]
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const { reportAll } = await import('./lib/report.mjs')
  console.log('source checks')
  const ok = reportAll(runSourceLints())
  process.exit(ok ? 0 : 1)
}
