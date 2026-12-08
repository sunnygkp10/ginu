/**
 * Every absolute URL the site emits derives from here, and here derives it
 * from {origin} (§10.7 rule 1). A host string typed anywhere under `src/` is a
 * defect; `scripts/lint-host-literal.mjs` fails the build on one.
 */

import { origin } from './entity.mjs'

/** Where the Atom feed lives. One place, so the feed and the alternate agree. */
export const FEED_PATH = '/releases/feed.xml'

/** Paths that exist but are not offered to crawlers (§9.4: reserved, unlinked). */
export const SITEMAP_EXCLUDE = ['/404', '/account']

function normalise(pathname) {
  if (typeof pathname !== 'string' || !pathname.startsWith('/')) {
    throw new Error(`absoluteUrl() takes a root-relative path, got: ${String(pathname)}`)
  }
  // Clean URLs: no trailing slash anywhere but the root (§10.3 item 2).
  if (pathname.length > 1 && pathname.endsWith('/')) return pathname.slice(0, -1)
  return pathname
}

/** `/pricing` -> `{origin}/pricing`. The only way to build an absolute URL. */
export function absoluteUrl(pathname) {
  return `${origin}${normalise(pathname)}`
}

/** The canonical link for a page, and the value og:url takes. */
export function canonicalUrl(pathname) {
  return absoluteUrl(pathname)
}

/** The feed's own address, for the feed and for `<link rel="alternate">`. */
export function feedUrl() {
  return absoluteUrl(FEED_PATH)
}

/**
 * Where the one-line installer is served: `get.` on the site's own host. The
 * command a visitor copies is built from this, so it follows the origin.
 */
export const installOrigin = `https://get.${new URL(origin).hostname}`

export { origin }
