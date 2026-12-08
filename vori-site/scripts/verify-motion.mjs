// Backwards-compatible entry for the rework's motion and interaction checks.
process.argv.push('--interactions-only')
await import('./verify-rework.mjs')
