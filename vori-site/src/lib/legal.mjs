/**
 * The versioning mechanism behind the terms and the privacy notice (§6.1 item
 * 10, §2.1, §10.5, FR-29).
 *
 * One source per version: `src/legal/{policy}/v{n}.md`, front matter carrying
 * the version, the effective date and whether it is a draft. Everything else
 * follows from those files and nothing is typed:
 *
 *  - the version in force for a policy is the highest version with an
 *    effective date, or, while none is effective, the highest draft;
 *  - every version keeps its own address, `/{policy}/v{n}`, and its own
 *    plain-text copy, whether it is current, superseded or not yet in force;
 *  - a version that is not the one in force says so on its own page, and says
 *    which version is. "Every earlier version, unchanged" (§2.1) means the
 *    clause text is served exactly as it was; the marking sits above it.
 *
 * Two states the mechanism refuses rather than renders:
 *
 *  - two files claiming one version for the same policy, which would drop one
 *    of them from "every version" without a word;
 *  - an `effective` status with no date, which would put a version in force
 *    with nothing to cite.
 *
 * A draft never displaces an effective version. contracts.md: onboarding
 * copies the effective version at build time and refuses a draft, so the site
 * may not offer a draft as the current one while an effective version exists —
 * the newer draft is served at its own URL, labelled not in force.
 */

import { inline } from './copy.mjs'
import { resolveBody, unpublishable } from './legal-tokens.mjs'

const sources = import.meta.glob('../legal/*/*.md', {eager:true, query:'?raw', import:'default'})
const slug = text => text.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'')
const KINDS = ['privacy','terms']

/** The sentence every version line carries: how a change is notified (§6.1 item 10). */
export const CHANGE_NOTICE = 'A change gets a new version with its own effective date, and earlier versions stay at their own addresses.'

