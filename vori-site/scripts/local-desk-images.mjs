/**
 * Builds the memory section's (.local-story) own background photo, kept apart
 * from the hero carousel so the carousel's desk photo and this one never mix.
 *
 *   node scripts/local-desk-images.mjs
 *
 * Reads src/assets/local/local-desk-wide.png (2560x1440), extends it left for the wide frame, crops a portrait
 * version that keeps the whole head clear, and writes AVIF and WebP ladders
 * with the same widths and quality as scripts/hero-images.mjs to src/assets/hero-built/ (the build hashes them).
 * `sharp` is needed only here; set SHARP_PATH if it is not resolvable.
 */
import { createRequire } from 'node:module'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { AVIF, JPEG, WEBP } from './lib/photo-encode.mjs'

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..')
const require = createRequire(import.meta.url)
const sharp = require(process.env.SHARP_PATH ?? 'sharp')

const src = path.join(root, 'src/assets/local/local-desk-wide.png')
const out = path.join(root, 'src/assets/hero-built')
// Portrait crop of the 2560x1440 source: full height, 1240 wide, centred a little right of the face.
const PORTRAIT = { left: 700, top: 0, width: 1240, height: 1440 }
// The wide frame is the source with its left EXTEND px mirrored on, so the man
// lands in the right third and the headline sits over empty wall instead of
// over the user.
const EXTEND = 900
const LADDERS = { wide: [960, 1440, 1920, 2560], portrait: [480, 720, 1000, 1206] }

const mirror = await sharp(src).extract({ left: 0, top: 0, width: EXTEND, height: 1440 }).flop().png().toBuffer()
const wide = sharp({ create: { width: 2560 + EXTEND, height: 1440, channels: 3, background: '#080a09' } })
  .composite([{ input: mirror, left: 0, top: 0 }, { input: src, left: EXTEND, top: 0 }])
for (const [kind, input] of [['wide', wide], ['portrait', sharp(src).extract(PORTRAIT)]]) {
  const buf = await input.png().toBuffer()
  for (const w of LADDERS[kind]) {
    await sharp(buf).resize({ width: w }).avif(AVIF).toFile(path.join(out, `local-desk-${kind}-${w}.avif`))
    await sharp(buf).resize({ width: w }).webp(WEBP).toFile(path.join(out, `local-desk-${kind}-${w}.webp`))
    if (w === (kind === 'wide' ? 1920 : 1000)) await sharp(buf).resize({ width: w }).jpeg(JPEG).toFile(path.join(out, `local-desk-${kind}-${w}.jpg`))
  }
}
console.log('local desk images -> src/assets/hero-built/')
