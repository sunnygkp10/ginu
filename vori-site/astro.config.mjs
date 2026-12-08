// @ts-check
import { defineConfig } from 'astro/config'

import { origin, target } from './src/lib/entity.mjs'

/*
 * One source, two outputs (§10.1, task 1.11):
 *
 *   VORI_SITE_TARGET unset  -> src/      -> dist/       the site, at {origin}
 *   VORI_SITE_TARGET=apex   -> src-apex/ -> dist-apex/  the holding page, at the apex
 *
 * `node scripts/build.mjs` runs both, in that order, and checks the result.
 * Running `astro build` by hand builds the site only.
 */
const apex = target === 'apex'

export default defineConfig({
  site: origin,
  srcDir: apex ? './src-apex' : './src',
  outDir: apex ? './dist-apex' : './dist',
  publicDir: apex ? './public-apex' : './public',
  trailingSlash: 'never',
  devToolbar: { enabled: false },
  // Hover, not viewport: this site's pages (guide, releases) carry many links
  // on one page, and 'viewport' would fetch every one of them the moment it
  // scrolls into view, spending CloudFront requests and bandwidth on pages
  // nobody asked for. 'hover' only warms the one link a mouse is actually
  // headed for, and still degrades to a plain navigation with JS off.
  // prefetchAll applies that to every link on the page without hand-marking
  // each `<a>` with data-astro-prefetch. The apex holding page has nothing
  // to prefetch, so it stays off there.
  prefetch: apex ? false : { defaultStrategy: 'hover', prefetchAll: true },
  // The serving CSP permits same-origin files, not inline executable code.
  vite: { build: { assetsInlineLimit: 0 } },
  build: {
    // Clean URLs: dist/{page}/index.html (§10.3 item 2, task 1.2).
    format: 'directory',
    // Hashed assets under dist/_assets/ (task 1.2). 'never' keeps the CSS in a
    // cacheable file rather than inlining it into every page.
    assets: '_assets',
    inlineStylesheets: 'never',
  },
})
