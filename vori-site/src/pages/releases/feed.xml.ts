import { publishedReleases, releaseNotes } from '../../lib/published-releases.mjs'
import { entity } from '../../lib/entity.mjs'
import { absoluteUrl } from '../../lib/urls.mjs'
export async function GET() {
  const escape = (text: string) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
  const releases = await publishedReleases()
  const entries = await Promise.all(releases.map(async entry => {
    const url = escape(absoluteUrl(`/releases/${entry.version}`))
    return `<entry><title>Ginu ${escape(entry.version)}</title><id>${url}</id><link href="${url}"/><updated>${entry.released}T00:00:00Z</updated><content type="text">${escape(await releaseNotes(entry))}</content></entry>`
  }))
  const updated = releases.length ? `${releases[0].released}T00:00:00Z` : new Date().toISOString()
  return new Response(`<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Ginu releases</title><author><name>${escape(entity.name)}</name></author><id>${escape(absoluteUrl('/releases'))}</id><link href="${escape(absoluteUrl('/releases/feed.xml'))}" rel="self"/><updated>${updated}</updated>${entries.join('')}</feed>`, { headers:{'Content-Type':'application/atom+xml'} })
}
