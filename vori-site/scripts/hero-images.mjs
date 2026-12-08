/**
 * Builds the home page's responsive photographs.
 *
 *   node scripts/hero-images.mjs
 *
 * Reads src/assets/hero/<name>-wide.* and <name>-portrait.* (full-size
 * sources; a lossless PNG master where there is one, since a lossy source gets compressed twice), writes AVIF and WebP width ladders to src/assets/hero-built/, and writes
 * src/assets/hero/manifest.json describing them; each photo also gets a
 * 48px blurred placeholder, <name>-tiny.webp. Swapping a photo = replace its two source files, run this, commit.
 * `sharp` is needed only here, not in the site build, so the site keeps zero
 * image dependencies; set SHARP_PATH to a sharp install if it is not resolvable.
 */
import { readdirSync, mkdirSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { AVIF_HERO, JPEG_HERO, WEBP_HERO } from './lib/photo-encode.mjs'

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..')
const require = createRequire(import.meta.url)
const sharp = require(process.env.SHARP_PATH ?? 'sharp')

const LADDERS = { wide: [960, 1440, 1920, 2560], portrait: [480, 720, 1000, 1206] }
const sourceDir = path.join(root, 'src/assets/hero')
const outDir = path.join(root, 'src/assets/hero-built')
mkdirSync(outDir, { recursive: true })

const manifest = {}
for (const file of readdirSync(sourceDir).filter(f => /-(wide|portrait)\.(png|webp|jpe?g)$/.test(f)).sort()) {
  const [, name, kind] = file.match(/^(.+)-(wide|portrait)\./)
  const input = path.join(sourceDir, file)
  const meta = await sharp(input).metadata()
  const entry = (manifest[name] ??= {})
  entry[kind] = { width: meta.width, height: meta.height, widths: [] }
  for (const w of LADDERS[kind].filter(w => w <= meta.width)) {
    entry[kind].widths.push(w)
    await sharp(input).resize({ width: w }).avif(AVIF_HERO).toFile(path.join(outDir, `${name}-${kind}-${w}.avif`))
    await sharp(input).resize({ width: w }).webp(WEBP_HERO).toFile(path.join(outDir, `${name}-${kind}-${w}.webp`))
  }
  if (kind === 'wide') {
    // The <img> fallback, for a browser that takes neither AVIF nor WebP.
    await sharp(input).resize({ width: 1920 }).jpeg(JPEG_HERO).toFile(path.join(outDir, `${name}-wide-1920.jpg`))
    await sharp(input).resize({ width: 48 }).webp({ quality: 40 }).toFile(path.join(outDir, `${name}-tiny.webp`))
  }
}
writeFileSync(path.join(sourceDir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n')
console.log(`hero images: ${Object.keys(manifest).length} photos -> src/assets/hero-built/`)
