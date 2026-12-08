/**
 * The release manifest: the one source of every version string, installer URL,
 * checksum, size, minimum OS, release date, hardware label and notes pointer
 * on the site (§10.2, task 1.10).
 *
 * Two rules govern this file and neither bends:
 *
 *  1. A lookup that fails to resolve REFUSES rather than defaulting wider —
 *     decision 0035. A missing field names itself and fails the build. The
 *     build never types a hardware label of its own when the manifest's is
 *     absent (gate row W10).
 *  2. An unreachable manifest fails the build, so the previous deploy stays
 *     up. Serving never depends on the bucket (NFR-4).
 *
 * Until updates-and-distribution publishes a manifest (gate row W9) the source
 * is the checked-in fixture, which is why the download section and the release
 * page are buildable today.
 */

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { manifestUrl } from './entity.mjs'

export class ManifestError extends Error {}

const FIXTURE = fileURLToPath(new URL('../../fixtures/manifest.json', import.meta.url))

/** The five entries §3.10 renders, at equal weight. An id outside this set is refused. */
export const PLATFORMS = ['mac', 'windows', 'windows-arm64', 'linux', 'iphone', 'android']

/** Required of every version. */
const VERSION_FIELDS = ['version', 'released', 'notes']

/** Required of every platform entry of every version. */
const PLATFORM_FIELDS = ['url', 'sha256', 'size_bytes', 'min_os', 'hardware']

/**
 * Where the manifest comes from, in order: an explicit override (the build
 * passes the copy it already fetched), `manifest_url` in entity.json, then the
 * fixture.
 */
export function manifestSource() {
  const override = process.env.VORI_SITE_MANIFEST
  if (override && override.trim()) return override.trim()
  if (manifestUrl) return manifestUrl
  return FIXTURE
}

/** True when the build is reading the fixture rather than a published manifest. */
export function isFixture(source = manifestSource()) {
  return source === FIXTURE
}

async function readSource(source) {
  if (/^https?:\/\//.test(source)) {
    let response
    try {
      response = await fetch(source)
    } catch (cause) {
      throw new ManifestError(
        `manifest: ${source} is unreachable (${cause.message}). The build fails so the previous deploy stays up.`,
      )
    }
    if (!response.ok) {
      throw new ManifestError(
        `manifest: ${source} answered ${response.status}. The build fails so the previous deploy stays up.`,
      )
    }
    return await response.text()
  }
  try {
    return readFileSync(source, 'utf8')
  } catch (cause) {
    throw new ManifestError(`manifest: ${source} cannot be read (${cause.message}).`)
  }
}

function refuse(where, field) {
  throw new ManifestError(
    `manifest: ${where}.${field} is missing. The build refuses rather than substituting a default (decision 0035).`,
  )
}

function present(value) {
  if (value === null || value === undefined) return false
  if (typeof value === 'string') return value.trim() !== ''
  if (typeof value === 'number') return Number.isFinite(value)
  return true
}

/** The published app manifest's OS-ARCH keys: which family each is, and what the page calls it. */
const APP_PLATFORMS = {
  'darwin-aarch64': { family: 'mac', label: 'Mac' },
  'windows-x86_64': { family: 'windows', label: 'Windows (x64)' },
  'windows-aarch64': { family: 'windows', label: 'Windows (Arm)' },
  'linux-x86_64': { family: 'linux', label: 'Linux (AppImage)' },
  'linux-x86_64-deb': { family: 'linux', label: 'Linux (.deb)' },
}

/**
 * The published app manifest (releases[], pub_date, nested installer, OS-ARCH
 * keys) read as the site's shape. Nothing is invented: `hardware` is not in
 * that manifest, so it stays absent and the page omits the row. Notes are the
 * manifest's own text, minus the in-app tour tags.
 */
function fromAppManifest(document, source) {
  const base = /^https?:\/\//.test(source) ? source : undefined
  const abs = (url) => (base ? new URL(url, base).href : url)
  return {
    ...document,
    versions: document.releases.map((release) => {
      const platforms = {}
      for (const [key, entry] of Object.entries(release.platforms ?? {})) {
        const known = APP_PLATFORMS[key]
        if (!known) {
          throw new ManifestError(`manifest: ${source} releases ${release.version} has platform ${key}, which this site does not know. The build refuses rather than guessing.`)
        }
        platforms[key] = {
          ...known,
          url: abs(entry.installer?.url),
          sha256: entry.installer?.sha256,
          size_bytes: entry.installer?.size,
          min_os: entry.min_os,
        }
      }
      return {
        version: release.version,
        released: String(release.pub_date ?? '').slice(0, 10),
        notes: String(release.notes ?? '').replace(/\s*<!--\s*tour:[^>]*-->/g, '').trim(),
        notesInline: true,
        platforms,
        unavailable: release.unavailable,
      }
    }),
  }
}

