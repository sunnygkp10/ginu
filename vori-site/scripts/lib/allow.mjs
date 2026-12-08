import { existsSync, readFileSync } from 'node:fs'

/**
 * An allow file lists exceptions BY LINE, never by pattern (§10.7 rule 1).
 * One entry per line:
 *
 *     src/legal/privacy/v1.md:42   # why this one is allowed
 *
 * By line rather than by pattern is the point: the exception is pinned to a
 * place, and when the file moves underneath it the entry goes stale and the
 * lint says so. A stale entry is a failure, not a warning, so the file cannot
 * quietly grow into a pattern.
 */
export function loadAllowFile(file) {
  const entries = new Map()
  if (!file || !existsSync(file)) return entries

  const lines = readFileSync(file, 'utf8').split('\n')
  lines.forEach((raw, index) => {
    const text = raw.replace(/#.*$/, '').trim()
    if (!text) return
    const match = /^(.+):(\d+)$/.exec(text)
    if (!match) {
      throw new Error(
        `${file}:${index + 1}: an allow entry must read "path/to/file:line", got "${text}".`,
      )
    }
    entries.set(`${match[1]}:${match[2]}`, { file, entryLine: index + 1, used: false })
  })
  return entries
}

/** True if this violation is allowed; marks the entry used. */
export function isAllowed(allow, rel, lineNumber) {
  const entry = allow.get(`${rel}:${lineNumber}`)
  if (!entry) return false
  entry.used = true
  return true
}

/** Entries that matched nothing this run. Stale allowances are failures. */
export function staleEntries(allow) {
  return [...allow.entries()].filter(([, entry]) => !entry.used).map(([key]) => key)
}
