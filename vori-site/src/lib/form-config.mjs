import config from '../../forms.json' with { type: 'json' }

export const formConfig = config
export const apiBaseUrl = (process.env.VORI_SITE_API_BASE_URL ?? '').trim()

export function resolveApiEndpoint(path, base = apiBaseUrl) {
  if (!path.startsWith('/')) throw new Error(`Form endpoint must be root-relative: ${path}`)
  if (!base) return path
  let origin
  try { origin = new URL(base) } catch { throw new Error('VORI_SITE_API_BASE_URL must be an absolute URL') }
  if (!['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password || origin.search || origin.hash) {
    throw new Error('VORI_SITE_API_BASE_URL must be an HTTP(S) base URL without credentials, query or fragment')
  }
  return new URL(path, origin).href
}

export const enquiriesEndpoint = resolveApiEndpoint(config.endpoint)

// The desktop download page's optional email field (InstallEmail.astro). Off
// until the privacy notice describes keeping the address; VORI_SITE_INSTALL_EMAIL=1
// turns it on for a local build or the dev server, to check it before then.
export const installEmailEnabled = (process.env.VORI_SITE_INSTALL_EMAIL ?? '').trim() === '1' || config.installEmail === true