const parsed = Object.entries(sources).map(([file, source]) => {
  const match = source.match(/^---\n([\s\S]*?)\n---\n([\s\S]*)$/)
  if(!match)throw new Error(`Missing legal metadata: ${file}`)
  const metadata = Object.fromEntries(match[1].split('\n').map(line=>{const i=line.indexOf(':');return [line.slice(0,i),line.slice(i+1).trim()]}))
  if(!/^\d+$/.test(metadata.version)||!['draft','effective'].includes(metadata.status))throw new Error(`Invalid legal version: ${file}`)
  const effective = metadata.effective === 'null' ? null : metadata.effective
  if(metadata.status === 'effective' && !/^\d{4}-\d{2}-\d{2}$/.test(effective || ''))throw new Error(`Effective notice needs a date: ${file}`)
  if(metadata.status === 'effective'){const problems=unpublishable(match[2]);if(problems.length)throw new Error(`${file} is effective but still carries ${problems.join(' and ')}`)}
  const kind = file.includes('/privacy/') ? 'privacy' : 'terms'
  const body=resolveBody(match[2])
  const headings=[...body.matchAll(/^## (.+)$/gm)].map(([,line])=>({label:line.replace(/ \{#[^}]+\}$/,''),id:line.match(/\{#([^}]+)\}/)?.[1] || slug(line)}))
  return {...metadata,effective,kind,file,body,headings}
}).sort((a,b)=>Number(b.version)-Number(a.version))

for (const kind of KINDS) {
  const claimed = new Map()
  for (const doc of parsed.filter(doc=>doc.kind===kind)) {
    if(claimed.has(doc.version))throw new Error(`Two ${kind} documents claim version ${doc.version}: ${claimed.get(doc.version)} and ${doc.file}`)
    claimed.set(doc.version, doc.file)
  }
}

/** The version in force: the highest with an effective date, else the highest draft. */
function versionInForce(kind) {
  const versions = parsed.filter(doc=>doc.kind===kind)
  if(!versions.length)throw new Error(`Missing ${kind} source`)
  return versions.find(doc=>doc.effective) || versions[0]
}

const inForce = new Map(KINDS.map(kind=>[kind, versionInForce(kind)]))

/**
 * The line and the sentence a version shows about itself. `current` is the
 * version in force; `proposed` is a draft above it, served but not in force;
 * anything below it has been `superseded`.
 */
function statusOf(doc) {
  const active = inForce.get(doc.kind)
  if(doc === active) return doc.effective
    ? {statusLine:`Version ${doc.version} · Effective ${doc.effective}`, statusNote:'This is the version identified by the date above.'}
    : {statusLine:`Draft version ${doc.version} · Not yet effective`, statusNote:'For review. This draft does not replace the agreement supplied with your invitation.'}
  if(Number(doc.version) > Number(active.version)) return {
    statusLine:`Draft · Version ${doc.version} is not in force`,
    statusNote:`Version ${active.version} remains the version in force until version ${doc.version} carries an effective date.`,
  }
  return {
    statusLine:`Superseded · Version ${doc.version} was replaced by version ${active.version}`,
    statusNote: active.effective
      ? `Version ${active.version} is the version in force from ${active.effective}. This page keeps version ${doc.version} as published.`
      : `Version ${active.version} is the current draft for review. This page keeps version ${doc.version} as published.`,
  }
}

export const legalDocuments = parsed.map(doc => {
  const active = inForce.get(doc.kind)
  const isCurrent = doc === active
  return {
    ...doc,
    isCurrent,
    legalStatus: isCurrent ? 'current' : Number(doc.version) > Number(active.version) ? 'proposed' : 'superseded',
    inForce: {version:active.version,effective:active.effective},
    changesClause: doc.headings.find(heading=>/changes/i.test(heading.label)) || null,
    ...statusOf(doc),
    url:`/${doc.kind}/v${doc.version}`,
  }
})

const byFile = new Map(legalDocuments.map(doc=>[doc.file, doc]))

/** The version in force for a policy: what `/{policy}` serves, and what onboarding copies. */
export function currentLegal(kind) {
  const doc = inForce.get(kind)
  if(!doc)throw new Error(`Missing ${kind} source`)
  return byFile.get(doc.file)
}

/** How changes are notified, as plain text: the sentence plus the clause that states it. */
export function changeNotice(doc) {
  return `${CHANGE_NOTICE}${doc.changesClause ? ` See ${doc.changesClause.label}.` : ''}`
}

function rich(text) {
  return inline(text).replace(/\[([^\]]+)\]\(([^)]+)\)/g,(_,label,href)=>{
    if(!/^(\/|#|https:\/\/|mailto:)/.test(href))throw new Error('Unsupported legal link')
    return `<a href="${href.replace(/"/g,'&quot;')}">${label}</a>`
  })
}
export function legalHtml(doc) {
  return doc.body.split(/\n\n+/).map(block=>{
    if(/^## /.test(block)) {const line=block.slice(3);const id=line.match(/\{#([^}]+)\}/)?.[1] || slug(line);return `<h2 id="${id}" class="t-claim">${rich(line.replace(/ \{#[^}]+\}$/,''))}</h2>`}
    if(/^### /.test(block))return `<h3 class="t-feature">${rich(block.slice(4))}</h3>`
    if(/^- /.test(block))return `<ul>${block.split(/\n(?=- )/).map(line=>`<li>${rich(line.slice(2))}</li>`).join('')}</ul>`
    return `<p>${rich(block.replace(/\n/g,' '))}</p>`
  }).join('\n')
}
/** The plain-text copy carries the same substance as the page: status, notice, clause text. */
export function legalText(doc) {
  const body=doc.body.replace(/^#{2,3} /gm,'').replace(/ \{#[^}]+\}/g,'').replace(/\[([^\]]+)\]\(([^)]+)\)/g,'$1 ($2)').replace(/\*\*|`/g,'')
  const inForceLine = doc.effective ? `Effective ${doc.effective}` : 'Draft — not yet effective'
  const status = doc.isCurrent
    ? inForceLine
    : doc.legalStatus === 'superseded'
      ? `${inForceLine}\nSuperseded by version ${doc.inForce.version}${doc.inForce.effective ? ` (effective ${doc.inForce.effective})` : ''}`
      : `${inForceLine}\nNot in force; version ${doc.inForce.version} remains the version in force`
  return `${doc.title}\nVersion ${doc.version}\n${status}\n${changeNotice(doc)}\n\n${body}\n\nChange: ${doc.change}\n`
}
