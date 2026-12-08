/**
 * The build contract, proved against what the build actually produces.
 *
 * Everything in this file runs the real build, so it all lives in one file:
 * node's test runner runs files in parallel and tests within a file in order,
 * and two builds writing dist/ at once would prove nothing.
 *
 * Tasks 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.10 and 1.11.
 */

import assert from 'node:assert/strict'
import { existsSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import test, { before } from 'node:test'
import { inline } from '../src/lib/copy.mjs'
import { journey } from '../src/content/pipeline.mjs'

import { htmlFiles, textFiles } from '../scripts/lib/scan.mjs'
import { PACKAGE_ROOT, run } from './helpers.mjs'

const DIST = path.join(PACKAGE_ROOT, 'dist')
const APEX = path.join(PACKAGE_ROOT, 'dist-apex')
const ENTITY_FILE = path.join(PACKAGE_ROOT, 'entity.json')
const BUILD = ['scripts/build.mjs']

/** The file is restored byte for byte, so a test never reformats it. */
const ENTITY_TEXT = readFileSync(ENTITY_FILE, 'utf8')
const entity = JSON.parse(ENTITY_TEXT)
const restoreEntity = () => writeFileSync(ENTITY_FILE, ENTITY_TEXT)

function build() {
  const result = run(BUILD)
  assert.equal(result.status, 0, `the build failed:\n${result.output}`)
  return result
}

function pages(outDir) {
  return htmlFiles(outDir).map((file) => ({
    rel: file.rel.split(path.sep).join('/'),
    html: file.text,
  }))
}

before(() => {
  rmSync(DIST, { recursive: true, force: true })
  rmSync(APEX, { recursive: true, force: true })
  build()
})

test('the build produces the clean-URL layout the serving contract expects', () => {
  assert.ok(existsSync(path.join(DIST, 'index.html')))
  assert.ok(existsSync(path.join(DIST, '404.html')))
  assert.ok(existsSync(path.join(DIST, 'guide', 'index.html')))
  for (const page of pages(DIST)) {
    assert.ok(
      page.rel === 'index.html' || page.rel === '404.html' || page.rel.endsWith('/index.html'),
      `${page.rel} is not a clean URL`,
    )
  }
  const assets = readdirSync(path.join(DIST, '_assets'))
  assert.ok(assets.length > 0)
  for (const asset of assets) assert.match(asset, /\.[A-Za-z0-9_-]{8,}\.[a-z0-9]+$/)
})

test('each site route shares its menu module and the prefetch runtime; the separate apex remains script-free', () => {
  for (const page of [...pages(DIST).map(p => ({ ...p, target: 'site' })), ...pages(APEX)]) {
    const tags = [...page.html.matchAll(/<script\b[^>]*>/gi)].filter(
      (match) => !/application\/ld\+json/i.test(match[0]),
    )
    assert.equal(tags.length, page.target === 'site' ? 2 : 0, `${page.rel} ships an unexpected script`)
    for (const tag of tags) assert.match(tag[0], /src="\/_assets\//, 'the serving CSP requires an external script')
    assert.doesNotMatch(page.html, /\sstyle="/, 'the serving CSP forbids inline style attributes')
    // Disclosures progressively enhance native details; motion is checked in verify-design.mjs.
  }
})

test('indexing follows the origin: the apex host is indexable, any other host is noindex three ways', () => {
  const robots = readFileSync(path.join(DIST, 'robots.txt'), 'utf8')
  if (entity.origin === entity.apex_origin) {
    // Production (ginu.ai): crawlable, with a sitemap and none of the noindex signals.
    for (const page of pages(DIST)) assert.doesNotMatch(page.html, /name="robots"/, page.rel)
    assert.match(robots, /Allow: \//)
    assert.doesNotMatch(robots, /Disallow: \/$/m)
    assert.match(robots, new RegExp(`Sitemap: ${entity.origin}/sitemap\\.xml`))
    const headers = path.join(DIST, '_headers')
    assert.ok(!existsSync(headers) || !/X-Robots-Tag/.test(readFileSync(headers, 'utf8')))
    const sitemap = readFileSync(path.join(DIST, 'sitemap.xml'), 'utf8')
    assert.match(sitemap, new RegExp(`<loc>${entity.origin}/</loc>`))
  } else {
    // A separate beta host must never be indexed.
    for (const page of pages(DIST)) {
      assert.match(page.html, /<meta name="robots" content="noindex, nofollow">/, page.rel)
    }
    assert.match(robots, /^User-agent: \*\nDisallow: \/$/m)
    assert.match(readFileSync(path.join(DIST, '_headers'), 'utf8'), /X-Robots-Tag: noindex, nofollow/)
    assert.ok(!existsSync(path.join(DIST, 'sitemap.xml')), 'a noindex build has no sitemap')
  }
})

test('a non-apex host is noindex three ways even while entity.json serves the apex', () => {
  try {
    writeFileSync(ENTITY_FILE, JSON.stringify({ ...entity, origin: 'https://staging.ginu.ai' }, null, 2))
    build()
    for (const page of pages(DIST)) {
      assert.match(page.html, /<meta name="robots" content="noindex, nofollow">/, page.rel)
    }
    assert.match(readFileSync(path.join(DIST, 'robots.txt'), 'utf8'), /^User-agent: \*\nDisallow: \/$/m)
    assert.match(readFileSync(path.join(DIST, '_headers'), 'utf8'), /X-Robots-Tag: noindex, nofollow/)
    assert.ok(!existsSync(path.join(DIST, 'sitemap.xml')), 'a noindex build has no sitemap')
  } finally {
    restoreEntity()
    build()
  }
})

test('every absolute URL comes out of {origin}', () => {
  const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
  assert.match(home, new RegExp(`<link rel="canonical" href="${entity.origin}/"`))
  assert.match(home, new RegExp(`<meta property="og:url" content="${entity.origin}/"`))
  assert.match(home, new RegExp(`href="${entity.origin}/releases/feed\\.xml"`))
})

test('a fixture build links no trust anchor, because the release command publishes the key, not the site', () => {
  const releases = readFileSync(path.join(DIST, 'releases', 'index.html'), 'utf8')
  assert.match(releases, /Nothing published yet/)
  assert.doesNotMatch(releases, /vori-update\.pub/, 'nothing is published at that path until a release runs')
})

test('the holding page is the other output, and it is indexable', () => {
  const apexPages = pages(APEX)
  assert.equal(apexPages.length, 1)
  assert.equal(apexPages[0].rel, 'index.html')
  assert.doesNotMatch(apexPages[0].html, /name="robots"/)
  assert.match(apexPages[0].html, new RegExp(`<link rel="canonical" href="${entity.apex_origin}/"`))
  assert.ok(!existsSync(path.join(APEX, '_headers')))
  assert.match(readFileSync(path.join(APEX, 'robots.txt'), 'utf8'), /Allow: \//)
  const sitemap = readFileSync(path.join(APEX, 'sitemap.xml'), 'utf8')
  assert.equal([...sitemap.matchAll(/<loc>/g)].length, 1)
  assert.match(sitemap, new RegExp(`<loc>${entity.apex_origin}/</loc>`))
})

test('the two outputs share no page', () => {
  const site = new Set(pages(DIST).map((page) => page.rel))
  for (const page of pages(APEX)) {
    if (page.rel === 'index.html') continue
    assert.ok(!site.has(page.rel), `${page.rel} is in both outputs`)
  }
  assert.notEqual(
    readFileSync(path.join(DIST, 'index.html'), 'utf8'),
    readFileSync(path.join(APEX, 'index.html'), 'utf8'),
  )
})

test('the reviewer’s grep finds nothing under src/', () => {
  const hosts = [new URL(entity.origin).hostname, new URL(entity.apex_origin).hostname]
  for (const file of textFiles(['src', 'src-apex'])) {
    file.lines.forEach((line, index) => {
      for (const host of hosts) {
        assert.ok(!line.includes(host), `${file.rel}:${index + 1} writes a host into the source`)
      }
    })
  }
})

test('flipping {origin} to the apex moves every URL and drops the noindex, with nothing else edited', () => {
  const before = textFiles(['src', 'src-apex']).map((file) => file.lines.join('\n'))
  try {
    writeFileSync(ENTITY_FILE, JSON.stringify({ ...entity, origin: entity.apex_origin }, null, 2))
    build()

    const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
    assert.match(home, new RegExp(`<link rel="canonical" href="${entity.apex_origin}/"`))
    assert.doesNotMatch(home, /name="robots"/)
    assert.ok(!existsSync(path.join(DIST, '_headers')))
    assert.match(readFileSync(path.join(DIST, 'robots.txt'), 'utf8'), /Allow: \//)
    assert.ok(existsSync(path.join(DIST, 'sitemap.xml')))
    assert.match(readFileSync(path.join(DIST, 'sitemap.xml'), 'utf8'), /<loc>https:/)

    assert.deepEqual(
      textFiles(['src', 'src-apex']).map((file) => file.lines.join('\n')),
      before,
      'the flip edited something under src/',
    )
  } finally {
    restoreEntity()
    build()
  }
})

test('a planted host literal fails the build, not just the reviewer', () => {
  const planted = path.join(PACKAGE_ROOT, 'src/pages/planted-by-a-test.astro')
  try {
    writeFileSync(planted, `<a href="${entity.origin}/pricing">Pricing</a>\n`)
    const result = run([...BUILD, '--lint-only'])
    assert.equal(result.status, 1)
    assert.match(result.output, /FAIL {2}host-literal/)
    assert.match(result.output, /planted-by-a-test\.astro:1/)
  } finally {
    rmSync(planted, { force: true })
  }
})

test('a planted version string, address and font size each fail the build', () => {
  const planted = path.join(PACKAGE_ROOT, 'src/pages/planted-by-a-test.astro')
  try {
    writeFileSync(
      planted,
      '<p>Version 0.4.1, from 1 Example Street</p>\n<style>h1 { font-size: 13px; }</style>\n',
    )
    const result = run([...BUILD, '--lint-only'])
    assert.equal(result.status, 1)
    assert.match(result.output, /FAIL {2}source-hygiene/)
    assert.match(result.output, /FAIL {2}font-size/)
  } finally {
    rmSync(planted, { force: true })
  }
})

test('an unresolved {entity_name} fails the build before anything is written', () => {
  try {
    writeFileSync(ENTITY_FILE, JSON.stringify({ ...entity, entity_name: '' }, null, 2))
    const result = run(BUILD)
    assert.equal(result.status, 1)
    assert.match(result.output, /\{entity_name\} does not resolve/)
  } finally {
    restoreEntity()
  }
})

test('an unreachable manifest fails the build', () => {
  const result = run(BUILD, { env: { ...process.env, VORI_SITE_MANIFEST: 'http://127.0.0.1:1/m.json' } })
  assert.equal(result.status, 1)
  assert.match(result.output, /unreachable/)
  assert.match(result.output, /previous deploy stays up/)
})

test('the build leaves both outputs in place', () => {
  build()
  assert.ok(existsSync(path.join(DIST, 'index.html')))
  assert.ok(existsSync(path.join(APEX, 'index.html')))
})

test('every site route uses the same shell, signature and footer destinations', () => {
  const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
  const footer = home.match(/<footer[\s\S]*?<\/footer>/)[0]
  for (const page of pages(DIST)) {
    assert.match(page.html, /aria-label="Ginu — home"/)
    assert.match(page.html, /href="\/download"/)
    assert.match(page.html, /href="\/contact"/)
    assert.equal((page.html.match(/class="site-header"/g) ?? []).length, 1)
    assert.equal(page.html.match(/<footer[\s\S]*?<\/footer>/)[0], footer)
    assert.doesNotMatch(page.html, /Whisper|Kokoro|Silero|MLX|Sonnet|Haiku|Opus|gpt-[0-9]/i)
  }
  assert.doesNotMatch(footer, /Draft|registration in progress/)
})

function textContent(html) {
  return html.replace(/<[^>]+>/g, ' ').replace(/&amp;/g, '&').replace(/&quot;/g, '"')
    .replace(/&#(?:x([a-f0-9]+)|(\d+));/gi, (_, hex, dec) => String.fromCodePoint(parseInt(hex ?? dec, hex ? 16 : 10)))
    .replace(/\s+/g, ' ').trim()
}

/*
 * The two ways a person reaches the 404 (§9.2).
 *
 * The second one is not hypothetical. The contact form posts to
 * /api/website/enquiries, the receiver for that route is defined in the CDK
 * source and has never been deployed, and without JavaScript the POST is the
 * browser's own navigation — it lands here. The page therefore has to say the
 * message did not arrive, or the person waits for a reply that was never sent.
 * It names the case and points at the address the shell already renders; it
 * does not claim the endpoint is temporarily down, because nothing establishes
 * when a receiver will exist.
 */
test('the 404 covers a failed contact-form submission as well as a stale link', () => {
  const notFound = readFileSync(path.join(DIST, '404.html'), 'utf8')
  const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
  const text = textContent(notFound)

  // The stale-link case keeps its sentence: both arrivals are real.
  assert.ok(
    text.includes('If the app sent you here, its link is out of date'),
    'the 404 lost the sentence for someone whose app link is out of date',
  )
  // The failed-submission case says the message was not sent, and that writing
  // to the address below reaches a person.
  assert.ok(
    text.includes(
      'If the contact form sent you here, your message was not sent — the address below reaches a person.',
    ),
    'the 404 does not tell someone coming from the contact form that the message was not sent',
  )
  assert.doesNotMatch(
    text,
    /\btemporar|\bshortly\b|\bworking on it\b|\bwill be (?:fixed|restored|back)\b/i,
    'the 404 promises a fix nothing establishes',
  )

  // "The address below" has to be true, and it is the configured one.
  assert.ok(
    notFound.includes(`mailto:${entity.support_email}`) && text.includes(entity.support_email),
    'the 404 no longer shows the address it points the sender at',
  )
  // The sentence uses the address the shell renders; it does not add a second
  // copy of it to this page.
  assert.equal(
    (notFound.match(/mailto:/g) ?? []).length,
    (home.match(/mailto:/g) ?? []).length,
    'the 404 page added a mail link the rest of the site does not have',
  )
})

test('home preserves measured conditions, its why-voice argument, six benefits and six illustrated scenes', () => {
  const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
  const source = JSON.parse(readFileSync(path.join(PACKAGE_ROOT, 'src/content/home.json'), 'utf8'))
  const text = textContent(home)
  for (const row of source.measurements.rows) { assert.ok(text.includes(row.method)); assert.ok(text.includes(row.value)) }
  assert.ok(text.includes(source.measurements.provenance))
  assert.deepEqual([...home.matchAll(/data-claim="([^"]+)"/g)].map(m => m[1]), source.claims.map(c => c.id))
  assert.equal((home.match(/<h1\b/g) ?? []).length, 1)
  assert.equal((home.match(/data-proof="/g) ?? []).length, 6)
  assert.doesNotMatch(home, /voice-sculpture/)
  assert.match(home, /class="hero-panel-section/)
  assert.doesNotMatch(home, /data-hero-carousel|data-hero-slide|data-hero-photo/)
  assert.doesNotMatch(home, /The AI assistant that works while you live/, 'the hero eyebrow is cut: it contradicted the No new AI subline')
  // The headline is a three-line rotator: every tagline is in the page, each with one accent phrase.
  const h1 = home.match(/<h1\b[\s\S]*?<\/h1>/)[0]
  const lines = [...h1.matchAll(/<span class="hero-line"[^>]*>([^<]*)<\/span> <span class="hero-line hero-accent"[^>]*>([^<]*)<\/span>/g)].map(m => [m[1], m[2]])
  assert.deepEqual(lines, [
    ['The work runs.', 'The decisions wait for you.'],
    ['Your memory is yours.', 'Switch engines any time.'],
    ['Step away from the desk.', 'The work comes with you.'],
  ])
  assert.match(home, /data-hero-rotator/)
  assert.match(text, /One conversation that remembers\. A team of agents working behind it for hours\. A question when the call is yours\./)
  assert.doesNotMatch(home, /hero-glass|Ginu, right now|>412<|tests passed|branches ready/, 'the example stats card is gone')
  assert.match(home, /<figure class="hero-phone[^>]*>[\s\S]*?<img src="[^"]*hero-phone-600[^"]*"/, 'a real app screenshot, in the light theme, sits beside the headline')
  assert.doesNotMatch(home, /Voice for your coding agents/, 'the kicker matches the headline now')
  assert.match(text, /Your AI team, on your computer/)
  assert.equal((home.match(/class="feature-scene scene-/g) ?? []).length, 6)
  assert.match(home, /memory-object/)
  assert.doesNotMatch(home, /QUEUED/)
  assert.match(home, /data-task-orbit/)
  assert.doesNotMatch(home, /Video pending|Ears and a mouth|fully aware|perfect recall|guaranteed/i)
  for (const claim of source.claims) { assert.ok(text.includes(claim.heading)); assert.ok(text.includes(claim.body)); assert.ok(text.includes(claim.example)) }
  // §3.4's four paragraphs, in order and unshortened. The first carries the
  // section heading, so a section that lost its lead fails here.
  let cursor = 0
  for (const paragraph of source.whyVoice.paragraphs) {
    const start = text.indexOf(paragraph, cursor)
    assert.ok(start >= cursor, `the why-voice copy is missing or out of order: ${paragraph.slice(0, 48)}`)
    cursor = start + paragraph.length
  }
})

// Row 3.3: the headline is pinned to design §3.4's literal wording, not read
// back from home.json, so a copy rewrite that drops the first person (the one
// place it appears on the site, §0.3 rule 6) fails here even though the
// paragraph-order test above would still pass against its own source.
test('why-voice opens with §3.4’s first-person headline', () => {
  const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
  const text = textContent(home)
  assert.match(
    text,
    /Agents got autonomous\.\s*I didn[’']t get faster at typing\./,
    'the why-voice headline no longer matches design §3.4',
  )
})

// Row 3.9: the stat-card strip stays inline, each
// card now carrying its own icon (a waveform for the two speech-timing
// cards, a distinct privacy-shield icon for the "None" round-trips card).
// The full method-beside-its-value table is no longer inline — it sits
// behind a closed-by-default <details> disclosure, so the page reads short
// by default but nothing about provenance is actually hidden: it is one
// click (or Enter on the focused summary) away, not removed.
test('numbers renders the §3.9 stat-card strip inline, each card with an icon, and the full table behind a closed disclosure', () => {
  const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
  const source = JSON.parse(readFileSync(path.join(PACKAGE_ROOT, 'src/content/home.json'), 'utf8'))
  const numbers = home.match(/<section class="numbers wrap"[\s\S]*?<\/section>/)?.[0]
  assert.ok(numbers, 'the numbers section is missing')
  const cards = numbers.match(/<div class="metric-cards"[\s\S]*?<\/div>\s*(?=<details)/)?.[0]
  assert.ok(cards, 'the numbers section has no metric-cards strip, or it no longer sits ahead of the disclosure')
  assert.equal((cards.match(/class="metric-art"/g) ?? []).length, 4, 'every metric card must carry its own icon')
  assert.match(cards, /<svg class="local-only-icon"/, 'the "None" round-trips card lost its dedicated icon')
  assert.match(cards, /<svg class="local-only-icon speech-icon"/, 'the speech card lost its speaker icon')
  assert.equal((cards.match(/class="metric-headline/g) ?? []).length, 4, 'every card leads with a benefit headline')
  assert.doesNotMatch(cards, /data-count=|metric-number/, 'cards lead with a benefit, not a count-up figure')
  for (const row of [source.measurements.lead, ...source.measurements.rows.filter(r => r.benefit)]) {
    assert.ok(cards.includes(row.benefit) && (!row.caption || cards.includes(row.caption)), `card copy missing: ${row.benefit}`)
  }
  assert.ok(cards.includes('Playback block size, not end-to-end interruption latency.'), 'the 43 ms card is missing its own caveat')
  const copyText = JSON.stringify([source.measurements.lead, ...source.measurements.rows.filter(r => r.benefit)])
  assert.match(source.measurements.lead.benefit, /four times faster than you type/, 'the lead card is the speaking-vs-typing fact')
  assert.doesNotMatch(cards, /18/, 'the 18× transcription figure never sits on a card')
  assert.doesNotMatch(copyText, /faster than typing|fifteen seconds|15 seconds/i, 'never relabel the 18× figure or imply a 15-second wait')
  const detailsIndex = numbers.indexOf('<details')
  assert.ok(detailsIndex !== -1, 'the full measurement table must sit behind a <details> disclosure')
  assert.ok(numbers.indexOf('<div class="metric-cards"') < detailsIndex, 'the cards must render before the disclosure')
  const details = numbers.match(/<details class="[^"]*measurement-details[^"]*"[^>]*>[\s\S]*?<\/details>/)?.[0]
  assert.ok(details, 'the measurement disclosure is missing')
  assert.doesNotMatch(details, /<details[^>]*\bopen\b/, 'the measurement disclosure must be closed by default')
  assert.match(details, /<summary>See the full measurements/, 'the disclosure needs a clear summary label')
  const table = details.match(/<table class="measurement-table"[\s\S]*?<\/table>/)?.[0]
  assert.ok(table, 'the disclosure has no measurement table inside it')
  const tbody = table.match(/<tbody>([\s\S]*?)<\/tbody>/)?.[1] ?? ''
  assert.equal((tbody.match(/<tr>/g) ?? []).length, source.measurements.rows.length)
  for (const row of source.measurements.rows) {
    assert.ok(tbody.includes(row.method), `method missing from the table: ${row.method.slice(0, 40)}`)
    assert.ok(tbody.includes(row.value), `value missing from the table: ${row.value}`)
  }
  assert.ok(details.includes(source.measurements.provenance), 'the measured-on-one-laptop line is missing')
})

// Row 3.12: the closing link to /pricing existed before the sentence design
// §3.11 requires beside it did — a link alone was not the criterion. The site
// stopped selling anything, so the line and the link now point at the beta
// page instead of pricing.
test('the closing section states the beta is free beside a link to /beta', () => {
  const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
  const closing = home.match(/<section class="closing wrap"[\s\S]*?<\/section>/)?.[0]
  assert.ok(closing, 'the closing section is missing')
  assert.match(closing, /It.s an open beta, and it.s free\./, 'the beta-is-free line (§3.11) is missing from the closing section')
  assert.match(closing, /href="\/beta"/, 'the closing section has no link to /beta')
})

test('the conversation tutorial contains the complete six-stage journey without JavaScript', () => {
  const html = readFileSync(path.join(DIST, 'guide/conversation/index.html'), 'utf8')
  const pipeline = textContent(html.split('class="journey-stages"')[1].split('</ol>')[0])
  let cursor = 0
  for (const stage of journey) {
    const start = pipeline.indexOf(stage.label, cursor)
    assert.ok(start >= cursor, `${stage.label} is missing or out of sequence`)
    assert.ok(pipeline.includes(stage.detail))
    cursor = start + stage.label.length
  }
})

test('Download offers one short command per desktop OS, no invite code, and never links an installer file', () => {
  const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
  const download = readFileSync(path.join(DIST, 'download/index.html'), 'utf8')
  assert.doesNotMatch(home + download, /href="[^"]*\.(dmg|exe|AppImage|deb|apk)"/)
  const commands = [...download.matchAll(/<code[^>]*data-install-command[^>]*>([^<]+)<\/code>/g)].map(m => m[1])
  assert.deepEqual(commands, [
    'curl -fsSL https://get.ginu.ai | sh',
    'irm https://get.ginu.ai | iex',
    'curl -fsSL https://get.ginu.ai | sh',
  ])
  for (const command of commands) assert.ok(command.length < 40, `${command} is not short`)
  // The command carries no code: a public page code keeps no one out.
  for (const command of commands) assert.doesNotMatch(command, /get\.ginu\.ai\/\S/)
  assert.match(home, /href="\/download"/)
})

test('Download is tabs: Desktop and Mobile, three operating systems, iOS and Android, each with its logo and label', () => {
  const download = readFileSync(path.join(DIST, 'download/index.html'), 'utf8')
  for (const id of ['top-desktop', 'top-mobile', 'os-macos', 'os-windows', 'os-linux', 'mob-ios', 'mob-android']) {
    assert.match(download, new RegExp(`<input[^>]*id="${id}"`), id)
    const label = download.match(new RegExp(`<label for="${id}"[^>]*>([\\s\\S]*?)</label>`))?.[1]
    assert.ok(label, `${id} has no label`)
    if (id.startsWith('os-') || id.startsWith('mob-')) assert.match(label, /<svg[^>]*aria-hidden="true"[\s\S]*fill="currentColor"/, `${id} has no inline logo`)
  }
  // Without script the first tab is shown and every command is still on the page.
  assert.match(download, /id="top-desktop" checked/)
  // The iOS tab is a QR from a static asset and the plain link; no QR service at runtime.
  assert.match(download, /<img[^>]*src="\/download\/qr-ios\.svg"/)
  assert.match(download, /href="https:\/\/testflight\.apple\.com\/join\/[A-Za-z0-9]+"/)
  assert.ok(existsSync(path.join(DIST, 'download/qr-ios.svg')))
  // Android is the Google Play beta: group first, then opt-in, each with its own static QR.
  assert.match(download, /<img[^>]*src="\/download\/qr-android-group\.svg"/)
  assert.match(download, /<img[^>]*src="\/download\/qr-android-optin\.svg"/)
  assert.match(download, /href="https:\/\/groups\.google\.com\/g\/ginu-testers"/)
  assert.match(download, /href="https:\/\/play\.google\.com\/apps\/testing\/ai\.ginu\.android"/)
  assert.ok(existsSync(path.join(DIST, 'download/qr-android-group.svg')) && existsSync(path.join(DIST, 'download/qr-android-optin.svg')))
  // Two steps, one visible at a time: a stepper of radios, the first checked, so a camera never sees both QR codes.
  assert.match(download, /<input[^>]*name="dl-android"[^>]*id="android-step-1"[^>]*checked/)
  assert.match(download, /<input[^>]*name="dl-android"[^>]*id="android-step-2"/)
  assert.doesNotMatch(download, /id="android-step-2"[^>]*checked/)
  for (const n of [1, 2]) assert.match(download, new RegExp(`<label[^>]*for="android-step-${n}"`), `stepper label ${n}`)
  const stepBlocks = download.match(/<div class="step"[^>]*data-step="\d"/g) ?? []
  assert.equal(stepBlocks.length, 2)
  assert.equal((download.match(/class="qr"[^>]*src="\/download\/qr-android/g) ?? []).length + (download.match(/src="\/download\/qr-android[^>]*class="qr"/g) ?? []).length, 2)
  assert.match(download, /Next: step 2/)
  assert.match(download, /Back to step 1/)
  // Phone width swaps each QR for a button to the same URL.
  assert.match(download, /class="button step-button"[^>]*href="https:\/\/groups\.google\.com/)
  assert.match(download, /class="button step-button"[^>]*href="https:\/\/play\.google\.com/)
  assert.doesNotMatch(download, /chart\.googleapis|qrserver|api\.qrcode/)
  // No invitation framing, and no beta request form, anywhere on the page. The one
  // form allowed is the phone-width "email me the link" form (data-enquiry="link").
  assert.doesNotMatch(download, /invite-only|request-access|data-enquiry="(beta|contact)"|Request access|closed beta/i)
  assert.match(download, /data-enquiry="link"/)
  assert.match(download, /Email me the link for my computer/)
  // The desktop "who's installing" field stays out of a default build until the
  // privacy notice describes keeping the address (forms.json installEmail).
  assert.doesNotMatch(download, /data-enquiry="install"/)
})


test('the picker set is data and the script sends every named control, not a fixed list', () => {
  const config = JSON.parse(readFileSync(path.join(PACKAGE_ROOT, 'forms.json'), 'utf8'))
  assert.deepEqual(config.betaPlatforms.map((platform) => platform.name), ['desktop', 'mobile'])
  assert.deepEqual(config.betaPlatforms[0].options.map((option) => option.value), ['mac', 'windows', 'linux'])
  // An iOS option is one line here and nothing else — the form loops over this.
  assert.deepEqual(config.betaPlatforms[1].options.map((option) => option.value), ['iphone', 'android'])
  const form = readFileSync(path.join(PACKAGE_ROOT, 'src/components/EnquiryForm.astro'), 'utf8')
  assert.match(form, /config\.betaPlatforms\.map/)
  // The proof that a picked platform reaches the body: the payload is built from the
  // form. A field list written out by hand in this script loses a new picker without
  // failing anything, so both halves are pinned here.
  const script = readFileSync(path.join(PACKAGE_ROOT, 'src/scripts/forms.ts'), 'utf8')
  assert.match(script, /Object\.fromEntries\(new FormData\(form\)\)/)
  assert.match(script, /querySelectorAll<[^>]*>\('[^']*textarea,select'\)/)
})

test('published metadata never turns into a direct file link on the download page', () => {
  const file = path.join(PACKAGE_ROOT, 'node_modules/.cache/vori-site/test-platforms.json')
  const fixture = JSON.parse(readFileSync(path.join(PACKAGE_ROOT, 'fixtures/manifest.json'), 'utf8'))
  const version = fixture.versions[0]
  const notes = path.join(PACKAGE_ROOT, 'node_modules/.cache/vori-site/test-notes.md')
  writeFileSync(notes, '# What changed\n\nA verified release fixture.\n\n## Fixed\n\n- A tested fix.\n')
  version.notes = notes
  for (const id of ['mac', 'windows', 'linux', 'iphone', 'android']) version.platforms[id] = { ...version.platforms.mac, url: `/downloads/${id}.bin` }
  writeFileSync(file, JSON.stringify({ versions: [version] }))
  try {
    const result = run(BUILD, { env: { ...process.env, VORI_SITE_MANIFEST: file } })
    assert.equal(result.status, 0, result.output)
    const home = readFileSync(path.join(DIST, 'index.html'), 'utf8')
    const download = readFileSync(path.join(DIST, 'download/index.html'), 'utf8')
    assert.match(download, /data-install-command/)
    assert.doesNotMatch(home, /href="[^"]*\.bin"/)
    // Indexing is on, so the sitemap is public too: it must not list a download file either.
    if (existsSync(path.join(DIST, 'sitemap.xml'))) assert.doesNotMatch(readFileSync(path.join(DIST, 'sitemap.xml'), 'utf8'), /\.bin|\/downloads\//)
    for (const id of ['mac', 'windows', 'linux', 'iphone', 'android']) assert.ok(!download.includes(`href="/downloads/${id}.bin"`))
    const released = readFileSync(path.join(DIST, 'releases', version.version, 'index.html'), 'utf8')
    assert.ok(released.includes('A verified release fixture.'))
    const feed = readFileSync(path.join(DIST, 'releases/feed.xml'), 'utf8')
    assert.ok(feed.includes(`<title>Ginu ${version.version}</title>`))
    // Task 6.2: once a release is published, the page a stranger lands on links
    // the key that release's artefacts were signed with (FR-19, FR-20).
    assert.match(readFileSync(path.join(DIST, 'releases', 'index.html'), 'utf8'),
                 /href="\/releases\/vori-update\.pub"/)
  } finally { rmSync(file, { force: true }); rmSync(notes, { force: true }); build() }
})

test('release design fixtures cannot enter a production build even when the preview flag is set', () => {
  const result=run(BUILD,{env:{...process.env,VORI_RELEASE_PREVIEW:'1'}})
  assert.equal(result.status,0,result.output)
  for(const file of textFiles([DIST])) {
    assert.doesNotMatch(file.lines.join('\n'),/99\.0\.0-preview|Local design fixture|a1a1a1a1a1a1a1a1|b2b2b2b2b2b2b2b2/,file.rel)
  }
  assert.equal(existsSync(path.join(DIST,'releases/99.0.0-preview.2')),false)
  assert.match(readFileSync(path.join(DIST,'releases/index.html'),'utf8'),/Nothing published yet/)
})

test('legal versions use the same source substance in HTML and plain text; both are in force', () => {
  const states = {
    privacy: {line: /Version 2 · Effective 2026-10-10/, text: /Effective 2026-10-10/},
    terms: {line: /Version 2 · Effective 2026-10-10/, text: /Effective 2026-10-10/},
  }
  for (const policy of ['privacy', 'terms']) {
    const current = readFileSync(path.join(DIST, policy, 'index.html'), 'utf8')
    const version = readFileSync(path.join(DIST, policy, 'v2', 'index.html'), 'utf8')
    const text = readFileSync(path.join(DIST, policy, 'v2.txt'), 'utf8')
    assert.match(current, states[policy].line)
    assert.match(version, states[policy].line)
    assert.match(text, states[policy].text)
    assert.match(current, new RegExp(`href="/${policy}/v2.txt"`))
    assert.ok(!text.includes('{support_email}') && !text.includes('{provider_block}'))
  }
  const terms = readFileSync(path.join(DIST,'terms/v2.txt'),'utf8')
  assert.doesNotMatch(terms, /draft|proposed|legal review|not yet effective|registration in progress/i)
  const privacy = readFileSync(path.join(DIST,'privacy/v2.txt'),'utf8')
  assert.doesNotMatch(privacy, /draft|proposed|not yet effective|ICO registration|Outstanding:|gaps are named/i)
  assert.match(privacy, /12 months after the final reply/)
  assert.match(readFileSync(path.join(DIST,'terms/v2.txt'),'utf8'), /Ginu is open to everyone now/)
  assert.match(readFileSync(path.join(DIST,'releases/feed.xml'),'utf8'), /<author><name>/)
})

/*
 * Versioning the terms (§6.1 item 10, §2.1, §10.5, FR-29). The tests below
 * invent versions (3 and up, so the real v2 is never touched) by writing them into
 * src/legal/terms/ and removing them again; the mechanism reads the directory, so that is what has to be
 * exercised. Every one restores the source and rebuilds in `finally`, so the
 * dist/ the later checks read is the real one.
 */

const TERMS = policy => path.join(PACKAGE_ROOT, 'src/legal', policy)

/** One front-matter line, rewritten, so a test can invent a state the real files do not have. */
function frontMatter(source, key, value) {
  return source.replace(new RegExp(`^${key}: .*$`, 'm'), `${key}: ${value}`)
}

/** A version's own clause text, without the version line above it or the history below it. */
function clauseText(html) {
  const start = html.indexOf('legal-copy')
  const end = html.indexOf('<section class="legal-versions"')
  assert.ok(start > -1 && end > start, 'the legal document did not render')
  return html.slice(start, end)
}

/** A second version carrying the first one's clauses, made effective. */
function asEffective(source, version) {
  return frontMatter(frontMatter(frontMatter(source, 'version', version), 'effective', '2026-10-01'), 'status', 'effective')
    .replace(
      'This draft is not yet effective and does not replace the agreement supplied with a beta invitation.',
      'This version is in force from the date above.',
    )
}

test('a superseded version keeps its own address, its own clauses and says it was replaced', () => {
  const v1 = readFileSync(TERMS('terms/v1.md'), 'utf8')
  const v3File = TERMS('terms/v3.md')
  const clausesBefore = clauseText(readFileSync(path.join(DIST, 'terms', 'v1', 'index.html'), 'utf8'))
  writeFileSync(v3File, asEffective(v1, 3))
  try {
    build()

    const current = readFileSync(path.join(DIST, 'terms', 'index.html'), 'utf8')
    const replaced = readFileSync(path.join(DIST, 'terms', 'v1', 'index.html'), 'utf8')
    const latest = readFileSync(path.join(DIST, 'terms', 'v3', 'index.html'), 'utf8')

    // `/terms` is the version in force, and says which one that is.
    assert.match(current, /class="page-note legal-status t-small" data-legal-status="current"/)
    assert.match(current, /Version 3 · Effective 2026-10-01/)
    // The version in force keeps its own address too.
    assert.match(latest, /data-legal-status="current"/)
    // The one it replaced is still served, and is marked as replaced — the
    // marking itself, not merely a 200.
    assert.ok(existsSync(path.join(DIST, 'terms', 'v1', 'index.html')))
    assert.match(replaced, /class="page-note legal-status t-small" data-legal-status="superseded"/)
    assert.match(replaced, /Superseded · Version 1 was replaced by version 3/)
    assert.match(replaced, /Version 3 is the version in force from 2026-10-01/)
    assert.match(replaced, /href="\/terms"[^>]*>Read the current terms, version 3 →<\/a>/)
    // Its own clauses are served unchanged, byte for byte.
    assert.equal(clauseText(replaced), clausesBefore)
    // The plain-text copy carries the same status.
    assert.match(
      readFileSync(path.join(DIST, 'terms', 'v1.txt'), 'utf8'),
      /Superseded by version 3 \(effective 2026-10-01\)/,
    )
    // The current page's version history carries both versions and their fates.
    assert.match(current, /<a href="\/terms\/v3"/)
    assert.match(current, /<a href="\/terms\/v1"/)
    assert.match(current, /Superseded by version 3/)
  } finally {
    rmSync(v3File, { force: true })
    build()
  }
})

test('a draft above the version in force keeps its own address and never becomes the current page', () => {
  const v2File = TERMS('terms/v2.md')
  const v3File = TERMS('terms/v3.md')
  const v2 = readFileSync(v2File, 'utf8')
  writeFileSync(
    v3File,
    frontMatter(frontMatter(frontMatter(v2, 'version', 3), 'effective', 'null'), 'status', 'draft')
      .replace(/^change: .*$/m, 'change: Third version, drafted for review.'),
  )
  try {
    build()

    const current = readFileSync(path.join(DIST, 'terms', 'index.html'), 'utf8')
    const draft = readFileSync(path.join(DIST, 'terms', 'v3', 'index.html'), 'utf8')

    // Onboarding copies the effective version; a draft must not displace it.
    assert.match(current, /class="page-note legal-status t-small" data-legal-status="current"/)
    assert.match(current, /Version 2 · Effective 2026-10-10/)
    assert.doesNotMatch(current, /not in force/)
    // The draft is served, at its own address, saying exactly what it is.
    assert.match(draft, /class="page-note legal-status t-small" data-legal-status="proposed"/)
    assert.match(draft, /Draft · Version 3 is not in force/)
    assert.match(draft, /Version 2 remains the version in force until version 3 carries an effective date/)
    assert.match(draft, /href="\/terms"[^>]*>Read the current terms, version 2 →<\/a>/)
  } finally {
    writeFileSync(v2File, v2)
    rmSync(v3File, { force: true })
    build()
  }
})

test('two files claiming one version fail the build rather than dropping one', () => {
  const duplicate = TERMS('terms/v1-again.md')
  writeFileSync(duplicate, readFileSync(TERMS('terms/v1.md'), 'utf8'))
  try {
    const result = run(BUILD)
    assert.equal(result.status, 1, 'a duplicate version built')
    assert.match(result.output, /Two terms documents claim version 1/)
  } finally {
    rmSync(duplicate, { force: true })
    build()
  }
})

test('an effective version with no date fails the build', () => {
  const v1File = TERMS('terms/v1.md')
  const v1 = readFileSync(v1File, 'utf8')
  writeFileSync(v1File, frontMatter(v1, 'effective', 'null'))
  try {
    const result = run(BUILD)
    assert.equal(result.status, 1, 'a version in force with nothing to cite built')
    assert.match(result.output, /Effective notice needs a date/)
  } finally {
    writeFileSync(v1File, v1)
    build()
  }
})
