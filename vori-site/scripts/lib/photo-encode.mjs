/**
 * The one set of encoder settings for every photo on the site, so the hero
 * ladder, the memory-section photo and the film poster cannot drift apart.
 *
 * AVIF and WebP are the served formats; JPEG is the last-resort <img> fallback.
 * Chroma is kept at full resolution (AVIF/JPEG 4:4:4, WebP smart subsampling)
 * because 4:2:0 smears colour on skin and on slow dark gradients, which is
 * exactly what these photos are made of. Compare quality by eye before
 * lowering anything here.
 */
export const AVIF = { quality: 64, effort: 5, chromaSubsampling: '4:4:4' }
export const WEBP = { quality: 84, effort: 5, smartSubsample: true }
export const JPEG = { quality: 82, mozjpeg: true, chromaSubsampling: '4:4:4' }
// The hero carousel's photographs are the first thing a visitor sees, full width and at 2x on a retina
// screen, so they are encoded above the site default, always from the lossless PNG master where one exists.
export const AVIF_HERO = { quality: 80, effort: 5, chromaSubsampling: '4:4:4' }
export const WEBP_HERO = { quality: 85, effort: 5, smartSubsample: true }
export const JPEG_HERO = { quality: 85, mozjpeg: true, chromaSubsampling: '4:4:4' }
// Screenshots hold text and hairlines; they get a higher floor than photographs.
export const AVIF_UI = { quality: 72, effort: 5, chromaSubsampling: '4:4:4' }
export const WEBP_UI = { quality: 90, effort: 5, smartSubsample: true }
