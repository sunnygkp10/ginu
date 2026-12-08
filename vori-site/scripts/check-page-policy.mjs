import siteLinks from '../site-links.json' with { type: 'json' }
import { enquiriesEndpoint } from '../src/lib/form-config.mjs'
import { htmlFiles } from './lib/scan.mjs'

export const NAME = 'page-policy'
const forbiddenWords = /\b(enterprise|teams|seats|SSO|contact us|documentation)\b/i
const accountControl = /\b(sign[ -]?in|log[ -]?in|accounts?|subscribe|newsletter)\b/i

export function run({ outDir }) {
  const violations = []
  for (const file of htmlFiles(outDir)) {
    const add = message => violations.push({ rel: file.rel, line: 1, message, text: '' })
    const html = file.text.replace(/<!--[\s\S]*?-->/g, '')
    const words = html.replace(/<(script|style)\b[\s\S]*?<\/\1>/gi, '').replace(/<[^>]*>/g, ' ')
    if (forbiddenWords.test(words)) add('a prohibited site-wide word appears')
    for (const match of html.matchAll(/<(a|button|summary)\b[^>]*>[\s\S]*?<\/\1>/gi)) {
      if (accountControl.test(match[0])) add('an account, sign-in or subscription control appears')
    }
    if (/<input\b[^>]*type=["']email["']/i.test(html)) {
      const authorised = ['contact/index.html', 'download/index.html'].includes(file.rel)
      const forms = [...html.matchAll(/<form\b([^>]*)>/gi)]
      if (!authorised || forms.length !== 1 || !forms[0][1].includes(`action="${enquiriesEndpoint}"`) || !/method="post"/i.test(forms[0][1])) add('email capture must use the configured first-party form on Contact or Download')
    }
    for (const match of html.matchAll(/\b(href|src)=["'](https?:\/\/(?:www\.)?(?:github\.com|gitlab\.com|facebook\.com|instagram\.com|linkedin\.com|twitter\.com|x\.com|youtube\.com|tiktok\.com)\b[^"']*)["']/gi)) {
      if (match[1] !== 'href' || !siteLinks.social.some(link => link.url === match[2])) add('an unconfigured repository or social link appears')
    }
    if (/\b(?:Whisper|Kokoro|Silero|MLX)\b/i.test(words)) add('a proprietary speech-model identity appears in public copy')
    if (/\b(?:id|class|aria-label)=["'][^"']*(?:chat-widget|intercom|crisp-client|account-menu)[^"']*["']/i.test(html)) add('a chat widget or account menu appears')
  }
  return { name: NAME, violations, stale: [] }
}