function validate(document, source) {
  if (document && Array.isArray(document.releases) && !document.versions) {
    document = fromAppManifest(document, source)
  }
  if (!document || typeof document !== 'object' || Array.isArray(document)) {
    throw new ManifestError(`manifest: ${source} is not an object.`)
  }
  const versions = document.versions
  if (!Array.isArray(versions)) {
    throw new ManifestError(`manifest: ${source} has no "versions" array.`)
  }

  versions.forEach((version, index) => {
    const where = `versions[${index}]`
    for (const field of VERSION_FIELDS) {
      if (!present(version?.[field])) refuse(where, field)
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(version.released)) {
      throw new ManifestError(
        `manifest: ${where}.released is not an ISO date (got ${JSON.stringify(version.released)}).`,
      )
    }
    const platforms = version.platforms
    if (!platforms || typeof platforms !== 'object') refuse(where, 'platforms')

    for (const [id, entry] of Object.entries(platforms)) {
      if (!PLATFORMS.includes(id) && !APP_PLATFORMS[id]) {
        throw new ManifestError(
          `manifest: ${where}.platforms.${id} is not a platform this site knows (${PLATFORMS.join(', ')}). ` +
            `The build refuses rather than guessing what it is.`,
        )
      }
      for (const field of PLATFORM_FIELDS) {
        if (field === 'hardware' && APP_PLATFORMS[id]) continue
        // The Linux publish carries no minimum OS; the chip omits the row rather than inventing one.
        if (field === 'min_os' && APP_PLATFORMS[id]?.family === 'linux') continue
        if (!present(entry?.[field])) refuse(`${where}.platforms.${id}`, field)
      }
      if (typeof entry.size_bytes !== 'number' || entry.size_bytes <= 0) {
        throw new ManifestError(
          `manifest: ${where}.platforms.${id}.size_bytes is not a positive number.`,
        )
      }
    }

    if (version.unavailable !== undefined) {
      const unavailable = version.unavailable
      if (typeof unavailable !== 'object' || unavailable === null || Array.isArray(unavailable)) {
        throw new ManifestError(`manifest: ${where}.unavailable is not an object.`)
      }
      for (const [id, reason] of Object.entries(unavailable)) {
        if (!PLATFORMS.includes(id) && !/^(darwin|windows|linux)-/.test(id)) {
          throw new ManifestError(
            `manifest: ${where}.unavailable.${id} is not a platform this site knows (${PLATFORMS.join(', ')}). ` +
              `The build refuses rather than guessing what it is.`,
          )
        }
        if (typeof reason !== 'string' || reason.trim() === '') {
          refuse(`${where}.unavailable`, id)
        }
      }
    }
  })

  return document
}

const cache = new Map()

/**
 * Reads, validates and caches the manifest. Every field the site needs is
 * checked here, so a page never has to ask whether a value is there.
 */
export async function loadManifest(source = manifestSource()) {
  if (!cache.has(source)) {
    const text = await readSource(source)
    let document
    try {
      document = JSON.parse(text)
    } catch (cause) {
      throw new ManifestError(`manifest: ${source} is not valid JSON (${cause.message}).`)
    }
    cache.set(source, validate(document, source))
  }
  return cache.get(source)
}

/** Every version, newest first. Empty is valid: no release has been published. */
export async function releases(source) {
  const document = await loadManifest(source)
  return [...document.versions].sort(compareVersionsDescending)
}

/** One version, or null. Null is an answer; a placeholder is not (§8, FR-38). */
export async function release(version, source) {
  const document = await loadManifest(source)
  return document.versions.find((candidate) => candidate.version === version) ?? null
}

/**
 * Every field for one platform of one version, with the version-level release
 * date and notes pointer inherited unless the platform states its own. Returns
 * null when that version has no build for that platform — the caller renders
 * nothing, never a placeholder (§8, FR-38).
 */
export async function platformRelease(version, platform, source) {
  if (!PLATFORMS.includes(platform) && !APP_PLATFORMS[platform]) {
    throw new ManifestError(`manifest: ${platform} is not a platform this site knows.`)
  }
  const entry = typeof version === 'string' ? await release(version, source) : version
  if (!entry) return null
  const build = entry.platforms[platform]
  if (!build) return null
  return {
    version: entry.version,
    platform,
    family: build.family ?? platform,
    label: build.label ?? platform,
    notesInline: entry.notesInline === true,
    url: build.url,
    sha256: build.sha256,
    sizeBytes: build.size_bytes,
    size: formatSize(build.size_bytes),
    minOs: build.min_os,
    hardware: build.hardware,
    released: build.released ?? entry.released,
    notes: build.notes ?? entry.notes,
  }
}

/** The newest version that has a build for this platform, or null. */
export async function latestFor(platform, source) {
  for (const version of await releases(source)) {
    const entry = await platformRelease(version, platform, source)
    if (entry) return entry
  }
  return null
}

/**
 * The reason the latest release states for a platform's absence (design
 * §3.2's `unavailable{}` map), or null when the latest release doesn't
 * mention it. Never inferred — a caller renders nothing rather than
 * inventing a sentence (decision 0035).
 */
export async function unavailableFor(platform, source) {
  if (!PLATFORMS.includes(platform)) {
    throw new ManifestError(`manifest: ${platform} is not a platform this site knows.`)
  }
  const [latest] = await releases(source)
  return latest?.unavailable?.[platform] ?? null
}

/** The `{size}` token, as a reader reads it. */
export function formatSize(bytes) {
  const mb = bytes / 1_000_000
  if (mb < 1000) return `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`
  return `${(mb / 1000).toFixed(1)} GB`
}

function compareVersionsDescending(a, b) {
  const parse = (value) => String(value).split(/[.-]/).map((part) => (/^\d+$/.test(part) ? Number(part) : part))
  const left = parse(a.version)
  const right = parse(b.version)
  for (let index = 0; index < Math.max(left.length, right.length); index += 1) {
    const l = left[index] ?? 0
    const r = right[index] ?? 0
    if (l === r) continue
    if (typeof l === 'number' && typeof r === 'number') return r - l
    return String(r).localeCompare(String(l))
  }
  return 0
}
