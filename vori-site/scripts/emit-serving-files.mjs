/**
 * robots.txt, the sitemap and the headers file — all three keyed on the origin
 * token (§10.7 rule 2, §10.3 item 9, task 1.7).
 *
 * A build served from anywhere but the apex is a build nobody should find in a
 * search result. It carries X-Robots-Tag in a headers file, the robots meta tag
 * on every page (BaseLayout does that half) and a robots.txt that disallows
 * everything, from the first deploy — not as a pre-promotion cleanup. The
 * failure that prevents is slow and expensive: a beta host that accumulates
 * links competes with the real site for the product's own name, and
 * de-indexing a host with links takes months.
 *
 * At the apex the same token drops all three and emits a sitemap instead.
 * Nothing is hand-edited at promotion.
 */

import { copyFileSync, existsSync, mkdirSync, writeFileSync } from 'node:fs'
import path from 'node:path'

import { htmlFiles } from './lib/scan.mjs'

/** Paths that exist but are not offered to crawlers (§9.4: reserved, unlinked). */
const SITEMAP_EXCLUDE = new Set(['/404', '/account'])

/** dist/foo/index.html -> /foo ; dist/index.html -> / */
export function pathFor(rel) {
  const posix = rel.split(path.sep).join('/')
  if (posix === 'index.html') return '/'
  if (posix === '404.html') return '/404'
  return `/${posix.replace(/\/index\.html$/, '')}`
}

export function sitemapPaths(outDir) {
  const seen = new Set()
  for (const file of htmlFiles(outDir)) {
    const pathname = pathFor(file.rel)
    if (SITEMAP_EXCLUDE.has(pathname)) continue
    seen.add(pathname)
  }
  return [...seen].sort()
}

/**
 * Also serve the 404 page at the clean URL /404, so the address in the URL map
 * resolves as well as the file the server falls back to.
 */
function mirrorNotFound(outDir) {
  const source = path.join(outDir, '404.html')
  if (!existsSync(source)) return
  const directory = path.join(outDir, '404')
  mkdirSync(directory, { recursive: true })
  copyFileSync(source, path.join(directory, 'index.html'))
}

export function emit({ outDir, origin, isIndexable }) {
  const written = []

  mirrorNotFound(outDir)

  if (isIndexable) {
    writeFileSync(
      path.join(outDir, 'robots.txt'),
      `User-agent: *\nAllow: /\n\nSitemap: ${origin}/sitemap.xml\n`,
    )
    written.push('robots.txt')

    const urls = sitemapPaths(outDir)
      .map((pathname) => `  <url><loc>${origin}${pathname === '/' ? '/' : pathname}</loc></url>`)
      .join('\n')
    writeFileSync(
      path.join(outDir, 'sitemap.xml'),
      `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls}\n</urlset>\n`,
    )
    written.push('sitemap.xml')
  } else {
    writeFileSync(path.join(outDir, 'robots.txt'), 'User-agent: *\nDisallow: /\n')
    written.push('robots.txt')

    writeFileSync(path.join(outDir, '_headers'), '/*\n  X-Robots-Tag: noindex, nofollow\n')
    written.push('_headers')
  }

  return written
}
