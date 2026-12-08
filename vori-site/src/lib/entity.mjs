/**
 * The provider tokens and the origin token, resolved once from `entity.json`.
 *
 * Design §9.3 and §10.7 rule 1. Nothing in this package may type a host, a
 * provider name or a postal address; it comes from here or it does not render.
 *
 * Resolution rules, enforced below and tested in `test/entity.test.mjs`:
 *
 *   origin, apex_origin, entity_name  unresolved -> the build FAILS
 *   entity_status                     empty      -> the brackets go with it
 *   support_email                     unresolved -> its segment is omitted
 *   registered_address                unresolved -> the whole line is omitted
 *   company_number / vat_number       unresolved -> the whole line is omitted
 *
 * Never a blank, never a dash, never "TBC".
 */

// Import the token file so Astro also tracks edits during local preview.
import raw from '../../entity.json' with { type: 'json' }

export class TokenError extends Error {}

/** A token resolves only if it is a non-empty, non-whitespace string. */
export function resolveIn(source, name) {
  const value = source[name]
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed === '' ? null : trimmed
}

/** A token the build cannot continue without. */
export function requireIn(source, name) {
  const value = resolveIn(source, name)
  if (value === null) {
    throw new TokenError(
      `entity.json: {${name}} does not resolve, and the build cannot continue without it. ` +
        `Set it in entity.json; do not type it into src/.`,
    )
  }
  return value
}

/** A required token that must be a bare origin. */
export function requireOriginIn(source, name) {
  const value = requireIn(source, name)
  let parsed
  try {
    parsed = new URL(value)
  } catch {
    throw new TokenError(`entity.json: {${name}} is not an absolute URL: ${value}`)
  }
  if (parsed.pathname !== '/' || parsed.search || parsed.hash) {
    throw new TokenError(`entity.json: {${name}} must be a bare origin, with no path: ${value}`)
  }
  return parsed.origin
}

const resolve = (name) => resolveIn(raw, name)

/** Which of the two outputs this process is building (see astro.config.mjs). */
export const target = process.env.VORI_SITE_TARGET === 'apex' ? 'apex' : 'site'

const siteOrigin = requireOriginIn(raw, 'origin')

/** The apex origin. Constant: it is where the product lives, promoted or not. */
export const apexOrigin = requireOriginIn(raw, 'apex_origin')

/**
 * The origin this output is served from. The holding page is always served at
 * the apex, whatever host the site itself is on today (§9.5).
 */
export const origin = target === 'apex' ? apexOrigin : siteOrigin

/**
 * An output is indexable only when it is served from the apex. The beta host
 * carries the noindex header, the meta tag and a disallow-all robots.txt, and
 * all three fall away when {origin} is flipped — nothing is hand-edited
 * (§10.7 rule 2).
 */
export const isIndexable = origin === apexOrigin

/** The provider tokens, resolved out of any source object. */
export function providerFrom(source) {
  return {
    name: requireIn(source, 'entity_name'),
    status: resolveIn(source, 'entity_status'),
    address: resolveIn(source, 'registered_address'),
    supportEmail: resolveIn(source, 'support_email'),
    companyNumber: resolveIn(source, 'company_number'),
    registeredIn: resolveIn(source, 'registered_in'),
    vatNumber: resolveIn(source, 'vat_number'),
  }
}

export const entity = providerFrom(raw)

export const manifestUrl = resolve('manifest_url')

/** A token, or null. Callers decide what an absent token means for them. */
export function token(name) {
  return resolve(name)
}

/**
 * A token a surface cannot honestly render without. Refuses rather than
 * defaulting wider — decision 0035.
 */
export function requireToken(name, because) {
  const value = resolve(name)
  if (value === null) {
    throw new TokenError(`entity.json: {${name}} does not resolve, and ${because}.`)
  }
  return value
}

/**
 * The provider block, as the lines that actually have something to say. A
 * caller renders one element per line and nothing for the lines that are not
 * there — a layout that structurally needs the address line is the wrong
 * layout (§9.3, S-3 addendum).
 */
export function providerLinesFrom(provider) {
  const lines = []

  const named = provider.status ? `${provider.name} (${provider.status})` : provider.name
  lines.push(provider.supportEmail ? `${named} · ${provider.supportEmail}` : named)

  if (provider.address) lines.push(provider.address)

  const registration = []
  if (provider.companyNumber) {
    registration.push(
      provider.registeredIn
        ? `Company number ${provider.companyNumber}, registered in ${provider.registeredIn}`
        : `Company number ${provider.companyNumber}`,
    )
  }
  if (provider.vatNumber) registration.push(`VAT number ${provider.vatNumber}`)
  if (registration.length) lines.push(registration.join(' · '))

  return lines
}

export function providerLines() {
  return providerLinesFrom(entity)
}
