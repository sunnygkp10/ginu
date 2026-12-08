import { readFileSync, readdirSync, statSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const PACKAGE_ROOT = fileURLToPath(new URL('../../', import.meta.url))

/** The source trees every lint reads: the site's, and the holding page's. */
export const SOURCE_ROOTS = ['src', 'src-apex']

const SKIP_DIRS = new Set(['node_modules', 'dist', 'dist-apex', '.astro', '.git'])

const TEXT_EXTENSIONS = new Set([
  '.astro',
  '.css',
  '.html',
  '.js',
  '.json',
  '.jsx',
  '.md',
  '.mdx',
  '.mjs',
  '.svg',
  '.ts',
  '.tsx',
  '.txt',
  '.xml',
  '.yaml',
  '.yml',
])

export function* walk(dir) {
  let entries
  try {
    entries = readdirSync(dir, { withFileTypes: true })
  } catch {
    return
  }
  for (const entry of entries.sort((a, b) => a.name.localeCompare(b.name))) {
    if (entry.name.startsWith('.') && entry.name !== '.well-known') continue
    const absolute = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      if (SKIP_DIRS.has(entry.name)) continue
      yield* walk(absolute)
    } else if (entry.isFile()) {
      yield absolute
    }
  }
}

/**
 * Every text file under the given roots, as { rel, abs, lines }. `rel` is
 * relative to `base` so a message and an allow-file entry name the same thing.
 */
export function textFiles(roots, base = PACKAGE_ROOT) {
  const files = []
  for (const root of roots) {
    const absoluteRoot = path.isAbsolute(root) ? root : path.join(base, root)
    let exists = true
    try {
      statSync(absoluteRoot)
    } catch {
      exists = false
    }
    if (!exists) continue
    for (const abs of walk(absoluteRoot)) {
      if (!TEXT_EXTENSIONS.has(path.extname(abs))) continue
      files.push({
        abs,
        rel: path.relative(base, abs),
        lines: readFileSync(abs, 'utf8').split('\n'),
      })
    }
  }
  return files.sort((a, b) => a.rel.localeCompare(b.rel))
}

/** Every built HTML file under an output directory. */
export function htmlFiles(outDir) {
  const files = []
  for (const abs of walk(outDir)) {
    if (path.extname(abs) !== '.html') continue
    files.push({ abs, rel: path.relative(outDir, abs), text: readFileSync(abs, 'utf8') })
  }
  return files.sort((a, b) => a.rel.localeCompare(b.rel))
}
