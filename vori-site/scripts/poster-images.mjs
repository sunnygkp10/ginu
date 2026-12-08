/**
 * Builds the product film's poster images and the home hero's phone screenshot.
 *
 *   node scripts/poster-images.mjs              every image
 *   node scripts/poster-images.mjs hero-phone   only the named ones
 *
 * Reads src/assets/video/product-desktop.png (1440x800) and product-phone.png
 * (390x600) and writes AVIF and WebP ladders to src/assets/hero-built/, where
 * the build hashes them. The PNG itself stays the <img> fallback. These are
 * screenshots with small text, so they use the higher UI quality settings.
 * `sharp` is needed only here; set SHARP_PATH if it is not resolvable.
 */
import { createRequire } from 'node:module'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { AVIF_UI, WEBP_UI } from './lib/photo-encode.mjs'

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..')
const require = createRequire(import.meta.url)
const sharp = require(process.env.SHARP_PATH ?? 'sharp')
const out = path.join(root, 'src/assets/hero-built')

// The phone frame is shown at most 390 px wide and the source is 390, so it ships at 1x only.
const POSTERS = [
  { name: 'poster-desktop', input: 'src/assets/video/product-desktop.png', widths: [720, 1080, 1440] },
  { name: 'poster-phone', input: 'src/assets/video/product-phone.png', widths: [390] },
  // The hero phone is drawn at most ~300 px wide; the source is a 3x capture (1170x2532).
  { name: 'hero-phone', input: 'src/assets/video/hero-phone-light.png', widths: [300, 600, 900] },
]
const only = process.argv.slice(2)
for (const { name, input, widths } of POSTERS.filter(p => !only.length || only.includes(p.name))) {
  for (const w of widths) {
    await sharp(path.join(root, input)).resize({ width: w }).avif(AVIF_UI).toFile(path.join(out, `${name}-${w}.avif`))
    await sharp(path.join(root, input)).resize({ width: w }).webp(WEBP_UI).toFile(path.join(out, `${name}-${w}.webp`))
  }
}
console.log('film posters -> src/assets/hero-built/')
