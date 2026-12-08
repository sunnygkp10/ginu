// Guide copy is shared with the app's help page. Any step, note or section
// paragraph may be a plain string (shown everywhere) or a marked item:
//
//   { md:'…', app:'omit', why:'planned' | 'site-only' }
//
// A whole article, lesson section or troubleshooting issue may carry the same
// `app` and `why` keys. The site ignores the marks and shows every item; the
// app's sync (Ginu-web/scripts/sync-help-source.mjs) drops `app:'omit'`.
//   planned   — describes something not built yet
//   site-only — true, but wrong inside the app (install steps, the Download page)
export const WHY = ['planned', 'site-only']
export const STATUS = ['shipped', 'partial', 'planned']

function checkKeys(where, mark) {
  if (mark.app !== 'omit') throw new Error(`${where}: app must be 'omit', got ${JSON.stringify(mark.app)}`)
  if (!WHY.includes(mark.why)) throw new Error(`${where}: why must be one of ${WHY.join(', ')}, got ${JSON.stringify(mark.why)}`)
}

export function checkItem(item, where) {
  if (typeof item === 'string') return
  if (!item || typeof item !== 'object' || typeof item.md !== 'string' || !item.md) throw new Error(`${where}: expected a string or {md, app, why}`)
  const extra = Object.keys(item).filter(key => !['md', 'app', 'why'].includes(key))
  if (extra.length) throw new Error(`${where}: unknown key ${extra.join(', ')}`)
  checkKeys(where, item)
}

export function checkContainer(object, where) {
  if (object && ('app' in object || 'why' in object)) checkKeys(where, object)
}

export const text = item => typeof item === 'string' ? item : item.md
export const omitted = item => typeof item === 'object' && item !== null && item.app === 'omit'

export function checkArticle(article) {
  const at = `guide ${article.slug}`
  if (!STATUS.includes(article.status)) throw new Error(`${at}: status must be one of ${STATUS.join(', ')}`)
  checkContainer(article, at)
  article.steps.forEach((item, i) => checkItem(item, `${at} steps[${i}]`))
  article.notes.forEach((item, i) => checkItem(item, `${at} notes[${i}]`))
  for (const section of article.sections) {
    checkContainer(section, `${at} section ${section.id}`)
    section.body.forEach((item, i) => checkItem(item, `${at} section ${section.id} body[${i}]`))
  }
  for (const [i, issue] of (article.issues || []).entries()) checkContainer(issue, `${at} issues[${i}]`)
}

// What every site page renders: the marks unwrapped to their text, nothing dropped.
export function unwrapArticle(article) {
  article.steps = article.steps.map(text)
  article.notes = article.notes.map(text)
  for (const section of article.sections) section.body = section.body.map(text)
  return article
}
