import assert from 'node:assert/strict'
import test from 'node:test'
import {checkArticle, checkItem, text, unwrapArticle} from '../src/content/guide-marks.mjs'
import {articles, guideSource} from '../src/content/guide.mjs'
import {inline} from '../src/lib/copy.mjs'

const article = (extra = {}) => ({slug:'x', status:'shipped', steps:[], notes:[], sections:[], ...extra})

test('a marked item renders exactly as the same string would', () => {
  const md = '**Install the app.** It is in a closed beta.'
  const mark = {md, app:'omit', why:'site-only'}
  assert.equal(text(mark), md)
  assert.equal(inline(text(mark)), inline(md))
  const unwrapped = unwrapArticle(article({steps:[mark, 'plain'], notes:[mark], sections:[{id:'s', title:'S', body:[mark]}]}))
  assert.deepEqual(unwrapped.steps, [md, 'plain'])
  assert.deepEqual(unwrapped.notes, [md])
  assert.deepEqual(unwrapped.sections[0].body, [md])
})

test('a malformed mark or status fails the build', () => {
  assert.throws(() => checkItem({md:'x', app:'hide', why:'planned'}, 'w'), /app must be 'omit'/)
  assert.throws(() => checkItem({md:'x', app:'omit', why:'soon'}, 'w'), /why must be one of/)
  assert.throws(() => checkItem({md:'x', app:'omit', why:'planned', note:1}, 'w'), /unknown key/)
  assert.throws(() => checkItem({app:'omit', why:'planned'}, 'w'), /expected a string/)
  assert.throws(() => checkArticle(article({status:undefined})), /status must be one of/)
  assert.throws(() => checkArticle(article({sections:[{id:'s', title:'S', body:[], app:'omit'}]})), /why must be one of/)
  assert.throws(() => checkArticle(article({issues:[{symptom:'a', cause:'b', fix:'c', why:'planned'}]})), /app must be 'omit'/)
})

test('every site page sees plain strings, and the same text the marked source carries', () => {
  assert.equal(articles.length, guideSource.length)
  for (const [i, page] of articles.entries()) {
    const source = guideSource[i]
    for (const key of ['steps', 'notes']) {
      assert.ok(page[key].every(item => typeof item === 'string'), `${page.slug} ${key}`)
      assert.deepEqual(page[key], source[key].map(text), `${page.slug} ${key}`)
    }
    for (const [j, section] of page.sections.entries()) {
      assert.ok(section.body.every(item => typeof item === 'string'), `${page.slug} ${section.id}`)
      assert.deepEqual(section.body, source.sections[j].body.map(text), `${page.slug} ${section.id}`)
    }
  }
})
