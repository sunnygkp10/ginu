/** One way of saying what failed, for every check in this package. */
export function report(result) {
  const { name, violations = [], stale = [], allowFile } = result
  const ok = violations.length === 0 && stale.length === 0

  if (ok) {
    console.log(`  ok    ${name}`)
    return true
  }

  console.log(`  FAIL  ${name}`)
  for (const violation of violations) {
    const where = violation.line ? `${violation.rel}:${violation.line}` : violation.rel
    console.log(`        ${where ? `${where}  ` : ''}${violation.message}`)
    if (violation.text) console.log(`          ${violation.text}`)
  }
  for (const entry of stale) {
    console.log(
      `        ${entry}  is allowed in ${allowFile ?? 'the allow file'} but no longer matches; ` +
        `remove the entry or move it to the line it now belongs to`,
    )
  }
  return false
}

export function reportAll(results) {
  return results.map(report).every(Boolean)
}
