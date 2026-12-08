import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { isFixture, releases, manifestSource } from './manifest.mjs'

export async function publishedReleases() {
  if (import.meta.env?.DEV && process.env.VORI_RELEASE_PREVIEW === '1') {
    return (await import('../../fixtures/release-preview.mjs')).default
  }
  if (isFixture() || process.env.VORI_SITE_FIXTURE === '1') return []
  return releases()
}

export async function releaseNotes(entry) {
  if (import.meta.env?.DEV && process.env.VORI_RELEASE_PREVIEW === '1' && entry.designFixture) return entry.previewNotes
  if (entry.notesInline) return entry.notes
  const source = process.env.VORI_SITE_MANIFEST_ORIGIN || manifestSource()
  if (/^https?:/.test(source) || /^https?:/.test(entry.notes)) {
    const response = await fetch(new URL(entry.notes, source))
    if (!response.ok) throw new Error(`Release notes unavailable for ${entry.version}`)
    return response.text()
  }
  return readFile(path.resolve(path.dirname(source), entry.notes), 'utf8')
}

// Notes are text, not executable HTML. Support headings, paragraphs and bullets.
export function notesHtml(text) {
  const escape = value => value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  // The release command's bookkeeping comments never reach a reader; **bold** is the one inline mark notes use.
  const inline = value => escape(value.replace(/<!--[\s\S]*?-->/g, '').trim()).replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  return text.split(/\n\n+/).map(block => {
    if (/^#{1,6} /.test(block)) return `<h3 class="t-feature">${inline(block.replace(/^#{1,6} /, ''))}</h3>`
    if (/^- /.test(block)) return `<ul>${block.replace(/\n +/g, ' ').split('\n').filter(line => line.trim()).map(line => `<li>${inline(line.replace(/^- /, ''))}</li>`).join('')}</ul>`
    return `<p>${inline(block)}</p>`
  }).join('')
}
